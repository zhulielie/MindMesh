"""Strictly read-only adapter for WorkBuddy (~/.workbuddy/workbuddy.db + projects/*.jsonl)."""

from __future__ import annotations

import json
from pathlib import Path

from ..models import SessionRecord, Status
from ..text import is_trivial_text
from .base import (
    ScanResult,
    columns,
    logger,
    message_text,
    open_sqlite_readonly,
    parse_timestamp,
    recent_status,
)


def _extract_jsonl_snippets(root: Path, session_ids: set[str], max_files: int = 120) -> dict[str, tuple[str, str]]:
    """Bounded head+tail scan of ~/.workbuddy/projects/*/<session_id>.jsonl."""
    proj = root / "projects"
    if not proj.is_dir() or not session_ids:
        return {}
    out: dict[str, tuple[str, str]] = {}
    files = sorted(
        (p for p in proj.glob("*/*.jsonl") if p.stem in session_ids),
        key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
        reverse=True,
    )[:max_files]
    for fp in files:
        sid = fp.stem
        prompt = ""
        answer = ""
        try:
            size = fp.stat().st_size
            with fp.open("rb") as f:
                chunks: list[bytes] = []
                if size <= 96 * 1024:
                    chunks.append(f.read())
                else:
                    chunks.append(f.read(32 * 1024))
                    f.seek(max(0, size - 64 * 1024))
                    chunks.append(f.read(64 * 1024))
            for idx, chunk in enumerate(chunks):
                lines = chunk.splitlines()
                if size > 96 * 1024:
                    lines = lines[:-1] if idx == 0 else lines[1:]
                for raw in lines:
                    try:
                        ev = json.loads(raw)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(ev, dict):
                        continue
                    role = str(ev.get("role") or (ev.get("message") or {}).get("role") or "").lower()
                    text = message_text(ev.get("content") or ev.get("message") or "")
                    if not text:
                        continue
                    if role == "user":
                        if not prompt or (is_trivial_text(prompt) and not is_trivial_text(text)):
                            prompt = text[:800]
                    elif role == "assistant":
                        answer = text[:800]
        except OSError as exc:
            logger.warning("WorkBuddy jsonl skipped (%s)", type(exc).__name__)
            continue
        if prompt or answer:
            out[sid] = (prompt, answer)
    return out


class WorkBuddyAdapter:
    tool = "workbuddy"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path.home() / ".workbuddy"

    def scan(self, machine_id: str) -> ScanResult:
        db_path = self.root / "workbuddy.db"
        if not db_path.is_file():
            return [], []
        sessions: list[SessionRecord] = []
        rows_data: list[dict] = []
        usage_map: dict[str, int] = {}
        spaces_map: dict[str, str] = {}
        with open_sqlite_readonly(db_path) as db:
            if not columns(db, "sessions"):
                return [], []
            if {"session_id", "used"} <= columns(db, "session_usage"):
                for sid, used in db.execute("SELECT session_id, used FROM session_usage"):
                    if sid and used:
                        usage_map[str(sid)] = int(used)
            if {"id", "name"} <= columns(db, "spaces"):
                for sp_id, sp_name in db.execute("SELECT id, name FROM spaces"):
                    if sp_id and sp_name:
                        spaces_map[str(sp_id)] = str(sp_name)
            fields = columns(db, "sessions") & {
                "id", "cwd", "title", "custom_title", "status", "created_at", "updated_at",
                "deleted_at", "model", "mode", "source_mode", "last_activity_at",
                "session_settings", "group_title", "space_id",
            }
            rows_data = [dict(r) for r in db.execute(f"SELECT {','.join(sorted(fields))} FROM sessions")]

        active_rows = []
        for row in rows_data:
            if row.get("deleted_at"):
                continue
            settings_raw = str(row.get("session_settings") or "")
            title = str(row.get("custom_title") or row.get("title") or "").strip()
            # Skip blank prewarm placeholder sessions
            if not title and "wbHomeTaskPrewarm" in settings_raw:
                continue
            active_rows.append(row)

        snippets = _extract_jsonl_snippets(self.root, {str(r["id"]) for r in active_rows if r.get("id")})
        for row in active_rows:
            sid = str(row.get("id") or "").strip()
            if not sid:
                continue
            prompt, answer = snippets.get(sid, ("", ""))
            title = str(row.get("custom_title") or row.get("title") or "").strip()
            if not title and not prompt and not answer:
                continue
            updated = parse_timestamp(row.get("last_activity_at") or row.get("updated_at") or row.get("created_at"))
            created = parse_timestamp(row.get("created_at")) or updated
            raw_st = str(row.get("status") or "").lower()
            st: Status = "doing" if raw_st in ("working", "running") else recent_status(updated)
            space_name = spaces_map.get(str(row.get("space_id") or ""), "")
            tags = [t for t in ("workbuddy", str(row.get("mode") or ""), space_name, str(row.get("group_title") or "")) if t]
            sessions.append(
                SessionRecord(
                    machine_id=machine_id,
                    tool="workbuddy",
                    source_id=sid,
                    title=title or prompt or answer,
                    raw_title=title or prompt,
                    summary=answer or prompt or title,
                    first_prompt=prompt,
                    last_message=answer,
                    status=st,
                    cwd=str(row.get("cwd") or ""),
                    model=str(row.get("model") or ""),
                    tokens_used=usage_map.get(sid, 0),
                    created_at=created,
                    updated_at=updated,
                    tags=tags,
                    raw_meta={"space": space_name, "source_mode": row.get("source_mode")},
                )
            )
        return sessions, []
