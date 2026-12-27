from dataclasses import dataclass
from pathlib import Path

from ..models import SessionRecord
from ..text import is_trivial_text
from .base import ScanResult, json_lines, logger, message_text, parse_timestamp, recent_status


@dataclass
class _Conversation:
    cwd: str = ""
    branch: str = ""
    prompt: str = ""
    answer: str = ""
    created: float = 0.0
    updated: float = 0.0
    prompt_at: float = float("inf")
    answer_at: float = 0.0
    steps: int = 0

    def add(self, event: dict) -> None:
        stamp = parse_timestamp(event.get("timestamp"))
        self.cwd = event.get("cwd") or self.cwd or event.get("project") or ""
        self.branch = event.get("gitBranch") or self.branch
        if stamp and (not self.created or stamp < self.created):
            self.created = stamp
        self.updated = max(self.updated, stamp)
        message = event.get("message") or {}
        role = message.get("role") if isinstance(message, dict) else None
        role = role or event.get("type") or ("user" if "display" in event else "")
        text = message_text(message or event.get("display"))
        if not text:
            return
        if role == "user":
            if not self.prompt:
                self.prompt, self.prompt_at = text, stamp or float("inf")
            elif is_trivial_text(self.prompt) and not is_trivial_text(text):
                # Upgrade trivial turn-1 greeting (e.g., "在吗") with first substantive user prompt
                self.prompt, self.prompt_at = text, stamp or self.prompt_at
            elif not is_trivial_text(text) and 0 < stamp < self.prompt_at:
                self.prompt, self.prompt_at = text, stamp
        if role == "assistant" and stamp >= self.answer_at:
            self.answer, self.answer_at = text, stamp
        self.steps += 1


class ClaudeAdapter:
    tool = "claude"

    def __init__(self, root: Path | None = None, max_project_files: int = 150) -> None:
        self.root = root or Path.home() / ".claude"
        self.max_project_files = max_project_files

    @staticmethod
    def _bounded_events(path: Path, head_bytes: int = 32768, tail_bytes: int = 65536):
        """Read head + tail chunks for large JSONL transcripts to stay O(1) on multi-GB logs."""
        try:
            size = path.stat().st_size
        except OSError:
            return
        if size <= head_bytes + tail_bytes:
            yield from json_lines(path)
            return
        import json as _json

        with path.open("rb") as stream:
            head_raw = stream.read(head_bytes)
            for line in head_raw.splitlines()[:-1]:
                try:
                    ev = _json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(ev, dict):
                    yield ev
            stream.seek(max(0, size - tail_bytes))
            tail_raw = stream.read(tail_bytes)
            for line in tail_raw.splitlines()[1:]:
                try:
                    ev = _json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(ev, dict):
                    yield ev

    def scan(self, machine_id: str) -> ScanResult:
        conversations: dict[str, _Conversation] = {}
        history = self.root / "history.jsonl"
        files: list[Path] = [history] if history.is_file() else []
        projects_dir = self.root / "projects"
        if projects_dir.is_dir():
            project_files = sorted(
                projects_dir.glob("*/*.jsonl"),
                key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
                reverse=True,
            )[: self.max_project_files]
            files.extend(project_files)
        for path in files:
            try:
                for event in self._bounded_events(path):
                    source = event.get("sessionId") or (path.stem if path != history else None)
                    if isinstance(source, str) and source:
                        conversations.setdefault(source, _Conversation()).add(event)
            except OSError as error:
                logger.warning("Claude transcript skipped (%s)", type(error).__name__)
        sessions = [SessionRecord(machine_id, "claude", source, chat.prompt or chat.answer,
                    first_prompt=chat.prompt, last_message=chat.answer, cwd=chat.cwd, git_branch=chat.branch,
                    created_at=chat.created, updated_at=chat.updated, step_count=chat.steps,
                    status=recent_status(chat.updated)) for source, chat in conversations.items()
                    if chat.prompt or chat.answer]
        return sessions, []
