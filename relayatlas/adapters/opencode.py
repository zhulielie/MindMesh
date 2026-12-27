from pathlib import Path

from ..models import SessionRecord
from .base import ScanResult, columns, edge_for, open_sqlite_readonly, parse_timestamp, recent_status


class OpenCodeAdapter:
    tool = "opencode"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path.home() / ".local/share/opencode"

    def scan(self, machine_id: str) -> ScanResult:
        path = self.root / "opencode.db"
        if not path.is_file():
            return [], []
        sessions, edges = [], []
        with open_sqlite_readonly(path) as db:
            project = columns(db, "project")
            worktree = "project.worktree" if "worktree" in project else "''"
            name = "project.name" if "name" in project else "''"
            join = "LEFT JOIN project ON project.id=session_v2.project_id" if project else ""
            rows = db.execute(f"SELECT session_v2.*, {worktree} AS root, {name} AS project_name FROM session_v2 {join}")
            for row in rows:
                updated = parse_timestamp(row["time_updated"])
                archived = bool(row["time_archived"])
                session = SessionRecord(machine_id, "opencode", row["id"], row["title"] or "",
                    cwd=row["directory"] or row["root"] or "", model=row["model"] or "",
                    tokens_used=(row["tokens_input"] or 0) + (row["tokens_output"] or 0),
                    parent_source_id=row["parent_id"] or "", created_at=parse_timestamp(row["time_created"]),
                    updated_at=updated, archived=archived, status=recent_status(updated, archived),
                    raw_meta={"agent": row["agent"], "project_id": row["project_id"], "project": row["project_name"]})
                sessions.append(session)
                if session.parent_source_id:
                    edges.append(edge_for(session, session.parent_source_id))
        return sessions, edges
