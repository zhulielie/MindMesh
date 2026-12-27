import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import AppConfig
from .models import DispatchTicket, GraphEdge, MachineNode, Record, SessionRecord, TopicCluster
from .scrubber import SecretScrubber

_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS machines(
    machine_id TEXT PRIMARY KEY, hostname TEXT, os_name TEXT, status TEXT,
    active_tools_json TEXT, session_count INTEGER, workspaces_json TEXT, last_seen REAL, meta_json TEXT);
CREATE TABLE IF NOT EXISTS sessions(
    uid TEXT PRIMARY KEY, machine_id TEXT, tool TEXT, source_id TEXT, title TEXT,
    summary TEXT, first_prompt TEXT, last_message TEXT, status TEXT, cwd TEXT,
    git_origin_url TEXT, git_branch TEXT, model TEXT, tokens_used INTEGER, step_count INTEGER,
    parent_source_id TEXT, created_at REAL, updated_at REAL, tags_json TEXT, artifacts_json TEXT,
    content_hash TEXT, archived INTEGER, cluster_id TEXT, raw_meta_json TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
    uid UNINDEXED, title, summary, first_prompt, last_message, cwd, tags, tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS session_insert AFTER INSERT ON sessions BEGIN
    INSERT INTO sessions_fts(rowid,uid,title,summary,first_prompt,last_message,cwd,tags)
    VALUES(new.rowid,new.uid,new.title,new.summary,new.first_prompt,new.last_message,new.cwd,new.tags_json);
END;
CREATE TRIGGER IF NOT EXISTS session_update AFTER UPDATE OF
    uid,title,summary,first_prompt,last_message,cwd,tags_json ON sessions BEGIN
    DELETE FROM sessions_fts WHERE rowid=old.rowid;
    INSERT INTO sessions_fts(rowid,uid,title,summary,first_prompt,last_message,cwd,tags)
    VALUES(new.rowid,new.uid,new.title,new.summary,new.first_prompt,new.last_message,new.cwd,new.tags_json);
END;
CREATE TRIGGER IF NOT EXISTS session_delete AFTER DELETE ON sessions BEGIN
    DELETE FROM sessions_fts WHERE rowid=old.rowid;
END;
CREATE TABLE IF NOT EXISTS edges(
    edge_id TEXT PRIMARY KEY, src_uid TEXT, dst_uid TEXT, kind TEXT NOT NULL
    CHECK(kind IN ('spawn','parent','relay')), weight REAL, label TEXT, meta_json TEXT);
CREATE TABLE IF NOT EXISTS clusters(
    cluster_id TEXT PRIMARY KEY, domain_id TEXT, domain_title TEXT, domain_color TEXT,
    domain_side TEXT, title TEXT, summary TEXT, status TEXT, updated_at REAL,
    session_count INTEGER, meta_json TEXT);
CREATE TABLE IF NOT EXISTS user_overrides(
    target_id TEXT PRIMARY KEY, target_type TEXT, title TEXT, status TEXT, memo TEXT,
    next_step TEXT, owner TEXT, path TEXT, cluster_id TEXT, pinned INTEGER DEFAULT 0,
    deleted INTEGER DEFAULT 0, updated_at REAL);
CREATE TABLE IF NOT EXISTS dispatches(
    id TEXT PRIMARY KEY, created_at REAL, updated_at REAL, node_id TEXT, node_title TEXT,
    target_machine TEXT, target_tool TEXT, instruction TEXT, baton_md TEXT, status TEXT,
    reply TEXT, meta_json TEXT);
CREATE TABLE IF NOT EXISTS llm_cache(
    content_hash TEXT PRIMARY KEY, model TEXT, payload_json TEXT, updated_at REAL);
"""

_OVERRIDES = {"title", "status", "memo", "next_step", "owner", "path", "cluster_id", "pinned", "deleted"}


def _encode(record: Record) -> dict[str, Any]:
    data = record.to_dict()
    if isinstance(record, SessionRecord):
        data["raw_meta"]["_raw_title"] = data.pop("raw_title")
    else:
        data = SecretScrubber.scrub_value(data)
    result = {}
    for name, value in data.items():
        if isinstance(value, (dict, list)):
            result[name + "_json"] = json.dumps(value, ensure_ascii=False)
        else:
            result[name] = value
    return result


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    data = {name.removesuffix("_json"): json.loads(value) if name.endswith("_json") else value
            for name, value in dict(row).items()}
    if "raw_meta" in data:
        data["raw_title"] = data["raw_meta"].pop("_raw_title", data["title"])
        data["archived"] = bool(data["archived"])
    return data


def _write(db: sqlite3.Connection, table: str, key: str, data: dict, *, insert: bool = False) -> None:
    columns = ",".join(data)
    params = ",".join("?" for _ in data)
    sql = f"INSERT INTO {table} ({columns}) VALUES ({params})"
    if not insert:
        updates = ",".join(f"{name}=excluded.{name}" for name in data if name != key)
        sql += f" ON CONFLICT({key}) DO UPDATE SET {updates}"
    db.execute(sql, tuple(data.values()))


class AtlasStore:
    def __init__(self, data_dir: Path | AppConfig | None = None) -> None:
        if data_dir is None or isinstance(data_dir, AppConfig):
            data_dir = (data_dir or AppConfig()).data_dir
        directory = Path(data_dir)
        directory.mkdir(parents=True, exist_ok=True)
        self.db_path = directory / "relayatlas.sqlite"
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.executescript(_SCHEMA)
        except sqlite3.Error:
            self.close()
            raise
        self._mtime = self.db_path.stat().st_mtime

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self, *, bump_mtime: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock:
            before = self._db.total_changes
            with self._db:
                yield self._db
            if bump_mtime and self._db.total_changes != before:
                self._mtime = max(time.time(), self._mtime + 0.000001)

    def get_state_mtime(self) -> float:
        return self._mtime

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [_decode(row) for row in self._db.execute(sql, params)]

    def upsert_sessions(self, records: Iterable[SessionRecord]) -> None:
        with self._transaction() as db:
            for record in records:
                _write(db, "sessions", "uid", _encode(SecretScrubber.scrub_session(record)))

    def delete_session(self, uid: str) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM sessions WHERE uid=?", (uid,))
            db.execute("DELETE FROM edges WHERE src_uid=? OR dst_uid=?", (uid, uid))

    def upsert_machine(self, node: MachineNode, *, heartbeat_only: bool = False) -> None:
        encoded = _encode(node)
        should_bump = True
        if heartbeat_only:
            with self._lock:
                row = self._db.execute(
                    "SELECT status, active_tools_json, session_count, last_seen FROM machines WHERE machine_id=?",
                    (node.machine_id,),
                ).fetchone()
                if (
                    row is not None
                    and row["status"] == encoded["status"]
                    and row["active_tools_json"] == encoded["active_tools_json"]
                    and row["session_count"] == encoded["session_count"]
                    and (time.time() - float(row["last_seen"] or 0.0)) <= 80.0
                ):
                    should_bump = False
        with self._transaction(bump_mtime=should_bump) as db:
            _write(db, "machines", "machine_id", encoded)

    def upsert_edges(self, edges: Iterable[GraphEdge]) -> None:
        with self._transaction() as db:
            for edge in edges:
                _write(db, "edges", "edge_id", _encode(edge))

    def replace_clusters_and_relay_edges(
        self, clusters: Iterable[TopicCluster], relay_edges: Iterable[GraphEdge],
        assignments: Mapping[str, str] | None = None,
    ) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM clusters")
            db.execute("DELETE FROM edges WHERE kind='relay'")
            db.execute("UPDATE sessions SET cluster_id=NULL WHERE cluster_id IS NOT NULL")
            for cluster in clusters:
                _write(db, "clusters", "cluster_id", _encode(cluster), insert=True)
            for edge in relay_edges:
                if edge.kind != "relay":
                    raise ValueError("Expected a relay edge")
                _write(db, "edges", "edge_id", _encode(edge), insert=True)
            db.executemany("UPDATE sessions SET cluster_id=? WHERE uid=?",
                           ((cluster, uid) for uid, cluster in (assignments or {}).items()))

    def search_fts(self, query: str, limit: int = 50) -> list[dict]:
        if not query.strip() or limit <= 0:
            return []
        terms = " AND ".join('"' + term.replace('"', '""') + '"' for term in query.split())
        return self._rows("""SELECT sessions.* FROM sessions_fts
            JOIN sessions ON sessions.rowid=sessions_fts.rowid
            WHERE sessions_fts MATCH ? ORDER BY rank, updated_at DESC LIMIT ?""", (terms, limit))

    def get_user_override(self, target_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM user_overrides WHERE target_id=?", (target_id,))
        return rows[0] if rows else None

    def set_user_override(self, target_id: str, target_type: str = "session", **changes: Any) -> None:
        if changes.keys() - _OVERRIDES:
            raise ValueError("Unknown override field")
        with self._transaction() as db:
            _write(db, "user_overrides", "target_id", dict(
                target_id=target_id, target_type=target_type, updated_at=time.time(),
                **SecretScrubber.scrub_value(changes)))

    def create_dispatch(self, ticket: DispatchTicket) -> str:
        with self._transaction() as db:
            _write(db, "dispatches", "id", _encode(ticket), insert=True)
        return ticket.id

    def list_dispatches(self, target_machine: str | None = None, status: str | None = None) -> list[dict]:
        return self._rows("""SELECT * FROM dispatches WHERE (? IS NULL OR target_machine=?)
            AND (? IS NULL OR status=?) ORDER BY created_at DESC""",
            (target_machine, target_machine, status, status))

    def update_dispatch(self, dispatch_id: str, status: str, reply: str | None = None) -> None:
        with self._transaction() as db:
            cursor = db.execute("""UPDATE dispatches SET status=?, reply=coalesce(?,reply),
                updated_at=? WHERE id=?""", (status, SecretScrubber.scrub_value(reply),
                                            time.time(), dispatch_id))
            if not cursor.rowcount:
                raise KeyError(dispatch_id)

    def get_dispatch(self, dispatch_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM dispatches WHERE id=?", (dispatch_id,))
        return rows[0] if rows else None

    def list_machines(self) -> list[dict]:
        return self._rows("SELECT * FROM machines ORDER BY last_seen DESC")

    def list_sessions(
        self,
        machine_id: str | None = None,
        tool: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        return self._rows(
            """SELECT * FROM sessions
               WHERE (? IS NULL OR machine_id=?)
                 AND (? IS NULL OR tool=?)
                 AND (? IS NULL OR status=?)
               ORDER BY updated_at DESC""",
            (machine_id, machine_id, tool, tool, status, status),
        )

    def get_session(self, uid: str) -> dict | None:
        rows = self._rows("SELECT * FROM sessions WHERE uid=?", (uid,))
        return rows[0] if rows else None

    def list_edges(self, kind: str | None = None) -> list[dict]:
        return self._rows(
            "SELECT * FROM edges WHERE (? IS NULL OR kind=?)",
            (kind, kind),
        )

    def list_clusters(self) -> list[dict]:
        return self._rows("SELECT * FROM clusters ORDER BY updated_at DESC")

    def list_user_overrides(self) -> dict[str, dict]:
        rows = self._rows("SELECT * FROM user_overrides")
        return {row["target_id"]: row for row in rows}

    def delete_user_override(self, target_id: str) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM user_overrides WHERE target_id=?", (target_id,))

    def get_llm_cache(self, content_hash: str) -> dict | None:
        rows = self._rows("SELECT payload_json FROM llm_cache WHERE content_hash=?", (content_hash,))
        return rows[0].get("payload") if rows else None

    def list_llm_cache(self) -> dict[str, dict]:
        rows = self._rows("SELECT content_hash, model, payload_json FROM llm_cache")
        out: dict[str, dict] = {}
        for r in rows:
            payload = r.get("payload")
            if isinstance(payload, dict):
                out[r["content_hash"]] = {**payload, "_model": r.get("model") or ""}
        return out

    def set_llm_cache(self, content_hash: str, model: str, payload: dict) -> None:
        self.set_llm_cache_batch([(content_hash, model, payload)])

    def set_llm_cache_batch(self, entries: Iterable[tuple[str, str, dict]]) -> int:
        now = time.time()
        count = 0
        with self._transaction() as db:
            for content_hash, model, payload in entries:
                if not content_hash or not isinstance(payload, dict):
                    continue
                _write(
                    db,
                    "llm_cache",
                    "content_hash",
                    {
                        "content_hash": str(content_hash),
                        "model": str(model or ""),
                        "payload_json": json.dumps(SecretScrubber.scrub_value(payload), ensure_ascii=False),
                        "updated_at": now,
                    },
                )
                count += 1
        return count
