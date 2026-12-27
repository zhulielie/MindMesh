import json
import sqlite3
from pathlib import Path

from ..models import SessionRecord
from .base import (SOURCE_ERRORS, ScanResult, clean_display_title, columns, edge_for,
                   logger, message_text, open_sqlite_readonly, parse_timestamp, recent_status)

_LATEST = """
WITH wanted(thread_id) AS (VALUES {values})
SELECT wanted.thread_id, coalesce((
    SELECT substr(item.item_json,1,65536) FROM thread_turns AS turn
    CROSS JOIN thread_items AS item
    WHERE turn.thread_id=wanted.thread_id AND item.thread_id=turn.thread_id
      AND item.turn_id=turn.turn_id AND item.item_id=turn.final_agent_item_id
      AND item.item_type='agentMessage'
    ORDER BY turn.rollout_ordinal DESC LIMIT 1
), (
    SELECT substr(recent.item_json,1,65536) FROM (
        SELECT item_json,item_type FROM thread_items WHERE thread_id=wanted.thread_id
        ORDER BY rollout_ordinal DESC LIMIT 32
    ) AS recent WHERE recent.item_type='agentMessage' LIMIT 1
)) FROM wanted
"""


def _history_query(db: sqlite3.Connection) -> str:
    items = columns(db, "thread_items")
    turns = columns(db, "thread_turns")
    if {"thread_id", "item_json", "item_id", "turn_id", "rollout_ordinal"} <= items and {
        "thread_id", "turn_id", "final_agent_item_id", "rollout_ordinal"
    } <= turns:
        return _LATEST
    payload = next((key for key in ("item_json", "text", "content", "payload_json") if key in items), None)
    if not payload:
        raise ValueError("Unsupported history payload")
    order = next((key for key in ("rollout_ordinal", "created_at_ms", "position", "ordinal")
                  if key in items), "rowid")
    join = ""
    thread = "item.thread_id"
    if "thread_id" not in items:
        turn_key = "turn_id" if "turn_id" in turns else "id"
        join = f"JOIN thread_turns AS turn ON turn.{turn_key}=item.turn_id"
        thread = "turn.thread_id"
        order = f"turn.rowid DESC, item.{order}"
    else:
        order = f"item.{order}"
    return f"""WITH wanted(thread_id) AS (VALUES {{values}}), ranked AS (
        SELECT {thread} AS source, item.{payload} AS payload,
        row_number() OVER (PARTITION BY {thread} ORDER BY {order} DESC) AS rank
        FROM thread_items AS item {join} JOIN wanted ON wanted.thread_id={thread}
        WHERE item.item_type='agentMessage')
        SELECT source, substr(payload,1,65536) FROM ranked WHERE rank=1"""


def _last_messages(path: Path, ids: list[str]) -> dict[str, str]:
    messages = {}
    if not ids or not path.is_file():
        return messages
    try:
        with open_sqlite_readonly(path) as db:
            query = _history_query(db)
            for start in range(0, len(ids), 800):
                batch = ids[start:start + 800]
                sql = query.format(values=",".join(["(?)"] * len(batch)))
                for source, payload in db.execute(sql, batch):
                    if not payload:
                        continue
                    try:
                        text = message_text(json.loads(payload))
                    except (ValueError, RecursionError):
                        text = "" if payload.lstrip().startswith(("{", "[")) else payload
                    if text:
                        messages[source] = text
    except SOURCE_ERRORS as error:
        logger.warning("Codex history skipped (%s)", type(error).__name__)
    return messages


def _projects(db: sqlite3.Connection) -> tuple[dict, dict]:
    names, roots = {}, {}
    if {"id", "name"} <= columns(db, "projects"):
        names = dict(db.execute("SELECT id,name FROM projects"))
    fields = columns(db, "project_roots")
    if {"project_id", "path"} <= fields:
        order = " ORDER BY position" if "position" in fields else ""
        for project, path in db.execute("SELECT project_id,path FROM project_roots" + order):
            roots.setdefault(project, path)
    return names, roots


class CodexAdapter:
    tool = "codex"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path.home() / ".codex"

    def scan(self, machine_id: str) -> ScanResult:
        path = self.root / "state_5.sqlite"
        if not path.is_file():
            return [], []
        with open_sqlite_readonly(path) as db:
            names, roots = _projects(db)
            parents = {}
            if columns(db, "thread_spawn_edges"):
                parents = dict(db.execute("SELECT child_thread_id,parent_thread_id FROM thread_spawn_edges"))
            fields = columns(db, "threads") & {
                "id", "title", "cwd", "git_origin_url", "git_branch", "model", "tokens_used",
                "created_at", "created_at_ms", "updated_at", "updated_at_ms", "archived",
                "preview", "first_user_message", "project_id", "reasoning_effort"}
            rows = [dict(row) for row in db.execute(f"SELECT {','.join(sorted(fields))} FROM threads")]
        messages = _last_messages(self.root / "thread_history_1.sqlite", [row["id"] for row in rows])
        sessions, edges = [], []
        for row in rows:
            source = row["id"]
            project = row.get("project_id")
            prompt = row.get("first_user_message") or ""
            preview = row.get("preview") or ""
            raw = row.get("title") or prompt or preview
            updated = parse_timestamp(row.get("updated_at_ms") or row.get("updated_at"))
            archived = bool(row.get("archived"))
            session = SessionRecord(machine_id, "codex", source, clean_display_title(raw),
                raw_title=raw, summary=preview, first_prompt=prompt, last_message=messages.get(source, preview),
                status=recent_status(updated, archived), archived=archived,
                cwd=row.get("cwd") or roots.get(project) or "", git_branch=row.get("git_branch") or "",
                git_origin_url=row.get("git_origin_url") or "", model=row.get("model") or "",
                tokens_used=row.get("tokens_used") or 0, parent_source_id=parents.get(source) or "",
                created_at=parse_timestamp(row.get("created_at_ms") or row.get("created_at")),
                updated_at=updated, raw_meta={"project_id": project, "project": names.get(project),
                                              "reasoning_effort": row.get("reasoning_effort")})
            sessions.append(session)
            if session.parent_source_id:
                edges.append(edge_for(session, session.parent_source_id, "spawn"))
        return sessions, edges
