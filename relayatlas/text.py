import posixpath
import re

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_CLIPBOARD_RE = re.compile(r"(?:^|\b)(?:codex-clipboard-[0-9a-f-]+|image)\.(?:png|jpe?g|webp|gif)\b", re.I)
_FILE_CITATION_RE = re.compile(r":codex-file-citation\{[^}]*\}")
_MD_LINK_RE = re.compile(r"\[([^\]]{1,80})\]\([^)]+\)")
_XML_TAG_LINE_RE = re.compile(r"^\s*</?[a-zA-Z][a-zA-Z0-9_-]{1,36}(?:\s[^>]*)?>\s*$")
_XML_BLOCK_RE = re.compile(
    r"<(system-reminder|user_info|identity_context|command-name|command-message|local-command-[a-z-]+|task-notification|environment_details|additional_metadata|context_summary)(?:\s[^>]*)?>[\s\S]*?</\1>",
    re.I,
)
_XML_UNCLOSED_TAIL_RE = re.compile(
    r"<(?:system-reminder|user_info|identity_context|additional_metadata)(?:\s[^>]*)?>[\s\S]*$",
    re.I,
)
_USER_REQ_WRAP_RE = re.compile(r"</?(?:USER_REQUEST|user_query)>", re.I)


def strip_system_tags(text: str) -> str:
    """Strip injected XML system wrappers (e.g. WorkBuddy <system-reminder>) while keeping real user text."""
    if not text:
        return ""
    s = _XML_BLOCK_RE.sub("", text)
    s = _XML_UNCLOSED_TAIL_RE.sub("", s)
    s = _USER_REQ_WRAP_RE.sub("", s)
    return s.strip()

TRIVIAL_EXACT = {
    "", "untitled", "new chat", "new-chat", "chat",
    "在吗", "在么", "在不在", "在嘛", "你好", "您好", "哈喽", "嗨", "喂",
    "hi", "hello", "hey", "yo", "ping", "test", "testing", "测试", "测一下",
    "whoareyou", "who are you", "你是谁", "你是什么模型", "what model are you",
    "继续", "好的", "好", "嗯", "哦", "行", "收到", "谢谢", "感谢", "ok", "okay",
    "yes", "no", "1", "2", "111", "看看", "看下", "帮我看看", "帮我看下",
    "guardian review", "approval review", "written", "/model", "/clear", "/compact",
    "request interrupted by user", "no console logs", "file delivered to user",
}

CHITCHAT_REPLY_PREFIXES = (
    "在的", "我在", "你好", "您好", "approval review",
    "i'm here", "i am here", "hello!", "hi!", "how can i help",
    "请问有什么", "有什么可以帮",
)

BOILERPLATE_LINE_PREFIXES = (
    "context from ",
    "files mentioned by the user",
    "# files mentioned by the user",
    "you are a senior ",
    "you are a disciplined ",
    "you are the same ",
    "you are performing ",
    "you are implementing ",
    "you are an ",
    "you are acting as ",
    "this session is being continued",
    "你是资深",
    "follow strict",
    "work only",
    "strict constraints",
    "<user_request>",
    "<system-reminder>",
    "system:",
    "附件 ",
    "attachment ",
    "[request interrupted",
    "plan shown (",
    "plan updated:",
    "file created successfully at:",
    "file picker edit controls:",
    "file delivered to user",
    "no console logs",
    "switched to branch ",
    "> **这是从 codex 导入",
)


def normalize_path(path: str) -> str:
    path = path.strip().replace("\\", "/").removeprefix("//?/")
    if path.startswith("UNC/"):
        path = "//" + path[4:]
    if not path:
        return ""
    normalized = posixpath.normpath(path)
    if re.fullmatch(r"[A-Za-z]:", normalized) and "/" in path:
        return normalized + "/"
    return normalized


