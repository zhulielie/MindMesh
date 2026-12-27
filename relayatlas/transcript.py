"""On-demand strictly read-only full conversation transcript reader.

Reads full multi-turn conversations ONLY when explicitly requested by the user
for a single session (keeping graph sync ultra-fast). Enforces strict source_id
validation, bounded memory reads, secret scrubbing, and system-tag stripping.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .adapters.base import open_sqlite_readonly, parse_timestamp
from .scrubber import SecretScrubber
from .text import strip_system_tags

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_MAX_FILE_TAIL_BYTES = 4 * 1024 * 1024
_MAX_TURN_CHARS = 5000


def _clean_turn_text(raw: str) -> str:
    txt = strip_system_tags(raw)
    txt = SecretScrubber.scrub_text(txt).strip()
    if len(txt) > _MAX_TURN_CHARS:
        txt = txt[: _MAX_TURN_CHARS - 12].rstrip() + "\n…(已截断)"
    return txt


def _extract_content_blocks(content: Any) -> tuple[str, list[str]]:
    """Extract clean human text + concise tool-call names from structured message content."""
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
            btype = str(blk.get("type") or "").lower()
            if btype in ("text", "input_text", "output_text"):
                t = str(blk.get("text") or "").strip()
                if t:
                    texts.append(t)
            elif btype in ("tool_use", "tool_call", "function_call"):
                name = str(blk.get("name") or blk.get("tool") or "").strip()
                if name:
                    tools.append(name)
    return "\n".join(texts), tools


def _read_jsonl_tail_lines(path: Path) -> list[str]:
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > _MAX_FILE_TAIL_BYTES:
            f.seek(size - _MAX_FILE_TAIL_BYTES)
            raw = f.read(_MAX_FILE_TAIL_BYTES).decode("utf-8", errors="replace")
            return raw.splitlines()[1:]
        return f.read().decode("utf-8", errors="replace").splitlines()


def _read_workbuddy_or_claude(base_dir: Path, source_id: str, max_turns: int) -> dict[str, Any]:
    proj_dir = base_dir / "projects"
    target: Path | None = None
    if proj_dir.is_dir():
        proj_root = proj_dir.resolve()
        for cand in proj_dir.glob(f"*/{source_id}.jsonl"):
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            if resolved.is_file() and resolved.is_relative_to(proj_root):
                target = resolved
                break
    if not target:
        return {"ok": False, "error": "本机未找到该会话的完整日志文件（可能已清理或归档）", "turns": []}

    turns: list[dict[str, Any]] = []
    for line in _read_jsonl_tail_lines(target):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        ts = parse_timestamp(ev.get("timestamp"))
        # WorkBuddy format: {"type":"message","role":"user"|"assistant","content":[...]}
        # Claude format: {"message":{"role":"user"|"assistant","content":...}}
        if isinstance(ev.get("message"), dict):
            msg = ev["message"]
            role = str(msg.get("role") or "").lower()
            raw_content = msg.get("content")
        elif ev.get("type") == "message":
            role = str(ev.get("role") or "").lower()
            raw_content = ev.get("content")
        else:
            continue
        if role not in ("user", "assistant"):
            continue
        text, tool_names = _extract_content_blocks(raw_content)
        clean = _clean_turn_text(text)
        if not clean and not tool_names:
            continue
        turns.append({"role": role, "text": clean, "tools": tool_names[:6], "ts": ts})

    truncated = len(turns) > max_turns
    return {
        "ok": True,
        "turns": turns[-max_turns:],
        "totalTurns": len(turns),
        "truncated": truncated,
    }


def _read_codex(home: Path, source_id: str, max_turns: int) -> dict[str, Any]:
    hist_db = home / ".codex" / "thread_history_1.sqlite"
    if not hist_db.is_file():
        return {"ok": False, "error": "本机未找到 Codex 历史数据库", "turns": []}
    turns: list[dict[str, Any]] = []
    with open_sqlite_readonly(hist_db) as conn:
        rows = conn.execute(
            """SELECT item_type, created_at_ms, item_json
               FROM thread_items
               WHERE thread_id = ?
               ORDER BY rollout_ordinal ASC""",
            (source_id,),
        ).fetchall()
    for r in rows:
        itype = str(r["item_type"] or "")
        ts = parse_timestamp(r["created_at_ms"])
        try:
            obj = json.loads(r["item_json"] or "{}")
        except ValueError:
            continue
        if itype == "userMessage":
            text, tools = _extract_content_blocks(obj.get("content") or obj.get("text") or "")
            clean = _clean_turn_text(text)
            if clean:
                turns.append({"role": "user", "text": clean, "tools": tools[:6], "ts": ts})
        elif itype == "agentMessage":
            text = str(obj.get("text") or "")
            if not text:
                text, _ = _extract_content_blocks(obj.get("content") or "")
            clean = _clean_turn_text(text)
            if clean:
                turns.append({"role": "assistant", "text": clean, "tools": [], "ts": ts})
        elif itype in ("commandExecution", "fileChange", "mcpToolCall"):
            cmd = str(obj.get("command") or obj.get("tool") or itype)[:60]
            if turns and turns[-1]["role"] == "assistant" and len(turns[-1]["tools"]) < 6:
                turns[-1]["tools"].append(cmd)
    if not turns:
        return {"ok": False, "error": "该 Codex 会话暂无持久化历史轮次", "turns": []}
    truncated = len(turns) > max_turns
    return {"ok": True, "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": truncated}


def _read_antigravity(home: Path, source_id: str, max_turns: int) -> dict[str, Any]:
    brain_root = (home / ".gemini" / "antigravity" / "brain").resolve()
    log_path = (brain_root / source_id / ".system_generated" / "logs" / "transcript.jsonl").resolve()
    if not log_path.is_relative_to(brain_root) or not log_path.is_file():
        return {"ok": False, "error": "该 Antigravity 会话未生成完整 transcript 日志", "turns": []}
    turns: list[dict[str, Any]] = []
    for line in _read_jsonl_tail_lines(log_path):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        etype = str(ev.get("type") or "")
        ts = parse_timestamp(ev.get("created_at"))
        if etype == "USER_INPUT":
            clean = _clean_turn_text(str(ev.get("content") or ""))
            if clean:
                turns.append({"role": "user", "text": clean, "tools": [], "ts": ts})
        elif etype == "PLANNER_RESPONSE":
            raw_txt = str(ev.get("response") or ev.get("content") or ev.get("text") or "")
            tool_calls = ev.get("tool_calls") or []
            tnames = [str(tc.get("name") or "") for tc in tool_calls if isinstance(tc, dict) and tc.get("name")][:6]
            clean = _clean_turn_text(raw_txt)
            if clean or tnames:
                turns.append({"role": "assistant", "text": clean, "tools": tnames, "ts": ts})
    if not turns:
        return {"ok": False, "error": "该 Antigravity 日志中暂无可读对话轮次", "turns": []}
    truncated = len(turns) > max_turns
    return {"ok": True, "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": truncated}


def _read_opencode(home: Path, source_id: str, max_turns: int) -> dict[str, Any]:
    db_path = home / ".local" / "share" / "opencode" / "opencode.db"
    if not db_path.is_file():
        return {"ok": False, "error": "本机未找到 OpenCode 数据库", "turns": []}
    turns: list[dict[str, Any]] = []
    with open_sqlite_readonly(db_path) as conn:
        msgs = conn.execute(
            "SELECT id, type, time_created FROM session_message WHERE session_id = ? ORDER BY seq ASC",
            (source_id,),
        ).fetchall()
        parts_by_msg: dict[str, list[sqlite3.Row]] = {}
        for p in conn.execute(
            "SELECT message_id, type, data FROM session_part WHERE session_id = ? ORDER BY ordinal ASC",
            (source_id,),
        ).fetchall():
            parts_by_msg.setdefault(str(p["message_id"]), []).append(p)
    for m in msgs:
        role = str(m["type"] or "").lower()
        if role not in ("user", "assistant"):
            continue
        texts: list[str] = []
        tools: list[str] = []
        for p in parts_by_msg.get(str(m["id"]), []):
            ptype = str(p["type"] or "").lower()
            try:
                pdata = json.loads(p["data"] or "{}")
            except ValueError:
                pdata = {}
            if ptype == "text":
                t = str(pdata.get("text") or "").strip()
                if t:
                    texts.append(t)
            elif ptype == "tool":
                tname = str(pdata.get("name") or "").strip()
                if tname:
                    tools.append(tname)
        clean = _clean_turn_text("\n".join(texts))
        if clean or tools:
            turns.append({"role": role, "text": clean, "tools": tools[:6], "ts": parse_timestamp(m["time_created"])})
    if not turns:
        return {"ok": False, "error": "该 OpenCode 会话暂无消息记录", "turns": []}
    truncated = len(turns) > max_turns
    return {"ok": True, "turns": turns[-max_turns:], "totalTurns": len(turns), "truncated": truncated}


def read_local_transcript(
    tool: str,
    source_id: str,
    *,
    home: Path | None = None,
    max_turns: int = 120,
) -> dict[str, Any]:
    """Read and scrub full multi-turn transcript for a single local session."""
    sid = (source_id or "").strip()
    t = (tool or "").strip().lower()
    if not sid or not _SAFE_ID_RE.fullmatch(sid) or ".." in sid:
        return {"ok": False, "error": "非法会话 ID", "turns": []}

    root = home or Path.home()
    try:
        if t == "workbuddy":
            return _read_workbuddy_or_claude(root / ".workbuddy", sid, max_turns)
        if t == "claude":
            return _read_workbuddy_or_claude(root / ".claude", sid, max_turns)
        if t == "codex":
            return _read_codex(root, sid, max_turns)
        if t == "antigravity":
            return _read_antigravity(root, sid, max_turns)
        if t == "opencode":
            return _read_opencode(root, sid, max_turns)
        if t == "doubao":
            return {"ok": False, "error": "豆包本地正文库为加密存储，遵循安全底线不破解，仅展示未加密标题与目录产物。", "turns": []}
        return {"ok": False, "error": f"{t or '该类型'} 会话暂不支持原文拉取，请查看摘要或导出源。", "turns": []}
    except (OSError, sqlite3.Error, ValueError) as exc:
        return {"ok": False, "error": f"读取本地会话失败：{exc}", "turns": []}
