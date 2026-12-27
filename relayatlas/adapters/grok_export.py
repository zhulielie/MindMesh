import hashlib
import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ..models import SessionRecord
from .base import ScanResult, logger, message_text, parse_timestamp


def _body(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(filter(None, map(_body, value)))
    if isinstance(value, dict):
        for field in ("instructions", "memory", "fact", "description", "instruction"):
            if value.get(field):
                return _body(value[field])
        return message_text(value) or json.dumps(value, ensure_ascii=False)
    return message_text(value)


def _bot_cards(machine_id: str, bot: dict, stamp: float) -> Iterator[SessionRecord]:
    name = bot.get("title") or bot.get("name")
    if not isinstance(name, str) or not name.strip():
        return
    identity = str(bot.get("id") or bot.get("name") or name)
    prefix = "bot-" + hashlib.sha256(identity.encode()).hexdigest()[:20]
    cards = [("instructions", "Instructions", bot.get("instructions")),
             ("memories", "Memory bank", bot.get("memories")),
             ("user_facts", "User facts", bot.get("user_facts"))]
    routines = bot.get("routines") or []
    if isinstance(routines, list):
        for index, routine in enumerate(routines):
            info = routine if isinstance(routine, dict) else {}
            label = info.get("title") or info.get("name") or f"Routine {index + 1}"
            cards.append((f"routine-{info.get('id') or index}", label, routine))
    for key, label, content in cards:
        body = _body(content)
        if body:
            yield SessionRecord(machine_id, "grok", f"{prefix}:{key}", f"{name} · {label}",
                summary=body, first_prompt=body if key == "instructions" else "",
                created_at=stamp, updated_at=stamp, tags=["bot", key.split("-")[0]],
                raw_meta={"bot": name, "skills": bot.get("skills", []), "apps": bot.get("apps", [])}
                if key == "instructions" else {"bot": name})


def _branch(chat: dict) -> list[dict]:
    mapping = chat["mapping"]
    current = chat.get("current_node")
    nodes, seen = [], set()
    while isinstance(current, str) and current in mapping and current not in seen:
        seen.add(current)
        node = mapping[current]
        if not isinstance(node, dict):
            break
        nodes.append(node)
        current = node.get("parent")
    if nodes:
        return nodes[::-1]
    return [node for node in mapping.values() if isinstance(node, dict)]


def _conversation(machine_id: str, chat: dict) -> SessionRecord | None:
    source = chat.get("id") or chat.get("conversation_id")
    if not isinstance(source, str) or not source or not isinstance(chat.get("mapping"), dict):
        return None
    messages = []
    for node in _branch(chat):
        message = node.get("message")
        if not isinstance(message, dict):
            continue
        author = message.get("author")
        role = author.get("role") if isinstance(author, dict) else message.get("role")
        text = message_text(message.get("content"))
        if role in ("user", "assistant") and text:
            messages.append((parse_timestamp(message.get("create_time")), role, text))
    if not messages:
        return None
    if not chat.get("current_node") and all(message[0] for message in messages):
        messages.sort(key=lambda message: message[0])
    prompt = next((text for _, role, text in messages if role == "user"), "")
    answer = next((text for _, role, text in reversed(messages) if role == "assistant"), "")
    return SessionRecord(machine_id, "grok", source, chat.get("title") or prompt or answer,
        first_prompt=prompt, last_message=answer, step_count=len(messages),
        created_at=parse_timestamp(chat.get("create_time")) or messages[0][0],
        updated_at=parse_timestamp(chat.get("update_time")) or messages[-1][0])


MAX_EXPORT_BYTES = 64 * 1024 * 1024


def _read(machine_id: str, path: Path) -> Iterator[SessionRecord]:
    if path.stat().st_size > MAX_EXPORT_BYTES:
        logger.warning("Export skipped (>64MB): %s", path.name)
        return
    with path.open(encoding="utf-8-sig") as stream:
        data = json.load(stream)
    if isinstance(data, list):
        for chat in data:
            if isinstance(chat, dict) and (record := _conversation(machine_id, chat)):
                yield record
    elif (isinstance(data, dict) and "grok" in str(data.get("format")).lower()
          and "version" in data and isinstance(data.get("bots"), list)):
        stamp = path.stat().st_mtime
        for bot in data["bots"]:
            if isinstance(bot, dict):
                yield from _bot_cards(machine_id, bot, stamp)


class GrokExportAdapter:
    tool = "grok"

    def __init__(self, paths: Iterable[Path | str] | None = None) -> None:
        self.paths = [Path(path).expanduser() for path in paths] if paths is not None else [Path.home() / "Downloads"]

    def scan(self, machine_id: str) -> ScanResult:
        files = set()
        for path in self.paths:
            if path.is_dir():
                files.update(path.glob("grok-bot-export*.json"))
                files.add(path / "conversations.json")
            else:
                files.add(path)
        sessions: dict[str, SessionRecord] = {}
        for path in sorted(files):
            if not path.is_file():
                continue
            try:
                for record in _read(machine_id, path):
                    previous = sessions.get(record.uid)
                    if not previous or record.updated_at >= previous.updated_at:
                        sessions[record.uid] = record
            except (OSError, ValueError, TypeError, RecursionError) as error:
                logger.warning("Export skipped (%s)", type(error).__name__)
        return list(sessions.values()), []