def clean_display_title(raw: str, max_len: int = 72) -> str:
    for line in raw.splitlines():
        line = line.strip().lstrip("# ")
        if not line or line.startswith(("```", "~~~")):
            continue
        title = " ".join(line.strip("`* ").split())
        if title:
            if len(title) <= max_len:
                return title
            return title[:max_len - 1].rstrip() + "…" if max_len > 0 else ""
    return "Untitled"[:max(0, max_len)]


def _strip_punct(text: str) -> str:
    return re.sub(r"^[\s\W_]+|[\s\W_]+$", "", text.strip().lower(), flags=re.UNICODE)


def is_trivial_text(text: str) -> bool:
    """Return True if text is a hollow greeting, ping, UUID, clipboard header, or system stub."""
    s = (text or "").strip()
    if not s:
        return True
    low = s.lower()
    if low in TRIVIAL_EXACT or _strip_punct(low) in TRIVIAL_EXACT:
        return True
    if _UUID_RE.fullmatch(s):
        return True
    if _XML_TAG_LINE_RE.fullmatch(s):
        return True
    if _CLIPBOARD_RE.search(s) and len(re.sub(r"[A-Za-z]:[/\\]\S+", "", _CLIPBOARD_RE.sub("", s)).strip(" #:-@")) < 6:
        return True
    if any(low.startswith(p) for p in BOILERPLATE_LINE_PREFIXES):
        return True
    if re.fullmatch(r"new[-_\s]?chat(?:[-_\s]?\d+)?", low):
        return True
    if re.fullmatch(r"/[a-z][a-z0-9_-]{1,24}", low):
        return True
    if re.fullmatch(r"\d+\s+files?\s+delivered.*", low):
        return True
    return False


def is_chitchat_reply(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return True
    if len(low) < 90 and any(low.startswith(p) for p in CHITCHAT_REPLY_PREFIXES):
        return True
    return low in TRIVIAL_EXACT


def extract_substantive_snippet(blob: str, max_len: int = 56) -> str:
    """Extract the first clean, human-readable substantive sentence from text or JSON rationale."""
    if not blob:
        return ""
    s = blob.strip()
    # Handle structured JSON output (e.g., Guardian rationale or worker batch result)
    if s.startswith("{") and ("\"rationale\"" in s or "\"summary\"" in s or "\"title\"" in s):
        for key in ("rationale", "summary", "title"):
            m = re.search(rf'"{key}"\s*:\s*"([^"{{}}]{{6,200}})"', s)
            if m:
                cand = m.group(1).strip()
                if not is_trivial_text(cand):
                    return clean_display_title(cand, max_len)
        return ""
    if s.startswith(("{", "[")):
        return ""

    s = strip_system_tags(s)
    s = _FILE_CITATION_RE.sub("", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    for raw_line in s.splitlines():
        line = raw_line.strip()
        if _XML_TAG_LINE_RE.fullmatch(line):
            continue
        line = line.lstrip("#*-•>0123456789. ")
        line = line.replace("**", "").replace("__", "").replace("`", "").strip()
        if not line or len(line) < 6:
            continue
        low = line.lower()
        if any(low.startswith(p) for p in BOILERPLATE_LINE_PREFIXES):
            continue
        if _CLIPBOARD_RE.search(line) and "http" not in low:
            # Strip attachment prefix like "@image.png 去把这个导入进来" -> "去把这个导入进来"
            line = re.sub(r"@?(?:codex-clipboard-[0-9a-f-]+|image)\.(?:png|jpe?g|webp|gif)\S*", "", line, flags=re.I).strip(" :：-")
            if len(line) < 6:
                continue
        if re.match(r"^[A-Za-z]:[/\\]", line) or line.startswith(("http://", "https://", "```", "---")):
            continue
        if is_trivial_text(line) or is_chitchat_reply(line):
            continue
        # Remove polite lead-in like "结论先行：" to get straight to the topic
        line = re.sub(r"^(?:结论先行|总结|简报|回答)[:：]\s*", "", line).strip()
        if len(line) >= 6:
            return clean_display_title(line, max_len)
    return ""
