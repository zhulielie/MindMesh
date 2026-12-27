#!/usr/bin/env python3
"""Standalone zero-dependency read-only Probe Agent for RelayAtlas.

Works on Windows, Linux, and macOS with Python 3.9+ standard library only.
Can be run as a module (`python -m relayatlas.probe_agent`), as a single file
copied to any LAN/Tailscale machine, or streamed over SSH (`python - --once`).

Security guarantees:
- Strictly read-only access to host AI tool databases (`?mode=ro` + temp copy fallback).
- Scrubs API keys, tokens, private keys, and URL credentials LOCALLY before transit.
- Signs every Hub request with HMAC-SHA256 (`X-Relay-Node`, `X-Relay-Ts`, `X-Relay-Sig`).
- Never executes arbitrary shell commands by default; incoming dispatches are written
  to a local inbox file unless `--allow-codex-exec` is explicitly enabled.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

PROBE_VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Built-in Secret Scrubber (runs locally before any network transmit)
# ---------------------------------------------------------------------------
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.MULTILINE,
        ),
        "[REDACTED:PRIVATE_KEY]",
    ),
    (re.compile(r"\bsk-(?:proj-|live-|test-|ant-[a-zA-Z0-9_-]+)?[A-Za-z0-9_-]{16,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED:GOOGLE_KEY]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b"), "[REDACTED:SLACK_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:AWS_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"), "Bearer [REDACTED:TOKEN]"),
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@"), r"\1[REDACTED:CREDS]@"),
    (
        re.compile(r"""(?i)\b(api[_-]?key|secret|token|password|passwd|pwd)\b["']?(\s*[:=]\s*['"]?)([^\s'",;]{8,})(['"]?)"""),
        r"\1\2[REDACTED:SECRET]\4",
    ),
]


def scrub_text(text: str | None) -> str:
    if not text:
        return ""
    out = str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


# ---------------------------------------------------------------------------
# Path, Timestamp & SQLite Read-Only Utilities
# ---------------------------------------------------------------------------
def normalize_path(raw: str | None) -> str:
    if not raw:
        return ""
    s = str(raw).strip()
    if s.startswith("file:///"):
        s = urllib.parse.unquote(s[8:])
        if not re.match(r"^[A-Za-z]:", s):
            s = "/" + s
    elif s.startswith("file://"):
        s = urllib.parse.unquote(s[7:])
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]
    elif s.startswith("\\\\?\\"):
        s = s[4:]
    return s.replace("\\", "/") if "/" in s and not re.match(r"^[A-Za-z]:\\", s) else s


def clean_display_title(raw: str | None, fallback: str = "Untitled Session", max_len: int = 72) -> str:
    text = scrub_text(raw or "")
    for line in text.splitlines():
        cleaned = re.sub(r"^[#>*`\-\s]+", "", line).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if cleaned and not cleaned.startswith("```"):
            return cleaned[:max_len - 3].rstrip() + "..." if len(cleaned) > max_len else cleaned
    return fallback


def parse_timestamp(val: Any) -> float:
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        return num / 1000.0 if num > 1e12 else num
    s = str(val).strip()
    if not s:
        return 0.0
    try:
        num = float(s)
        return num / 1000.0 if num > 1e12 else num
    except ValueError:
        pass
    # Truncate Go/Rust 7-9 digit fractional seconds to 6 digits for Python fromisoformat
    s = re.sub(r"\.(\d{6})\d+", r".\1", s)
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def recent_status(updated_at: float, archived: bool = False, running: bool = False) -> str:
    if archived:
        return "paused"
    if running:
        return "doing"
    if updated_at and (time.time() - updated_at) <= 48 * 3600:
        return "doing"
    return "done"


@contextlib.contextmanager
def open_sqlite_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    if not db_path.exists():
        raise FileNotFoundError(db_path)
    resolved = db_path.resolve()
    with resolved.open("rb") as f:
        wal_mode = f.read(20)[18:20] == b"\x02\x02"
    missing_sidecar = wal_mode and not all(
        Path(str(resolved) + suffix).exists() for suffix in ("-wal", "-shm")
    )
    uri = f"file:{resolved.as_posix()}?mode=ro"
    tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    conn: sqlite3.Connection | None = None
    try:
        if not missing_sidecar:
            try:
                conn = sqlite3.connect(uri, uri=True, timeout=1.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            except sqlite3.OperationalError:
                if conn is not None:
                    conn.close()
                    conn = None
        if conn is None:
            tmp_dir = tempfile.TemporaryDirectory(prefix="relayatlas_ro_")
            dst = Path(tmp_dir.name) / resolved.name
            shutil.copy2(resolved, dst)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(resolved) + suffix)
                if sidecar.exists():
                    shutil.copy2(sidecar, Path(tmp_dir.name) / sidecar.name)
            conn = sqlite3.connect(f"file:{dst.resolve().as_posix()}?mode=ro", uri=True, timeout=1.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        if conn is not None:
            conn.close()
        if tmp_dir is not None:
            tmp_dir.cleanup()


def compute_hash(parts: list[Any]) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p or "").encode("utf-8", errors="replace"))
        h.update(b"\x1f")
    return h.hexdigest()[:24]


