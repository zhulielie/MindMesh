import hashlib
import json
import re
from dataclasses import replace
from typing import Any

from .models import SessionRecord
from .text import clean_display_title

_CREDENTIALS = re.compile(r"://[^/\s?#]+@")
_HOME = re.compile(r"(?i)(?:[a-z]:[\\/]users|/home|/users)[\\/][^\\/]+")
_ASSIGNMENT = re.compile(
    r'''(?ix)\b(?:[\w-]+[_-])?(password|passwd|pwd|token|secret|api[_-]?key|secret_access_key)'''
    r'''["']?\s*[:=]\s*(?!\[REDACTED:)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;&]+)'''
)
_PATTERNS = [
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)),
    ("BEARER", re.compile(r'''(?i)\bBearer[ \t]+[^\s,;"']+''')),
    ("ANTHROPIC", re.compile(r"\bsk-ant-[\w-]+")),
    ("OPENAI", re.compile(r"\bsk-[\w-]+")),
    ("GITHUB", re.compile(r"\b(?:gh[pousr]_|github_pat_)[\w-]+")),
    ("GOOGLE", re.compile(r"\bAIza[\w-]+")),
    ("SLACK", re.compile(r"\bxox[baprs]-[\w-]+")),
    ("AWS", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
]


class SecretScrubber:
    @staticmethod
    def scrub_text(text: str) -> str:
        text = _CREDENTIALS.sub("://[REDACTED:URL_CREDENTIALS]@", text)
        for kind, pattern in _PATTERNS:
            text = pattern.sub(f"[REDACTED:{kind}]", text)
        return _ASSIGNMENT.sub(lambda match: f"[REDACTED:{match[1].upper()}]", text)

    @staticmethod
    def anonymize_path(path: str) -> str:
        return _HOME.sub("~", path.removeprefix("\\\\?\\"))

    @classmethod
    def scrub_value(cls, value: Any) -> Any:
        if isinstance(value, str):
            return cls.scrub_text(value)
        if isinstance(value, list):
            return [cls.scrub_value(item) for item in value]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if re.search(r"(?i)(password|token|secret|api[_-]?key|secret_access_key)$", str(key)):
                    result[key] = "[REDACTED:SECRET]"
                else:
                    result[key] = cls.scrub_value(item)
            return result
        return value

    @classmethod
    def scrub_session(cls, session: SessionRecord) -> SessionRecord:
        fields = ("title", "raw_title", "summary", "first_prompt", "last_message",
                  "artifacts", "tags", "raw_meta", "git_branch", "model", "cwd")
        changes = {name: cls.scrub_value(getattr(session, name)) for name in fields}
        if changes["raw_title"] != session.raw_title and session.title.endswith("…"):
            if clean_display_title(session.raw_title, len(session.title)) == session.title:
                changes["title"] = clean_display_title(changes["raw_title"], len(session.title))
        changes["git_origin_url"] = cls.scrub_text(_CREDENTIALS.sub("://", session.git_origin_url))
        clean = replace(session, **changes)
        if not clean.content_hash:
            payload = json.dumps(changes, sort_keys=True, ensure_ascii=False)
            clean.content_hash = hashlib.sha256(payload.encode()).hexdigest()
        return clean
