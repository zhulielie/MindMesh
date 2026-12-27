import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..models import SessionRecord, Status
from .base import (ScanResult, columns, edge_for, json_lines, message_text,
                   normalize_path, open_sqlite_readonly, parse_timestamp, recent_status)


def _workspaces(raw: str) -> list[str]:
    try:
        values = json.loads(raw)
    except ValueError:
        values = raw.split(",")
    if not isinstance(values, list):
        values = [values]
    paths = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        path = value.strip()
        if path.lower().startswith("file:"):
            try:
                uri = urlsplit(path)
            except ValueError:
                continue
            path = unquote(uri.path)
            if uri.netloc and uri.netloc != "localhost":
                path = "//" + uri.netloc + path
            path = re.sub(r"^/([a-zA-Z]:)", r"\1", path)
        paths.append(normalize_path(path))
    return paths


def _tail(root: Path, source: str) -> tuple[str, str]:
    if not re.fullmatch(r"[\w-]+", source):
        return "", ""
    path = root / "brain" / source / ".system_generated/logs/transcript.jsonl"
    user = agent = ""
    try:
        for event in json_lines(path, tail=32768):
            role = str(event.get("role") or event.get("type")).lower()
            text = message_text(event)
            if "user" in role:
                user = text or user
            elif "agent" in role or "assistant" in role or "planner" in role:
                agent = text or agent
    except OSError:
        return "", ""
    return user, agent


def _status(row: dict, updated: float) -> Status:
    if row.get("killed"):
        return "paused"
    if row.get("not_fully_idle") or str(row.get("status")).upper().endswith("RUNNING"):
        return "doing"
    return recent_status(updated)


class AntigravityAdapter:
    tool = "antigravity"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path.home() / ".gemini/antigravity"

    def scan(self, machine_id: str) -> ScanResult:
        path = self.root / "conversation_summaries.db"
        if not path.is_file():
            return [], []
        sessions, edges = [], []
        parents: dict[str, set[str]] = {}
        with open_sqlite_readonly(path) as db:
            if columns(db, "conversation_parents"):
                for link in db.execute("SELECT * FROM conversation_parents"):
                    pair = dict(link)
                    child = pair.get("conversation_id") or pair.get("child_conversation_id")
                    parent = pair.get("parent_id") or pair.get("parent_conversation_id")
                    if child and parent:
                        parents.setdefault(child, set()).add(parent)
            fields = columns(db, "conversation_summaries") & {
                "conversation_id", "title", "preview", "step_count", "workspace_uris", "status",
                "parent_conversation_id", "last_modified_time", "last_user_input_time",
                "created_at", "create_time", "not_fully_idle", "killed", "first_prompt"}
            rows = db.execute(f"SELECT {','.join(sorted(fields))} FROM conversation_summaries").fetchall()
        for item in rows:
            row = dict(item)
            source = row["conversation_id"]
            links = parents.get(source, set())
            parent = row.get("parent_conversation_id") or min(links, default="")
            if parent:
                links.add(parent)
            paths = _workspaces(row.get("workspace_uris") or "")
            updated = parse_timestamp(row.get("last_modified_time") or row.get("last_user_input_time"))
            created = parse_timestamp(row.get("created_at") or row.get("create_time"))
            preview = (row.get("preview") or "").strip()
            user, agent = ("", preview) if preview else _tail(self.root, source)
            session = SessionRecord(machine_id, "antigravity", source, row.get("title") or user or agent,
                summary=preview or agent or user, first_prompt=row.get("first_prompt") or user,
                last_message=agent, status=_status(row, updated), cwd=paths[0] if paths else "",
                step_count=row.get("step_count") or 0, parent_source_id=parent,
                created_at=created or updated, updated_at=updated, raw_meta={"workspaces": paths})
            sessions.append(session)
            edges.extend(edge_for(session, link) for link in sorted(links))
        return sessions, edges
