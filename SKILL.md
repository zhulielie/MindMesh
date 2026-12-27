---
name: mindmesh
description: >-
  MindMesh: local-first, zero-dependency (Python 3.11+ stdlib) multi-machine AI
  conversation mindmap, Obsidian-style force-directed star graph, cross-machine
  Markdown transcript viewer, and Context Baton handoff hub across Antigravity,
  Codex CLI, Claude Code, OpenCode, WorkBuddy, Doubao, and Grok/ChatGPT exports.
  Use when asked to install MindMesh, map or search AI coding sessions across
  tools or machines, launch the MindMesh demo or local Hub, export an offline
  mindmap snapshot, or compile a Context Baton handoff brief.
---

# MindMesh

Map scattered AI coding sessions across tools and machines into one local, zero-dependency interactive Star Graph & XMind mindmap — and compile a compact **Context Baton** handoff packet in one click.

> **Prerequisites**: Requires a desktop/local coding or AI assistant with local shell access (WorkBuddy Desktop, Doubao CLI, Claude Code, Codex CLI, Cursor, OpenCode, or Antigravity) and **Python 3.11+**. Zero third-party Python packages or Node build tools are needed.
> **Script Path Rule**: Always run `mindmesh.py` via **this skill's installed directory path** (`<SKILL_DIR>/mindmesh.py`), never a bare relative path when `cwd` is another repository.

## User-Facing UX Rules

1. **Zero-terminal onboarding**: Never ask non-technical users to open a terminal or edit config files manually. Run the check/launch command for them and reply in 2–4 crisp plain-language lines with the clickable local URL (`http://127.0.0.1:18790/`).
2. **Demo first when previewing**: If the user wants to try MindMesh safely without scanning local logs yet, launch the 100% fictional isolated demo:
   ```bash
   python "<SKILL_DIR>/mindmesh.py" --demo
   ```
3. **Real local Hub (strictly read-only & loopback-only)**:
   ```bash
   python "<SKILL_DIR>/mindmesh.py" hub --open
   ```
   This scans supported local tools strictly read-only (`?mode=ro`), scrubs API keys/tokens locally via `SecretScrubber`, builds the local SQLite FTS5 ledger under `<SKILL_DIR>/data/`, and opens `http://127.0.0.1:18790/`.
4. **Never expose unauthenticated LAN ports**: Only pass `--host <LAN_IP>` when the user explicitly requests multi-machine LAN access, and ALWAYS pair it with both `--token <RANDOM_SECRET>` and `--ui-token <PASSCODE>`. Prefer SSH reverse tunnels (`ssh -R 18790:127.0.0.1:18790`) so the Hub remains strictly loopback-bound.
5. **Privacy-safe offline export**:
   ```bash
   python "<SKILL_DIR>/mindmesh.py" export --out ./mindmesh-snapshot.html --privacy
   ```
6. **Compile a Context Baton handoff packet**:
   ```bash
   python "<SKILL_DIR>/mindmesh.py" baton "<session_uid_or_cluster_id>" --target codex --privacy
   ```

## Repositories

- GitHub: `https://github.com/zhulielie/MindMesh`
- Gitee Mirror: `https://gitee.com/zhulielie_admin/MindMesh`
