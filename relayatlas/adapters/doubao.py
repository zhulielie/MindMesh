"""Strictly read-only adapter for Doubao desktop (unencrypted History + local chat workspaces).

Note: Doubao's sdk_storage/*.db files are SQLCipher-encrypted and are intentionally NEVER
touched or bypassed. This adapter reads only standard unencrypted Chromium History rows
(`doubao://.../chat/<id>` and `https://www.doubao.com/chat/<id>`) plus non-empty local
Doubao chat artifact directories (`~/Doubao/chats` and `~/.doubao/chats`).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..models import SessionRecord
from .base import ScanResult, logger, open_sqlite_readonly, recent_status

_WEBKIT_EPOCH_OFFSET = 11644473600.0
_CHAT_ID_RE = re.compile(r"/chat/([A-Za-z0-9_-]{4,64})")
_TITLE_SUFFIX_RE = re.compile(r"\s*[-–—]\s*豆包$")


def _webkit_us_to_epoch(val: object) -> float:
    try:
        num = float(val or 0)
    except (TypeError, ValueError):
        return 0.0
    if num <= 0:
        return 0.0
    ts = (num / 1_000_000.0) - _WEBKIT_EPOCH_OFFSET
    return ts if ts > 0 else 0.0


class DoubaoAdapter:
    tool = "doubao"

    def __init__(self, local_appdata: Path | None = None, home: Path | None = None) -> None:
        self.home = home or Path.home()
        default_local = Path(os.environ.get("LOCALAPPDATA", "")) if os.environ.get("LOCALAPPDATA") else (self.home / "AppData/Local")
        self.local_appdata = local_appdata or default_local

    def scan(self, machine_id: str) -> ScanResult:
        sessions: dict[str, SessionRecord] = {}
        self._scan_history(machine_id, sessions)
        self._scan_chat_workspaces(machine_id, sessions)
        return list(sessions.values()), []

    def _scan_history(self, machine_id: str, out: dict[str, SessionRecord]) -> None:
        hist = self.local_appdata / "Doubao" / "User Data" / "Default" / "History"
        if not hist.is_file():
            return
        try:
            with open_sqlite_readonly(hist) as db:
                rows = db.execute(
                    """SELECT url, title, visit_count, last_visit_time
                       FROM urls
                       WHERE url LIKE 'doubao://%/chat/%' OR url LIKE 'https://www.doubao.com/chat/%'
                       ORDER BY last_visit_time DESC LIMIT 300"""
                ).fetchall()
        except Exception as exc:
            logger.warning("Doubao History skipped (%s)", type(exc).__name__)
            return

        for row in rows:
            url = str(row["url"] or "")
            raw_title = str(row["title"] or "").strip()
            title = _TITLE_SUFFIX_RE.sub("", raw_title).strip()
            if not title or title == "豆包":
                continue
            m = _CHAT_ID_RE.search(url)
            if not m:
                continue
            cid = m.group(1)
            if cid.startswith("local_"):
                continue
            updated = _webkit_us_to_epoch(row["last_visit_time"])
            rec = SessionRecord(
                machine_id=machine_id,
                tool="doubao",
                source_id=cid,
                title=title,
                raw_title=raw_title,
                summary=f"豆包桌面端对话 · {title}",
                status=recent_status(updated),
                step_count=max(1, int(row["visit_count"] or 1)),
                created_at=updated,
                updated_at=updated,
                tags=["doubao", "desktop"],
                raw_meta={"url": url},
            )
            prev = out.get(rec.uid)
            if prev is None or rec.updated_at >= prev.updated_at:
                out[rec.uid] = rec

    def _scan_chat_workspaces(self, machine_id: str, out: dict[str, SessionRecord]) -> None:
        for root in (self.home / "Doubao" / "chats", self.home / ".doubao" / "chats"):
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
                    label = f"豆包产出 · {', '.join(fnames[:2])}"
                    sid = f"ws-{date_dir.name}-{chat_dir.name}"
                    rec = SessionRecord(
                        machine_id=machine_id,
                        tool="doubao",
                        source_id=sid,
                        title=label,
                        raw_title=label,
                        summary=f"本地工作区文件（{len(files)} 个）：{', '.join(fnames)}",
                        status=recent_status(newest),
                        cwd=str(chat_dir),
                        step_count=len(files),
                        created_at=newest,
                        updated_at=newest,
                        tags=["doubao", "workspace"],
                        artifacts=[str(p) for p in files[:6]],
                    )
                    out.setdefault(rec.uid, rec)