def _make_record(
    machine_id: str,
    tool: str,
    source_id: str,
    raw_title: str,
    summary: str = "",
    first_prompt: str = "",
    last_message: str = "",
    status: str = "done",
    cwd: str = "",
    git_origin_url: str = "",
    git_branch: str = "",
    model: str = "",
    tokens_used: int = 0,
    step_count: int = 0,
    parent_source_id: str = "",
    created_at: float = 0.0,
    updated_at: float = 0.0,
    tags: list[str] | None = None,
    artifacts: list[str] | None = None,
    archived: bool = False,
    raw_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    uid = f"{machine_id}:{tool}:{source_id}"
    s_raw_title = scrub_text(raw_title)
    s_title = clean_display_title(s_raw_title or first_prompt or source_id)
    s_summary = scrub_text(summary)[:1200]
    s_first = scrub_text(first_prompt)[:1200]
    s_last = scrub_text(last_message)[:1200]
    s_cwd = normalize_path(cwd)
    s_git = scrub_text(git_origin_url)
    s_tags = [scrub_text(t) for t in (tags or []) if t]
    s_artifacts = [scrub_text(normalize_path(a)) for a in (artifacts or []) if a]
    c_hash = compute_hash([uid, s_title, s_summary, status, s_cwd, updated_at, step_count, tokens_used, parent_source_id])
    return {
        "uid": uid,
        "machine_id": machine_id,
        "tool": tool,
        "source_id": source_id,
        "title": s_title,
        "raw_title": s_raw_title[:400],
        "summary": s_summary,
        "first_prompt": s_first,
        "last_message": s_last,
        "status": status,
        "cwd": s_cwd,
        "git_origin_url": s_git,
        "git_branch": git_branch or "",
        "model": model or "",
        "tokens_used": int(tokens_used or 0),
        "step_count": int(step_count or 0),
        "parent_source_id": parent_source_id or "",
        "created_at": float(created_at or updated_at or 0.0),
        "updated_at": float(updated_at or created_at or 0.0),
        "tags": s_tags,
        "artifacts": s_artifacts,
        "content_hash": c_hash,
        "archived": bool(archived),
        "raw_meta": raw_meta or {},
    }


def _extract_msg_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(filter(None, (_extract_msg_text(v) for v in value)))
    if isinstance(value, dict):
        for key in ("text", "content", "parts", "message", "prompt", "value", "body"):
            if value.get(key):
                return _extract_msg_text(value[key])
    return ""


def _codex_last_messages(codex_dir: Path, ids: list[str]) -> dict[str, str]:
    hist_path = codex_dir / "thread_history_1.sqlite"
    if not ids or not hist_path.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        with open_sqlite_readonly(hist_path) as db:
            for start in range(0, len(ids), 400):
                batch = ids[start : start + 400]
                vals = ",".join(["(?)"] * len(batch))
                sql = f"""
                WITH wanted(thread_id) AS (VALUES {vals})
                SELECT wanted.thread_id, (
                    SELECT substr(item.item_json, 1, 32768)
                    FROM thread_turns AS turn
                    CROSS JOIN thread_items AS item
                    WHERE turn.thread_id = wanted.thread_id
                      AND item.thread_id = turn.thread_id
                      AND item.turn_id = turn.turn_id
                      AND item.item_id = turn.final_agent_item_id
                      AND item.item_type = 'agentMessage'
                    ORDER BY turn.rollout_ordinal DESC LIMIT 1
                ) FROM wanted
                """
                for tid, payload in db.execute(sql, batch):
                    if not payload:
                        continue
                    try:
                        txt = _extract_msg_text(json.loads(payload))
                    except (ValueError, RecursionError):
                        txt = "" if str(payload).lstrip().startswith(("{", "[")) else str(payload)
                    if txt:
                        out[str(tid)] = txt[:1000]
    except Exception:
        return out
    return out


# ---------------------------------------------------------------------------
# Read-Only Host Scanners (Codex, Antigravity, Claude, OpenCode, WorkBuddy, Doubao, Grok)
# ---------------------------------------------------------------------------
def scan_codex(machine_id: str, limit: int = 400) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    codex_dir = Path.home() / ".codex"
    db_path = codex_dir / "state_5.sqlite"
    if not db_path.exists():
        return [], []
    sessions: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    with open_sqlite_readonly(db_path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(threads)").fetchall()}
        wanted = [
            "id", "created_at", "updated_at", "source", "cwd", "title", "tokens_used",
            "archived", "git_branch", "git_origin_url", "first_user_message",
            "model", "reasoning_effort", "preview", "attached_thread_parent_id",
        ]
        select_cols = [c if c in cols else f"NULL AS {c}" for c in wanted]
        rows = conn.execute(
            f"SELECT {', '.join(select_cols)} FROM threads ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        spawn_parents: dict[str, str] = {}
        try:
            for erow in conn.execute("SELECT parent_thread_id, child_thread_id, status FROM thread_spawn_edges").fetchall():
                p_id, c_id = str(erow["parent_thread_id"]), str(erow["child_thread_id"])
                spawn_parents[c_id] = p_id
                edges.append({
                    "edge_id": f"spawn:{machine_id}:{p_id}->{c_id}",
                    "src_uid": f"{machine_id}:codex:{p_id}",
                    "dst_uid": f"{machine_id}:codex:{c_id}",
                    "kind": "spawn",
                    "weight": 1.0,
                    "label": "subagent",
                    "meta": {"status": erow["status"]},
                })
        except sqlite3.OperationalError:
            pass

    last_msgs = _codex_last_messages(codex_dir, [str(r["id"]) for r in rows])
    for r in rows:
        sid = str(r["id"])
        created = parse_timestamp(r["created_at"])
        updated = parse_timestamp(r["updated_at"])
        archived = bool(r["archived"])
        parent_id = spawn_parents.get(sid) or str(r["attached_thread_parent_id"] or "")
        raw_title = str(r["title"] or r["preview"] or r["first_user_message"] or sid)
        preview = str(r["preview"] or r["first_user_message"] or "")
        last_msg = last_msgs.get(sid, "")
        tags = [t for t in [r["source"], r["model"], r["reasoning_effort"]] if t]
        sessions.append(_make_record(
            machine_id=machine_id,
            tool="codex",
            source_id=sid,
            raw_title=raw_title,
            summary=preview[:600],
            first_prompt=str(r["first_user_message"] or "")[:800],
            last_message=last_msg[:1000],
            status=recent_status(updated, archived=archived),
            cwd=str(r["cwd"] or ""),
            git_origin_url=str(r["git_origin_url"] or ""),
            git_branch=str(r["git_branch"] or ""),
            model=str(r["model"] or ""),
            tokens_used=int(r["tokens_used"] or 0),
            parent_source_id=parent_id,
            created_at=created,
            updated_at=updated,
            tags=tags,
            archived=archived,
            raw_meta={"source": r["source"], "reasoning_effort": r["reasoning_effort"]},
        ))
    return sessions, edges


def scan_antigravity(machine_id: str, limit: int = 300) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ag_dir = Path.home() / ".gemini" / "antigravity"
    db_path = ag_dir / "conversation_summaries.db"
    if not db_path.exists():
        return [], []
    sessions: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    with open_sqlite_readonly(db_path) as conn:
        parent_map: dict[str, str] = {}
        try:
            for prow in conn.execute("SELECT conversation_id, parent_id FROM conversation_parents").fetchall():
                c_id, p_id = str(prow["conversation_id"]), str(prow["parent_id"])
                parent_map[c_id] = p_id
        except sqlite3.OperationalError:
            pass
        rows = conn.execute(
            """SELECT conversation_id, title, preview, step_count, last_modified_time,
                      workspace_uris, status, source, parent_conversation_id,
                      not_fully_idle, killed, last_user_input_time
               FROM conversation_summaries
               ORDER BY last_modified_time DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        for r in rows:
            sid = str(r["conversation_id"])
            updated = parse_timestamp(r["last_modified_time"])
            created = parse_timestamp(r["last_user_input_time"]) or updated
            running = bool(r["not_fully_idle"]) or "RUNNING" in str(r["status"] or "").upper()
            killed = bool(r["killed"])
            parent_id = parent_map.get(sid) or str(r["parent_conversation_id"] or "")
            raw_ws = str(r["workspace_uris"] or "").strip()
            cwd = ""
            if raw_ws:
                try:
                    parsed_ws = json.loads(raw_ws)
                    if isinstance(parsed_ws, list) and parsed_ws:
                        cwd = normalize_path(str(parsed_ws[0]))
                    elif isinstance(parsed_ws, str):
                        cwd = normalize_path(parsed_ws)
                except json.JSONDecodeError:
                    cwd = normalize_path(raw_ws.split(",")[0].strip())
            if parent_id:
                edges.append({
                    "edge_id": f"parent:{machine_id}:{parent_id}->{sid}",
                    "src_uid": f"{machine_id}:antigravity:{parent_id}",
                    "dst_uid": f"{machine_id}:antigravity:{sid}",
                    "kind": "parent",
                    "weight": 1.0,
                    "label": "subagent",
                    "meta": {},
                })
            sessions.append(_make_record(
                machine_id=machine_id,
                tool="antigravity",
                source_id=sid,
                raw_title=str(r["title"] or r["preview"] or sid),
                summary=str(r["preview"] or ""),
                status=recent_status(updated, archived=killed, running=running),
                cwd=cwd,
                step_count=int(r["step_count"] or 0),
                parent_source_id=parent_id,
                created_at=created,
                updated_at=updated,
                tags=["antigravity", str(r["source"] or "").strip()],
                archived=killed,
                raw_meta={"raw_status": r["status"]},
            ))
    return sessions, edges


_PROBE_TRIVIAL = {
    "", "hi", "hello", "hey", "ping", "test", "ok", "okay", "1", "2",
    "\u5728\u5417", "\u5728\u4e48", "\u4f60\u597d", "\u60a8\u597d", "\u7ee7\u7eed", "\u597d\u7684",
}


def _is_trivial_prompt(text: str) -> bool:
    s = re.sub(r"^[\s\W_]+|[\s\W_]+$", "", (text or "").strip().lower(), flags=re.UNICODE)
    return s in _PROBE_TRIVIAL


def scan_claude(machine_id: str, limit: int = 150) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cl_dir = Path.home() / ".claude"
    if not cl_dir.exists():
        return [], []
    by_sid: dict[str, dict[str, Any]] = {}

    def ingest_event(obj: dict[str, Any], fallback_sid: str = "") -> None:
        sid = str(obj.get("sessionId") or fallback_sid).strip()
        if not sid:
            return
        ts = parse_timestamp(obj.get("timestamp"))
        entry = by_sid.setdefault(sid, {"cwd": "", "first_prompt": "", "last_message": "", "created_at": 0.0, "updated_at": 0.0, "count": 0})
        cwd = str(obj.get("cwd") or obj.get("project") or "")
        if cwd and not entry["cwd"]:
            entry["cwd"] = cwd
        if ts:
            entry["created_at"] = min(entry["created_at"], ts) if entry["created_at"] else ts
            entry["updated_at"] = max(entry["updated_at"], ts)
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        role = str(msg.get("role") or obj.get("type") or ("user" if "display" in obj else "")).lower()
        text = _extract_msg_text(msg or obj.get("display") or "")
        if not text:
            return
        if role == "user":
            if not entry["first_prompt"] or (_is_trivial_prompt(entry["first_prompt"]) and not _is_trivial_prompt(text)):
                entry["first_prompt"] = text[:800]
        elif role == "assistant":
            entry["last_message"] = text[:1000]
        entry["count"] += 1

    hist = cl_dir / "history.jsonl"
    if hist.exists():
        with hist.open("rb") as f:
            size = f.seek(0, 2)
            tail_bytes = 512 * 1024
            f.seek(max(0, size - tail_bytes))
            raw_chunk = f.read(tail_bytes).decode("utf-8", errors="replace")
        raw_lines = raw_chunk.splitlines()[1:] if size > tail_bytes else raw_chunk.splitlines()
        for line in raw_lines[-2000:]:
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                ingest_event(ev)

    proj_dir = cl_dir / "projects"
    if proj_dir.is_dir():
        proj_files = sorted(
            proj_dir.glob("*/*.jsonl"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )[: min(limit, 120)]
        for fp in proj_files:
            try:
                sz = fp.stat().st_size
                with fp.open("rb") as f:
                    chunks = [f.read()] if sz <= 96 * 1024 else [f.read(32 * 1024)]
                    if sz > 96 * 1024:
                        f.seek(max(0, sz - 64 * 1024))
                        chunks.append(f.read(64 * 1024))
                for idx, chunk in enumerate(chunks):
                    lines = chunk.splitlines()
                    if sz > 96 * 1024:
                        lines = lines[:-1] if idx == 0 else lines[1:]
                    for raw_l in lines:
                        try:
                            ev = json.loads(raw_l)
                        except (ValueError, RecursionError):
                            continue
                        if isinstance(ev, dict):
                            ingest_event(ev, fp.stem)
            except OSError:
                continue

    sessions: list[dict[str, Any]] = []
    for sid, info in sorted(by_sid.items(), key=lambda kv: kv[1]["updated_at"], reverse=True)[:limit]:
        if not (info["first_prompt"] or info["last_message"]):
            continue
        sessions.append(_make_record(
            machine_id=machine_id,
            tool="claude",
            source_id=sid,
            raw_title=info["first_prompt"] or info["last_message"] or sid,
            summary=(info["last_message"] or info["first_prompt"])[:600],
            first_prompt=info["first_prompt"][:800],
            last_message=info["last_message"][:1000],
            status=recent_status(info["updated_at"]),
            cwd=info["cwd"],
            step_count=info["count"],
            created_at=info["created_at"],
            updated_at=info["updated_at"],
            tags=["claude-code"],
        ))
    return sessions, []


def scan_opencode(machine_id: str, limit: int = 200) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    db_path = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    if not db_path.exists():
        return [], []
    sessions: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    with open_sqlite_readonly(db_path) as conn:
        rows = conn.execute(
            """SELECT s.id, s.project_id, s.parent_id, s.directory, s.title, s.agent, s.model,
                      s.tokens_input, s.tokens_output, s.time_created, s.time_updated, s.time_archived,
                      p.worktree AS project_worktree, p.name AS project_name
               FROM session_v2 s
               LEFT JOIN project p ON p.id = s.project_id
               ORDER BY s.time_updated DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        for r in rows:
            sid = str(r["id"])
            created = parse_timestamp(r["time_created"])
            updated = parse_timestamp(r["time_updated"])
            archived = bool(r["time_archived"])
            parent_id = str(r["parent_id"] or "")
            cwd = str(r["directory"] or r["project_worktree"] or "")
            if parent_id:
                edges.append({
                    "edge_id": f"parent:{machine_id}:{parent_id}->{sid}",
                    "src_uid": f"{machine_id}:opencode:{parent_id}",
                    "dst_uid": f"{machine_id}:opencode:{sid}",
                    "kind": "parent",
                    "weight": 1.0,
                    "label": "fork",
                    "meta": {},
                })
            sessions.append(_make_record(
                machine_id=machine_id,
                tool="opencode",
                source_id=sid,
                raw_title=str(r["title"] or sid),
                summary=str(r["project_name"] or r["title"] or ""),
                status=recent_status(updated, archived=archived),
                cwd=cwd,
                model=str(r["model"] or ""),
                tokens_used=int(r["tokens_input"] or 0) + int(r["tokens_output"] or 0),
                parent_source_id=parent_id,
                created_at=created,
                updated_at=updated,
                tags=["opencode", str(r["agent"] or "").strip()],
                archived=archived,
            ))
    return sessions, edges


def scan_grok(machine_id: str, limit: int = 100) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    dl = Path.home() / "Downloads"
    if not dl.is_dir():
        return [], []
    sessions: list[dict[str, Any]] = []
    files = sorted(dl.glob("grok-bot-export*.json"))
    for fp in files:
        try:
            if fp.stat().st_size > 64 * 1024 * 1024:
                continue
            data = json.loads(fp.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, ValueError):
            continue
        if not (isinstance(data, dict) and "grok" in str(data.get("format")).lower() and isinstance(data.get("bots"), list)):
            continue
        stamp = fp.stat().st_mtime
        for bot in data["bots"]:
            if not isinstance(bot, dict):
                continue
            bname = str(bot.get("title") or bot.get("name") or "").strip()
            if not bname:
                continue
            prefix = "bot-" + hashlib.sha256(bname.encode("utf-8")).hexdigest()[:20]
            for key, label, raw_val in (
                ("instructions", "Instructions", bot.get("instructions")),
                ("memories", "Memory bank", bot.get("memories")),
                ("user_facts", "User facts", bot.get("user_facts")),
            ):
                if not raw_val:
                    continue
                body = "\n".join(str(x) for x in raw_val) if isinstance(raw_val, list) else str(raw_val)
                if not body.strip():
                    continue
                sessions.append(_make_record(
                    machine_id=machine_id,
                    tool="grok",
                    source_id=f"{prefix}:{key}",
                    raw_title=f"{bname} - {label}",
                    summary=body[:600],
                    first_prompt=body[:800] if key == "instructions" else "",
                    status="done",
                    created_at=stamp,
                    updated_at=stamp,
                    tags=["bot", key],
                    raw_meta={"bot": bname},
                ))
            if len(sessions) >= limit:
                break
    return sessions[:limit], []


def scan_workbuddy(machine_id: str, limit: int = 200) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    wb_root = Path.home() / ".workbuddy"
    db_path = wb_root / "workbuddy.db"
    if not db_path.is_file():
        return [], []
    sessions: list[dict[str, Any]] = []
    usage_map: dict[str, int] = {}
    spaces_map: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    with open_sqlite_readonly(db_path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if not cols:
            return [], []
        try:
            for sid, used in conn.execute("SELECT session_id, used FROM session_usage").fetchall():
                if sid and used:
                    usage_map[str(sid)] = int(used)
        except sqlite3.OperationalError:
            pass
        try:
            for sp_id, sp_name in conn.execute("SELECT id, name FROM spaces").fetchall():
                if sp_id and sp_name:
                    spaces_map[str(sp_id)] = str(sp_name)
        except sqlite3.OperationalError:
            pass
        wanted = [
            "id", "cwd", "title", "custom_title", "status", "created_at", "updated_at",
            "deleted_at", "model", "mode", "source_mode", "last_activity_at",
            "session_settings", "group_title", "space_id",
        ]
        sel = [c if c in cols else f"NULL AS {c}" for c in wanted]
        rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT {', '.join(sel)} FROM sessions ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        ]

    active = [
        r for r in rows
        if not r.get("deleted_at")
        and (str(r.get("custom_title") or r.get("title") or "").strip() or "wbHomeTaskPrewarm" not in str(r.get("session_settings") or ""))
    ]
    snippets: dict[str, tuple[str, str]] = {}
    proj_dir = wb_root / "projects"
    wanted_ids = {str(r["id"]) for r in active if r.get("id")}
    if proj_dir.is_dir() and wanted_ids:
        for fp in sorted((p for p in proj_dir.glob("*/*.jsonl") if p.stem in wanted_ids), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
            prompt = answer = ""
            try:
                sz = fp.stat().st_size
                with fp.open("rb") as f:
                    chunks = [f.read()] if sz <= 96 * 1024 else [f.read(32 * 1024)]
                    if sz > 96 * 1024:
                        f.seek(max(0, sz - 64 * 1024))
                        chunks.append(f.read(64 * 1024))
                for idx, chunk in enumerate(chunks):
                    lines = chunk.splitlines()
                    if sz > 96 * 1024:
                        lines = lines[:-1] if idx == 0 else lines[1:]
                    for raw_l in lines:
                        try:
                            ev = json.loads(raw_l)
                        except (ValueError, RecursionError):
                            continue
                        if not isinstance(ev, dict):
                            continue
                        role = str(ev.get("role") or (ev.get("message") or {}).get("role") or "").lower()
                        txt = _extract_msg_text(ev.get("content") or ev.get("message") or "")
                        if not txt:
                            continue
                        if role == "user" and (not prompt or (_is_trivial_prompt(prompt) and not _is_trivial_prompt(txt))):
                            prompt = txt[:800]
                        elif role == "assistant":
                            answer = txt[:800]
            except OSError:
                continue
            if prompt or answer:
                snippets[fp.stem] = (prompt, answer)

    for r in active:
        sid = str(r.get("id") or "").strip()
        if not sid:
            continue
        prompt, answer = snippets.get(sid, ("", ""))
        title = str(r.get("custom_title") or r.get("title") or "").strip()
        if not (title or prompt or answer):
            continue
        updated = parse_timestamp(r.get("last_activity_at") or r.get("updated_at") or r.get("created_at"))
        created = parse_timestamp(r.get("created_at")) or updated
        running = str(r.get("status") or "").lower() in ("working", "running")
        space_name = spaces_map.get(str(r.get("space_id") or ""), "")
        sessions.append(_make_record(
            machine_id=machine_id,
            tool="workbuddy",
            source_id=sid,
            raw_title=title or prompt or answer,
            summary=(answer or prompt or title)[:600],
            first_prompt=prompt[:800],
            last_message=answer[:1000],
            status=recent_status(updated, running=running),
            cwd=str(r.get("cwd") or ""),
            model=str(r.get("model") or ""),
            tokens_used=usage_map.get(sid, 0),
            created_at=created,
            updated_at=updated,
            tags=[t for t in ("workbuddy", str(r.get("mode") or ""), space_name) if t],
            raw_meta={"space": space_name},
        ))
    return sessions, []


def scan_doubao(machine_id: str, limit: int = 150) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    local_app = Path(os.environ.get("LOCALAPPDATA", "")) if os.environ.get("LOCALAPPDATA") else (Path.home() / "AppData" / "Local")
    out: dict[str, dict[str, Any]] = {}
    hist = local_app / "Doubao" / "User Data" / "Default" / "History"
    if hist.is_file():
        try:
            with open_sqlite_readonly(hist) as conn:
                rows = conn.execute(
                    """SELECT url, title, visit_count, last_visit_time FROM urls
                       WHERE url LIKE 'doubao://%/chat/%' OR url LIKE 'https://www.doubao.com/chat/%'
                       ORDER BY last_visit_time DESC LIMIT ?""",
                    (limit,),
                ).fetchall()
            for r in rows:
                url = str(r["url"] or "")
                raw_t = str(r["title"] or "").strip()
                t = re.sub(r"\s*[-\u2013\u2014]\s*\u8c46\u5305$", "", raw_t).strip()
                if not t or t == "\u8c46\u5305":
                    continue
                m = re.search(r"/chat/([A-Za-z0-9_-]{4,64})", url)
                if not m or m.group(1).startswith("local_"):
                    continue
                cid = m.group(1)
                us = float(r["last_visit_time"] or 0)
                ts = max(0.0, (us / 1_000_000.0) - 11644473600.0) if us > 0 else 0.0
                rec = _make_record(
                    machine_id=machine_id,
                    tool="doubao",
                    source_id=cid,
                    raw_title=t,
                    summary=f"Doubao desktop chat: {t}",
                    status=recent_status(ts),
                    step_count=max(1, int(r["visit_count"] or 1)),
                    created_at=ts,
                    updated_at=ts,
                    tags=["doubao", "desktop"],
                    raw_meta={"url": url},
                )
                prev = out.get(rec["uid"])
                if prev is None or rec["updated_at"] >= prev["updated_at"]:
                    out[rec["uid"]] = rec
        except Exception:
            pass

    for root in (Path.home() / "Doubao" / "chats", Path.home() / ".doubao" / "chats"):
        if not root.is_dir():
            continue
        for date_dir in sorted(root.iterdir(), reverse=True)[:40]:
            if not date_dir.is_dir():
                continue
            for chat_dir in sorted(date_dir.iterdir()):
                if not chat_dir.is_dir():
                    continue
                files = [p for p in chat_dir.iterdir() if p.is_file() and not p.name.startswith(".")]
                if not files:
                    continue
                newest = max(p.stat().st_mtime for p in files)
                fnames = [p.name for p in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:5]]
                label = f"Doubao files: {', '.join(fnames[:2])}"
                rec = _make_record(
                    machine_id=machine_id,
                    tool="doubao",
                    source_id=f"ws-{date_dir.name}-{chat_dir.name}",
                    raw_title=label,
                    summary=f"Workspace files ({len(files)}): {', '.join(fnames)}",
                    status=recent_status(newest),
                    cwd=str(chat_dir),
                    step_count=len(files),
                    created_at=newest,
                    updated_at=newest,
                    tags=["doubao", "workspace"],
                    artifacts=[str(p) for p in files[:6]],
                )
                out.setdefault(rec["uid"], rec)
    return list(out.values())[:limit], []


def scan_all(machine_id: str, limit_per_tool: int = 300) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    all_sessions: list[dict[str, Any]] = []
    all_edges: list[dict[str, Any]] = []
    active_tools: list[str] = []
    for name, fn in (
        ("codex", scan_codex),
        ("antigravity", scan_antigravity),
        ("claude", scan_claude),
        ("opencode", scan_opencode),
        ("workbuddy", scan_workbuddy),
        ("doubao", scan_doubao),
        ("grok", scan_grok),
    ):
        try:
            s_list, e_list = fn(machine_id, limit=limit_per_tool)
            if s_list:
                active_tools.append(name)
                all_sessions.extend(s_list)
                all_edges.extend(e_list)
        except Exception as exc:
            sys.stderr.write(f"[probe:{name}] skipped due to error: {exc}\n")
    return all_sessions, all_edges, active_tools


# ---------------------------------------------------------------------------
# HMAC-Signed Hub Transport
# ---------------------------------------------------------------------------
def sign_request(
    token: str,
    body: bytes,
    *,
    method: str = "POST",
    path: str = "",
    machine_id: str = "",
    ts: int | None = None,
    nonce: str | None = None,
) -> tuple[str, str, str]:
    now_ts = str(int(ts if ts is not None else time.time()))
    req_nonce = nonce if nonce is not None else hashlib.sha256(os.urandom(16)).hexdigest()[:24]
    body_hash = hashlib.sha256(body).hexdigest()
    msg = f"{method.upper()}\n{path}\n{machine_id}\n{now_ts}\n{req_nonce}\n{body_hash}".encode("utf-8")
    sig = hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return now_ts, req_nonce, sig


def post_json(hub_url: str, path: str, payload: dict[str, Any], machine_id: str, token: str, timeout: float = 45.0) -> dict[str, Any]:
    url = hub_url.rstrip("/") + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "X-Relay-Node": machine_id,
    }
    if token:
        ts_str, nonce, sig = sign_request(token, body, method="POST", path=path, machine_id=machine_id)
        headers["X-Relay-Ts"] = ts_str
        headers["X-Relay-Nonce"] = nonce
        headers["X-Relay-Sig"] = sig
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_json(hub_url: str, path: str, machine_id: str, token: str, timeout: float = 15.0) -> dict[str, Any]:
    url = hub_url.rstrip("/") + path
    headers = {"X-Relay-Node": machine_id}
    if token:
        ts_str, nonce, sig = sign_request(token, b"", method="GET", path=path, machine_id=machine_id)
        headers["X-Relay-Ts"] = ts_str
        headers["X-Relay-Nonce"] = nonce
        headers["X-Relay-Sig"] = sig
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


_PROBE_XML_BLOCK_RE = re.compile(
    r"<(system-reminder|user_info|identity_context|command-name|command-message|local-command-[a-z-]+|task-notification|environment_details|additional_metadata|context_summary)(?:\s[^>]*)?>[\s\S]*?</\1>",
    re.I,
)
_PROBE_XML_TAIL_RE = re.compile(r"<(?:system-reminder|user_info|identity_context|additional_metadata)(?:\s[^>]*)?>[\s\S]*$", re.I)
_PROBE_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _strip_probe_system_tags(text: str) -> str:
    if not text:
        return ""
    s = _PROBE_XML_BLOCK_RE.sub("", text)
    s = _PROBE_XML_TAIL_RE.sub("", s)
    s = re.sub(r"</?(?:USER_REQUEST|user_query)>", "", s, flags=re.I)
    return s.strip()


def _extract_turn_blocks(content: Any) -> tuple[str, list[str]]:
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return "", []
    texts: list[str] = []
    tools: list[str] = []
    for blk in content:
        if isinstance(blk, str):
            texts.append(blk)
        elif isinstance(blk, dict):
            bt = str(blk.get("type") or "").lower()
            if bt in ("text", "input_text", "output_text"):
                t = str(blk.get("text") or "").strip()
                if t:
                    texts.append(t)
            elif bt in ("tool_use", "tool_call", "function_call"):
                n = str(blk.get("name") or blk.get("tool") or "").strip()
                if n:
                    tools.append(n)
    return "\n".join(texts), tools


def _clean_probe_turn(raw: str) -> str:
    txt = scrub_text(_strip_probe_system_tags(raw)).strip()
    return txt[:4988].rstrip() + "\n...(truncated)" if len(txt) > 5000 else txt


def read_local_transcript(tool: str, source_id: str, max_turns: int = 120) -> dict[str, Any]:
    """Strictly read-only on-demand full transcript reader for standalone probe."""
    sid = (source_id or "").strip()
    t = (tool or "").strip().lower()
    if not sid or not _PROBE_SAFE_ID_RE.fullmatch(sid) or ".." in sid:
        return {"ok": False, "error": "Invalid session id", "turns": []}
    home = Path.home()
    try:
        if t in ("workbuddy", "claude"):
            base = home / (".workbuddy" if t == "workbuddy" else ".claude") / "projects"
            target = None
            if base.is_dir():
                base_root = base.resolve()
                for p in base.glob(f"*/{sid}.jsonl"):
                    try:
                        rp = p.resolve()
                    except OSError:
                        continue
                    if rp.is_file() and rp.is_relative_to(base_root):
                        target = rp
                        break
            if not target:
                return {"ok": False, "error": "本机未找到该会话的完整日志文件", "turns": []}
            sz = target.stat().st_size
            with target.open("rb") as f:
                if sz > 4 * 1024 * 1024:
                    f.seek(sz - 4 * 1024 * 1024)
                    lines = f.read(4 * 1024 * 1024).decode("utf-8", errors="replace").splitlines()[1:]
                else:
                    lines = f.read().decode("utf-8", errors="replace").splitlines()
            turns: list[dict[str, Any]] = []
            for line in lines:
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if isinstance(ev.get("message"), dict):
                    msg = ev["message"]
                    role = str(msg.get("role") or "").lower()
                    content = msg.get("content")
                elif ev.get("type") == "message":
                    role = str(ev.get("role") or "").lower()
                    content = ev.get("content")
                else:
                    continue
                if role not in ("user", "assistant"):
                    continue
                txt, tnames = _extract_turn_blocks(content)
                clean = _clean_probe_turn(txt)
                if clean or tnames:
                    turns.append({"role": role, "text": clean, "tools": tnames[:6], "ts": parse_timestamp(ev.get("timestamp"))})
            return {"ok": True, "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": len(turns) > max_turns}

        if t == "codex":
            hist_db = home / ".codex" / "thread_history_1.sqlite"
            if not hist_db.is_file():
                return {"ok": False, "error": "本机未找到 Codex 历史数据库", "turns": []}
            turns = []
            with open_sqlite_readonly(hist_db) as conn:
                rows = conn.execute(
                    "SELECT item_type, created_at_ms, item_json FROM thread_items WHERE thread_id = ? ORDER BY rollout_ordinal ASC",
                    (sid,),
                ).fetchall()
            for r in rows:
                itype = str(r["item_type"] or "")
                ts = parse_timestamp(r["created_at_ms"])
                try:
                    obj = json.loads(r["item_json"] or "{}")
                except ValueError:
                    continue
                if itype == "userMessage":
                    txt, tnames = _extract_turn_blocks(obj.get("content") or obj.get("text") or "")
                    clean = _clean_probe_turn(txt)
                    if clean:
                        turns.append({"role": "user", "text": clean, "tools": tnames[:6], "ts": ts})
                elif itype == "agentMessage":
                    txt = str(obj.get("text") or "")
                    if not txt:
                        txt, _ = _extract_turn_blocks(obj.get("content") or "")
                    clean = _clean_probe_turn(txt)
                    if clean:
                        turns.append({"role": "assistant", "text": clean, "tools": [], "ts": ts})
            if not turns:
                return {"ok": False, "error": "该 Codex 会话暂无持久化历史轮次", "turns": []}
            return {"ok": True, "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": len(turns) > max_turns}

        if t == "antigravity":
            brain_root = (home / ".gemini" / "antigravity" / "brain").resolve()
            log_path = (brain_root / sid / ".system_generated" / "logs" / "transcript.jsonl").resolve()
            if not log_path.is_relative_to(brain_root) or not log_path.is_file():
                return {"ok": False, "error": "该 Antigravity 会话未生成 transcript 日志", "turns": []}
            sz = log_path.stat().st_size
            with log_path.open("rb") as f:
                if sz > 4 * 1024 * 1024:
                    f.seek(sz - 4 * 1024 * 1024)
                    ag_lines = f.read(4 * 1024 * 1024).decode("utf-8", errors="replace").splitlines()[1:]
                else:
                    ag_lines = f.read().decode("utf-8", errors="replace").splitlines()
            turns = []
            for line in ag_lines[-2000:]:
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                et = str(ev.get("type") or "")
                ts = parse_timestamp(ev.get("created_at"))
                if et == "USER_INPUT":
                    clean = _clean_probe_turn(str(ev.get("content") or ""))
                    if clean:
                        turns.append({"role": "user", "text": clean, "tools": [], "ts": ts})
                elif et == "PLANNER_RESPONSE":
                    tnames = [str(tc.get("name") or "") for tc in (ev.get("tool_calls") or []) if isinstance(tc, dict) and tc.get("name")][:6]
                    clean = _clean_probe_turn(str(ev.get("response") or ev.get("content") or ev.get("text") or ""))
                    if clean or tnames:
                        turns.append({"role": "assistant", "text": clean, "tools": tnames, "ts": ts})
            return {"ok": bool(turns), "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": len(turns) > max_turns, "error": "" if turns else "无可读对话轮次"}

        if t == "opencode":
            db_path = home / ".local" / "share" / "opencode" / "opencode.db"
            if not db_path.is_file():
                return {"ok": False, "error": "本机未找到 OpenCode 数据库", "turns": []}
            turns = []
            with open_sqlite_readonly(db_path) as conn:
                msgs = conn.execute("SELECT id, type, time_created FROM session_message WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()
                parts_map: dict[str, list[Any]] = {}
                for p in conn.execute("SELECT message_id, type, data FROM session_part WHERE session_id = ? ORDER BY ordinal ASC", (sid,)).fetchall():
                    parts_map.setdefault(str(p["message_id"]), []).append(p)
            for m in msgs:
                role = str(m["type"] or "").lower()
                if role not in ("user", "assistant"):
                    continue
                txts, tnames = [], []
                for p in parts_map.get(str(m["id"]), []):
                    pt = str(p["type"] or "").lower()
                    try:
                        pd = json.loads(p["data"] or "{}")
                    except ValueError:
                        pd = {}
                    if pt == "text" and pd.get("text"):
                        txts.append(str(pd["text"]))
                    elif pt == "tool" and pd.get("name"):
                        tnames.append(str(pd["name"]))
                clean = _clean_probe_turn("\n".join(txts))
                if clean or tnames:
                    turns.append({"role": role, "text": clean, "tools": tnames[:6], "ts": parse_timestamp(m["time_created"])})
            return {"ok": bool(turns), "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": len(turns) > max_turns, "error": "" if turns else "暂无消息记录"}

        if t == "doubao":
            return {"ok": False, "error": "豆包本地正文库为加密存储，遵循安全底线不破解，仅展示未加密标题与目录产物。", "turns": []}
        return {"ok": False, "error": f"{t or '该类型'} 会话暂不支持按需原文拉取。", "turns": []}
    except Exception as exc:
        return {"ok": False, "error": f"读取失败：{exc}", "turns": []}


def _process_transcript_jobs(hub_url: str, machine_id: str, token: str, jobs: list[dict[str, Any]]) -> int:
    handled = 0
    for j in jobs:
        req_id = str(j.get("request_id") or "")
        if not req_id:
            continue
        out = read_local_transcript(str(j.get("tool") or ""), str(j.get("source_id") or ""), max_turns=int(j.get("max_turns") or 120))
        out["request_id"] = req_id
        out["machine_id"] = machine_id
        try:
            post_json(hub_url, "/api/v1/probe/transcript-result", out, machine_id, token, timeout=20.0)
            handled += 1
        except Exception as exc:
            sys.stderr.write(f"[probe:transcript] failed for {req_id}: {exc}\n")
    return handled


def handle_transcript_jobs(hub_url: str, machine_id: str, token: str) -> int:
    try:
        res = get_json(hub_url, f"/api/v1/probe/transcript-jobs?machine_id={urllib.parse.quote(machine_id)}", machine_id, token, timeout=6.0)
    except Exception:
        return 0
    return _process_transcript_jobs(hub_url, machine_id, token, res.get("jobs") or [])


def _execute_dispatch_cli(target_tool: str, prompt: str, timeout: int = 150) -> tuple[str, str]:
    """Safely run an allow-listed local AI CLI with UTF-8 stdin (zero shell=True)."""
    tool = (target_tool or "").strip().lower()
    if tool == "codex":
        exe = shutil.which("codex")
        if not exe:
            return "cancelled", "codex CLI not found in PATH on this machine"
        codex_model = os.environ.get("MINDMESH_CODEX_MODEL", "").strip()
        argv = [exe, "exec", *(["-m", codex_model] if codex_model else []), "--skip-git-repo-check", "-"]
    elif tool == "claude":
        exe = shutil.which("claude")
        if not exe:
            return "cancelled", "claude CLI not found in PATH on this machine"
        argv = [exe, "-p"]
    elif tool == "opencode":
        exe = shutil.which("opencode")
        if not exe:
            return "cancelled", "opencode CLI not found in PATH on this machine"
        argv = [exe, "run"]
    else:
        return "running", f"Tool '{tool}' queued in local inbox (manual handoff)"

    proc = subprocess.run(
        argv,
        input=prompt.strip(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    out = scrub_text((proc.stdout or proc.stderr or "").strip()[-1600:])
    if proc.returncode == 0:
        return "done", out or f"{tool} completed with exit code 0"
    return "cancelled", out or f"{tool} exited with code {proc.returncode}"


def _process_commands(
    hub_url: str,
    machine_id: str,
    token: str,
    inbox_path: Path,
    commands: list[dict[str, Any]],
    allow_codex_exec: bool = False,
    seen_cmd_ids: set[str] | None = None,
) -> int:
    handled = 0
    if seen_cmd_ids is None:
        seen_cmd_ids = set()
    for cmd in commands:
        cmd_id = str(cmd.get("id") or "")
        if not cmd_id or cmd_id in seen_cmd_ids:
            continue
        seen_cmd_ids.add(cmd_id)
        inbox_path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[dict[str, Any]] = []
        if inbox_path.exists():
            try:
                existing = json.loads(inbox_path.read_text(encoding="utf-8"))
            except Exception:
                existing = []
        existing.append(cmd)
        tmp = inbox_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(existing[-100:], ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(inbox_path)

        target_tool = str(cmd.get("target_tool") or "").strip().lower()
        reply = f"Received on {machine_id} inbox ({inbox_path})"
        status = "running"
        if allow_codex_exec and token and target_tool in ("codex", "claude", "opencode"):
            # Immediately stream live 'running' receipt so Hub UI updates before CLI finishes
            try:
                post_json(
                    hub_url,
                    f"/api/v1/probe/commands/{urllib.parse.quote(cmd_id)}/ack",
                    {"machine_id": machine_id, "status": "running", "reply": f"正在 {machine_id} 上唤起 {target_tool} 执行接力任务..."},
                    machine_id,
                    token,
                )
            except Exception:
                pass
            prompt = ((cmd.get("baton_md") or "") + "\n\n## 执行指令\n" + (cmd.get("instruction") or "")).strip()
            try:
                status, reply = _execute_dispatch_cli(target_tool, prompt)
            except Exception as exc:
                status = "cancelled"
                reply = f"{target_tool} exec failed: {exc}"
        try:
            post_json(
                hub_url,
                f"/api/v1/probe/commands/{urllib.parse.quote(cmd_id)}/ack",
                {"machine_id": machine_id, "status": status, "reply": reply},
                machine_id,
                token,
            )
            handled += 1
        except Exception as exc:
            sys.stderr.write(f"[probe:ack] failed for {cmd_id}: {exc}\n")
    return handled


def handle_commands(
    hub_url: str,
    machine_id: str,
    token: str,
    inbox_path: Path,
    allow_codex_exec: bool = False,
    seen_cmd_ids: set[str] | None = None,
) -> int:
    try:
        res = get_json(hub_url, f"/api/v1/probe/commands?machine_id={urllib.parse.quote(machine_id)}", machine_id, token)
    except Exception:
        return 0
    return _process_commands(hub_url, machine_id, token, inbox_path, res.get("commands") or [], allow_codex_exec, seen_cmd_ids)


def handle_poll(
    hub_url: str,
    machine_id: str,
    token: str,
    inbox_path: Path,
    allow_codex_exec: bool = False,
    seen_cmd_ids: set[str] | None = None,
) -> tuple[int, int]:
    """Combined single-connection poll for commands + transcript jobs (falls back on legacy Hubs)."""
    try:
        res = get_json(hub_url, f"/api/v1/probe/poll?machine_id={urllib.parse.quote(machine_id)}", machine_id, token, timeout=6.0)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return (
                handle_commands(hub_url, machine_id, token, inbox_path, allow_codex_exec, seen_cmd_ids),
                handle_transcript_jobs(hub_url, machine_id, token),
            )
        return 0, 0
    except Exception:
        return 0, 0
    h_cmd = _process_commands(hub_url, machine_id, token, inbox_path, res.get("commands") or [], allow_codex_exec, seen_cmd_ids)
    h_tr = _process_transcript_jobs(hub_url, machine_id, token, res.get("jobs") or [])
    return h_cmd, h_tr


def run_once(
    hub_url: str,
    machine_id: str,
    token: str,
    limit_per_tool: int,
    dry_run: bool,
    seen_hashes: dict[str, str],
) -> dict[str, Any]:
    sessions, edges, active_tools = scan_all(machine_id, limit_per_tool=limit_per_tool)
    workspaces = sorted({s["cwd"] for s in sessions if s.get("cwd")})[:30]
    delta_sessions = [s for s in sessions if seen_hashes.get(s["uid"]) != s["content_hash"]]
    edge_sig = compute_hash([f"{e.get('edge_id')}:{e.get('src_uid')}:{e.get('dst_uid')}" for e in edges]) if edges else ""
    edges_changed = bool(edges) and seen_hashes.get("__edges_sig__") != edge_sig
    send_edges = edges if edges_changed else []

    hb_payload = {
        "machine_id": machine_id,
        "hostname": socket.gethostname(),
        "os_name": f"{platform.system()} {platform.release()}",
        "status": "online",
        "active_tools": active_tools,
        "session_count": len(sessions),
        "workspaces": workspaces,
        "probe_version": PROBE_VERSION,
        "ts": time.time(),
    }
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "machine_id": machine_id,
            "active_tools": active_tools,
            "sessions_scanned": len(sessions),
            "edges_scanned": len(edges),
            "sample_titles": [s["title"] for s in sessions[:5]],
        }

    hb_res = post_json(hub_url, "/api/v1/probe/heartbeat", hb_payload, machine_id, token)
    delta_res: dict[str, Any] = {"ok": True, "ingested": 0}
    if delta_sessions or send_edges:
        # Batch sessions in chunks of 200 and only recluster on the final chunk
        ingested = 0
        total_chunks = max(1, (len(delta_sessions) + 199) // 200)
        for chunk_i, idx in enumerate(range(0, max(1, len(delta_sessions)), 200)):
            chunk_s = delta_sessions[idx : idx + 200]
            chunk_e = send_edges if idx == 0 else []
            delta_res = post_json(
                hub_url,
                "/api/v1/probe/delta",
                {
                    "machine_id": machine_id,
                    "sessions": chunk_s,
                    "edges": chunk_e,
                    "recluster": (chunk_i == total_chunks - 1),
                },
                machine_id,
                token,
            )
            ingested += int(delta_res.get("ingested", len(chunk_s)))
            for s in chunk_s:
                seen_hashes[s["uid"]] = s["content_hash"]
        if edges_changed:
            seen_hashes["__edges_sig__"] = edge_sig
        delta_res["ingested"] = ingested
    return {
        "ok": bool(hb_res.get("ok")) and bool(delta_res.get("ok")),
        "machine_id": machine_id,
        "active_tools": active_tools,
        "sessions_scanned": len(sessions),
        "delta_pushed": len(delta_sessions),
        "edges_pushed": len(send_edges),
    }


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="MindMesh standalone zero-dependency read-only probe")
    parser.add_argument("--hub", default=os.environ.get("MINDMESH_HUB_URL") or os.environ.get("RELAYATLAS_HUB_URL", "http://127.0.0.1:18790"), help="Hub base URL")
    parser.add_argument("--name", "--node-id", dest="node_id", default=os.environ.get("MINDMESH_NODE_ID") or os.environ.get("RELAYATLAS_NODE_ID", socket.gethostname()), help="Machine node ID")
    parser.add_argument("--token", default=os.environ.get("MINDMESH_PROBE_TOKEN") or os.environ.get("RELAYATLAS_PROBE_TOKEN", ""), help="Shared HMAC token")
    parser.add_argument("--once", action="store_true", help="Scan & push once then exit")
    parser.add_argument("--dry-run", action="store_true", help="Scan locally and print summary without sending")
    parser.add_argument("--interval", type=int, default=20, help="Polling interval seconds in daemon mode")
    parser.add_argument("--limit-per-tool", type=int, default=300, help="Max sessions scanned per tool")
    parser.add_argument("--inbox", default=str(Path.home() / ".relayatlas" / "probe-inbox.json"), help="Local inbox path for incoming dispatches")
    parser.add_argument("--allow-codex-exec", "--allow-exec", dest="allow_codex_exec", action="store_true", help="Allow executing allow-listed local AI CLI dispatches (codex/claude/opencode, opt-in)")
    args = parser.parse_args(argv)

    seen_hashes: dict[str, str] = {}
    seen_cmd_ids: set[str] = set()
    inbox_path = Path(args.inbox)
    if args.once or args.dry_run:
        result = run_once(args.hub, args.node_id, args.token, args.limit_per_tool, args.dry_run, seen_hashes)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        return 0 if result.get("ok") else 1

    print(f"RelayAtlas Probe [{args.node_id}] -> {args.hub} (interval={args.interval}s)", flush=True)
    interval = max(5, args.interval)
    next_scan = 0.0
    while True:
        try:
            now = time.monotonic()
            res: dict[str, Any] = {}
            if now >= next_scan:
                res = run_once(args.hub, args.node_id, args.token, args.limit_per_tool, False, seen_hashes)
                next_scan = time.monotonic() + interval
            handled_cmd, handled_tr = handle_poll(
                args.hub,
                args.node_id,
                args.token,
                inbox_path,
                allow_codex_exec=args.allow_codex_exec,
                seen_cmd_ids=seen_cmd_ids,
            )
            if res.get("delta_pushed") or handled_cmd or handled_tr:
                print(json.dumps({**res, "commands_handled": handled_cmd, "transcripts_served": handled_tr}, ensure_ascii=False), flush=True)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            sys.stderr.write(f"[probe] hub unreachable: {exc}\n")
            next_scan = time.monotonic() + min(10, interval)
        except KeyboardInterrupt:
            return 0
        # Fast 3.0s single-connection wake loop (commands + on-demand transcript pulls)
        time.sleep(3.0)


if __name__ == "__main__":
    raise SystemExit(main())
