import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from uuid import uuid4

from .text import clean_display_title, normalize_path

Tool = Literal["antigravity", "codex", "claude", "opencode", "grok", "cursor", "workbuddy", "doubao", "manual"]
Status = Literal["action", "doing", "ready", "done", "paused"]
EdgeKind = Literal["spawn", "parent", "relay"]


@dataclass
class Record:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MachineNode(Record):
    machine_id: str
    hostname: str = ""
    os_name: str = ""
    status: str = "online"
    active_tools: list[str] = field(default_factory=list)
    session_count: int = 0
    workspaces: list[str] = field(default_factory=list)
    last_seen: float = field(default_factory=time.time)
    meta: dict = field(default_factory=dict)


@dataclass
class SessionRecord(Record):
    machine_id: str
    tool: Tool
    source_id: str
    title: str = ""
    uid: str = ""
    raw_title: str = ""
    summary: str = ""
    first_prompt: str = ""
    last_message: str = ""
    status: Status = "done"
    cwd: str = ""
    git_origin_url: str = ""
    git_branch: str = ""
    model: str = ""
    tokens_used: int = 0
    step_count: int = 0
    parent_source_id: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    tags: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    content_hash: str = ""
    archived: bool = False
    raw_meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        expected = f"{self.machine_id}:{self.tool}:{self.source_id}"
        if self.uid and self.uid != expected:
            raise ValueError("Session UID does not match its source")
        self.uid = expected
        self.cwd = normalize_path(self.cwd)
        self.raw_title = self.raw_title or self.title
        self.title = clean_display_title(self.title or self.raw_title or self.first_prompt, 80)


@dataclass
class GraphEdge(Record):
    src_uid: str
    dst_uid: str
    kind: EdgeKind
    edge_id: str = ""
    weight: float = 1.0
    label: str = ""
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.edge_id = self.edge_id or f"{self.kind}:{self.src_uid}->{self.dst_uid}"


@dataclass
class TopicCluster(Record):
    cluster_id: str
    domain_id: str = ""
    domain_title: str = ""
    domain_color: str = ""
    domain_side: str = ""
    title: str = ""
    summary: str = ""
    status: Status = "doing"
    updated_at: float = field(default_factory=time.time)
    session_count: int = 0
    meta: dict = field(default_factory=dict)


@dataclass
class DispatchTicket(Record):
    id: str = field(default_factory=lambda: uuid4().hex)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    node_id: str = ""
    node_title: str = ""
    target_machine: str = ""
    target_tool: str = ""
    instruction: str = ""
    baton_md: str = ""
    status: str = "pending"
    reply: str = ""
    meta: dict = field(default_factory=dict)


@dataclass
class BatonPacket(Record):
    node_id: str
    title: str = ""
    goal: str = ""
    summary: str = ""
    next_step: str = ""
    artifacts: list[str] = field(default_factory=list)
    session_uids: list[str] = field(default_factory=list)
    baton_md: str = ""
