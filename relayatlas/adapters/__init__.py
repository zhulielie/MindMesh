from collections.abc import Iterable
from pathlib import Path

from ..models import GraphEdge, SessionRecord
from ..scrubber import SecretScrubber
from .antigravity import AntigravityAdapter
from .base import SOURCE_ERRORS, logger
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .doubao import DoubaoAdapter
from .grok_export import GrokExportAdapter
from .opencode import OpenCodeAdapter
from .workbuddy import WorkBuddyAdapter


def scan_all_local(
    machine_id: str, extra_grok_paths: Iterable[Path | str] | None = None,
) -> tuple[list[SessionRecord], list[GraphEdge], list[str]]:
    paths = [Path.home() / "Downloads", *(extra_grok_paths or [])]
    adapters = (
        AntigravityAdapter(),
        CodexAdapter(),
        ClaudeAdapter(),
        OpenCodeAdapter(),
        WorkBuddyAdapter(),
        DoubaoAdapter(),
        GrokExportAdapter(paths),
    )
    sessions, edges, active_tools = [], [], []
    for adapter in adapters:
        try:
            records, links = adapter.scan(machine_id)
            clean = [SecretScrubber.scrub_session(record) for record in records]
        except (*SOURCE_ERRORS, AttributeError, RecursionError) as error:
            logger.warning("%s scan skipped (%s)", adapter.tool, type(error).__name__)
            continue
        if clean:
            sessions.extend(clean)
            edges.extend(links)
            active_tools.append(adapter.tool)
    return sessions, edges, active_tools
