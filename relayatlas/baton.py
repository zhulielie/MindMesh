"""Context Baton Compiler & Bidirectional Dispatch Formatter.

Compiles 1 or more selected sessions or topic clusters across different machines
and AI tools into a crisp, token-budgeted Handoff Brief (Context Baton) so the
next AI picks up with zero amnesia.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .clustering import smart_display_title
from .models import BatonPacket, DispatchTicket
from .scrubber import SecretScrubber


def _fmt_time(ts: float) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _resolve_sessions(store: Any, node_ids: list[str]) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    all_sessions = store.list_sessions()
    by_uid = {s["uid"]: s for s in all_sessions}
    clusters = {c["cluster_id"]: c for c in store.list_clusters()}
    overrides = store.list_user_overrides()

    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()
    titles: list[str] = []
    ov_notes: list[dict[str, Any]] = []

    for nid in node_ids:
        if nid in by_uid:
            if nid not in seen:
                seen.add(nid)
                chosen.append(by_uid[nid])
                titles.append(overrides.get(nid, {}).get("title") or smart_display_title(by_uid[nid]))
                if nid in overrides:
                    ov_notes.append(overrides[nid])
        elif nid in clusters:
            c = clusters[nid]
            titles.append(overrides.get(nid, {}).get("title") or c.get("title") or nid)
            if nid in overrides:
                ov_notes.append(overrides[nid])
            members = [s for s in all_sessions if s.get("cluster_id") == nid]
            members.sort(key=lambda x: x.get("updated_at") or 0.0, reverse=True)
            for m in members[:5]:
                if m["uid"] not in seen:
                    seen.add(m["uid"])
                    chosen.append(m)

    chosen.sort(key=lambda x: x.get("updated_at") or 0.0)
    combined_title = " + ".join(titles[:3]) if titles else "Context Baton"
    return combined_title, chosen, ov_notes


def _cli_snippet(target_tool: str, cwd: str, baton_summary: str) -> str:
    safe_prompt = baton_summary.replace('"', "'").replace("\n", " ")[:240]
    cd_part = f' -C "{cwd}"' if cwd else ""
    if target_tool == "codex":
        model = os.environ.get("MINDMESH_CODEX_MODEL", "").strip()
        m_part = f" -m {model}" if model else ""
        return f'codex exec{m_part}{cd_part} "{safe_prompt}"'
    if target_tool == "claude":
        return f'claude -p "{safe_prompt}"'
    if target_tool == "opencode":
        return f'opencode run "{safe_prompt}"'
    return "# Paste the Context Baton Markdown below directly into Antigravity / Cursor / Grok"


def compile_baton(
    store: Any,
    node_ids: list[str],
    *,
    target_tool: str = "codex",
    target_machine: str = "",
    instruction: str = "",
    privacy: bool = False,
) -> dict[str, Any]:
    """Compile a token-budgeted Context Baton across selected sessions/clusters."""
    title, sessions, ov_notes = _resolve_sessions(store, node_ids)
    if not sessions:
        md = f"# Context Baton · {title}\n\n- Target: `{target_machine or 'local'}` / `{target_tool}`\n- Instruction: {instruction or '(continue current task)'}\n"
        return {
            "node_id": node_ids[0] if node_ids else "",
            "title": title,
            "goal": instruction or title,
            "summary": "No source sessions matched; carrying instruction only.",
            "next_step": instruction,
            "artifacts": [],
            "session_uids": [],
            "target_tool": target_tool,
            "target_machine": target_machine,
            "cli_command": _cli_snippet(target_tool, "", instruction or title),
            "baton_md": SecretScrubber.scrub_text(md),
        }

    latest = sessions[-1]
    goal = smart_display_title(latest)
    workspaces = sorted({
        SecretScrubber.anonymize_path(s["cwd"]) if privacy else s["cwd"]
        for s in sessions
        if s.get("cwd")
    })
    branches = sorted({s["git_branch"] for s in sessions if s.get("git_branch")})
    artifacts: list[str] = []
    for s in sessions:
        for a in s.get("artifacts") or []:
            val = SecretScrubber.anonymize_path(a) if privacy else a
            if val not in artifacts:
                artifacts.append(val)

    memo_lines = [ov.get("memo") for ov in ov_notes if ov.get("memo")]
    next_steps = [ov.get("next_step") for ov in ov_notes if ov.get("next_step")]
    next_step = instruction.strip() or (next_steps[-1] if next_steps else f"继续推进「{goal}」并验证交付")

    lines = [
        f"# 🪄 Context Baton · {title}",
        "",
        f"> **接力目标**：`{target_machine or latest['machine_id']}` · `{target_tool}` | **编译时间**：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "## 1. 源会话溯源（防失忆上下文链）",
    ]
    for s in sessions[-6:]:
        cwd_disp = SecretScrubber.anonymize_path(s["cwd"]) if privacy else (s.get("cwd") or "-")
        lines.append(
            f"- **[{s['machine_id']} · {s['tool']}]** `{_fmt_time(s.get('updated_at') or 0)}` — {smart_display_title(s)} (`{cwd_disp}`)"
        )

    lines.extend(["", "## 2. 关键进展与已达成结论"])
    for s in sessions[-4:]:
        snippet = (s.get("last_message") or s.get("summary") or s.get("first_prompt") or "").strip()
        if snippet:
            snippet = " ".join(snippet.split())[:280]
            if privacy:
                snippet = SecretScrubber.anonymize_path(snippet)
            lines.append(f"- ({s['tool']} @ {s['machine_id']}) {snippet}")

    if workspaces or branches or artifacts:
        lines.extend(["", "## 3. 工作区与产物锚点"])
        if workspaces:
            lines.append(f"- **工作目录**：{', '.join(f'`{w}`' for w in workspaces[:4])}")
        if branches:
            lines.append(f"- **Git 分支**：{', '.join(f'`{b}`' for b in branches[:4])}")
        if artifacts:
            lines.append(f"- **关联产物**：{', '.join(f'`{a}`' for a in artifacts[:6])}")

    if memo_lines:
        lines.extend(["", "## 4. 人工批注"])
        for m in memo_lines[:3]:
            lines.append(f"- {m}")

    lines.extend([
        "",
        "## 5. 本次接力指令（Next Action）",
        next_step,
        "",
        "*(请直接基于以上结论继续推进，无需重复确认已拍板背景。)*",
    ])

    baton_md = SecretScrubber.scrub_text("\n".join(lines))
    primary_cwd = workspaces[0] if workspaces and not privacy else ""
    cli_cmd = _cli_snippet(target_tool, primary_cwd, f"Read baton context for {title}. Next: {next_step}")

    pkt = BatonPacket(
        node_id=node_ids[0] if node_ids else latest["uid"],
        title=title,
        goal=goal,
        summary=(latest.get("summary") or latest.get("last_message") or "")[:300],
        next_step=next_step,
        artifacts=artifacts[:10],
        session_uids=[s["uid"] for s in sessions],
        baton_md=baton_md,
    )
    out = pkt.to_dict()
    out["target_tool"] = target_tool
    out["target_machine"] = target_machine or latest["machine_id"]
    out["cli_command"] = cli_cmd
    return out


def maybe_bridge_dispatch_inbox(ticket: DispatchTicket) -> bool:
    """Optionally mirror local Antigravity dispatches into a JSON inbox file if configured."""
    inbox_env = (
        os.environ.get("MINDMESH_DISPATCH_INBOX", "").strip()
        or os.environ.get("RELAYATLAS_DISPATCH_INBOX", "").strip()
    )
    if not inbox_env:
        return False
    inbox_path = Path(inbox_env).expanduser()
    try:
        items: list[dict[str, Any]] = []
        if inbox_path.exists():
            parsed = json.loads(inbox_path.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                items = parsed
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        items.append({
            "id": ticket.id,
            "ts": now_str,
            "nodeId": ticket.node_id,
            "nodeTitle": f"[MindMesh] {ticket.node_title}"[:120],
            "instruction": (ticket.instruction + ("\n\n" + ticket.baton_md[:1000] if ticket.baton_md else ""))[:2000],
            "status": "pending",
            "reply": "",
            "updatedAt": now_str,
        })
        inbox_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = inbox_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items[-100:], ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(inbox_path)
        return True
    except (OSError, ValueError):
        return False


def create_dispatch_ticket(
    store: Any,
    *,
    node_id: str,
    node_title: str,
    target_machine: str,
    target_tool: str,
    instruction: str,
    baton_md: str = "",
) -> DispatchTicket:
    ticket = DispatchTicket(
        id="cmd-" + uuid.uuid4().hex[:8],
        created_at=time.time(),
        updated_at=time.time(),
        node_id=node_id,
        node_title=SecretScrubber.scrub_text(node_title)[:120],
        target_machine=target_machine,
        target_tool=target_tool,
        instruction=SecretScrubber.scrub_text(instruction)[:2000],
        baton_md=SecretScrubber.scrub_text(baton_md)[:6000],
        status="pending",
        reply="",
        meta={},
    )
    store.create_dispatch(ticket)
    if target_tool == "antigravity":
        maybe_bridge_dispatch_inbox(ticket)
    return ticket
