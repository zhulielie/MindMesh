import json
import logging
import math
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..models import EdgeKind, GraphEdge, SessionRecord, Status
from ..text import clean_display_title, normalize_path

__all__ = ["clean_display_title", "normalize_path", "parse_timestamp", "open_sqlite_readonly"]
ScanResult = tuple[list[SessionRecord], list[GraphEdge]]
SOURCE_ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError)
logger = logging.getLogger(__name__)


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error:
        db.close()
        raise
    return db


def _snapshot(path: Path, folder: str) -> Path:
    copy = Path(folder) / path.name
    shutil.copyfile(path, copy)
    for suffix in ("-wal", "-shm"):
        source = Path(str(path) + suffix)
        if source.is_file():
            shutil.copyfile(source, str(copy) + suffix)
    return copy


@contextmanager
def open_sqlite_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Acquire the read transaction before yielding so caller errors are never retried."""
    path = Path(db_path).resolve(strict=True)
    with ExitStack() as stack:
        with path.open("rb") as stream:
            wal_mode = stream.read(20)[18:20] == b"\x02\x02"
        missing_sidecar = wal_mode and not all(
            Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm")
        )
        db = None
        if not missing_sidecar:
            try:
                db = _connect(path)
            except sqlite3.OperationalError:
                logger.debug("Opening a temporary read-only snapshot")
        if db is None:
            folder = stack.enter_context(tempfile.TemporaryDirectory())
            db = _connect(_snapshot(path, folder))
        stack.callback(db.close)
        yield db


def parse_timestamp(val: object) -> float:
    try:
        number = float(str(val))
    except ValueError:
        try:
            stamp = datetime.fromisoformat(str(val).strip())
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            return 0.0
    if not math.isfinite(number):
        return 0.0
    return number / 1000 if number > 1e12 else number


def recent_status(updated: float, archived: bool = False) -> Status:
    if archived:
        return "paused"
    return "doing" if updated > time.time() - 48 * 3600 else "done"


def edge_for(session: SessionRecord, parent: str, kind: EdgeKind = "parent") -> GraphEdge:
    return GraphEdge(f"{session.machine_id}:{session.tool}:{parent}", session.uid, kind)


def columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def message_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(filter(None, map(message_text, value)))
    if isinstance(value, dict):
        for key in ("text", "content", "parts", "message", "prompt", "value", "body"):
            if value.get(key):
                return message_text(value[key])
    return ""


def json_lines(path: Path, tail: int = 0) -> Iterator[dict]:
    with path.open("rb") as stream:
        if tail:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - tail))
        remaining = tail or None
        while remaining is None or remaining > 0:
            line = stream.readline(min(remaining or 1048576, 1048576))
            if not line:
                break
            if remaining is not None:
                remaining -= len(line)
            if len(line) == 1048576 and not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):
                    line = stream.readline(1048576)
                continue
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(event, dict):
                yield event
