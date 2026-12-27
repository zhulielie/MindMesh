<p align="center">
  <img src="docs/banner.png" alt="MindMesh — Multi-Machine AI Conversation Mindmap & Context Baton Hub" width="100%">
</p>

<h1 align="center">MindMesh</h1>

<p align="center">
  <strong>Local-first, zero-dependency multi-machine AI conversation mindmap, force-directed star graph, and Context Baton relay hub.</strong><br>
  Harvest scattered coding-agent sessions across machines and tools into one federated SQLite FTS5 ledger and hand off structured context in one click.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Runtime%20Deps-Zero%20(Stdlib%20Only)-166534" alt="Stdlib Only">
  <img src="https://img.shields.io/badge/Host%20DBs-Strict%20Read--Only-D97706" alt="Strict Read-Only">
  <img src="https://img.shields.io/badge/Local--First-100%25-0D9488" alt="Local-First">
  <img src="https://img.shields.io/badge/License-MIT-475569" alt="MIT License">
</p>

<p align="center">
  <a href="README.md">简体中文文档</a> ·
  <a href="https://gitee.com/zhulielie_admin/MindMesh">Gitee Mirror</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="SKILL.md">Agent Skill (`SKILL.md`)</a>
</p>

> **1-Sentence Zero-Terminal Quickstart**
> Inside any desktop/local AI assistant with shell access (**Claude Code, Codex CLI, Cursor, OpenCode, Antigravity, WorkBuddy Desktop, or Doubao CLI**) and **Python 3.11+**, just send one sentence:
>
> **"Install `https://github.com/zhulielie/MindMesh` as a skill and launch its `--demo` mode so I can explore it."**
>
> Zero `pip install`, zero Node build step, zero API keys required.

---

## Live Preview (`--demo` Fictional Dataset)

<p align="center">
  <img src="docs/preview-stargraph.png" alt="MindMesh Force-Directed Galaxy Star Graph" width="100%">
  <br><em>Default view — Obsidian-inspired Barnes-Hut force-directed Star Graph with cross-AI relay arcs, effort/live spotlight HUD, and timeline playback</em>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/preview-light.png" alt="MindMesh Warm-Paper XMind Mindmap" width="100%">
      <p align="center"><em>Warm-Paper theme — bilateral XMind tree with effort/recency sorting and cluster folding</em></p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/preview-drawer.png" alt="MindMesh Cluster Drawer and Focused Constellation" width="100%">
      <p align="center"><em>Cluster drawer &amp; constellation focus — cross-machine sessions, Context Baton basket, and transcript pull</em></p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/preview-transcript.png" alt="MindMesh XSS-Safe Markdown Transcript Viewer" width="100%">
  <br><em>On-demand cross-machine transcript viewer — XSS-safe Markdown tables, one-click code copy, tool tags, and raw toggle</em>
</p>

---

## Overview

Developers running AI coding assistants across multiple workstations and tools routinely hit three friction points:

- **Context amnesia**: Architectural decisions made in one tool (e.g., Claude Code or Grok) have to be manually re-summarized when switching to another (e.g., Codex CLI or OpenCode).
- **Multi-machine silos**: Session histories are split across desktops, laptops, and remote Linux boxes with no unified full-text search or timeline.
- **Flat chronological lists**: Plain log viewers dump hundreds of disconnected titles without surfacing project topology, subagent ancestry, or cross-tool handoffs.

**MindMesh** runs locally using **Python 3.11+ standard library only** (zero third-party runtime dependencies) and connects remote machines through a single-file read-only probe (`relayatlas/probe_agent.py`):

- **Strict read-only host adapters**: Opens host SQLite databases with `?mode=ro` (falling back to temporary read-only snapshots when locked) and performs bounded head/tail reads on large JSONL logs.
- **Two-stage incremental clustering**: Deterministic zero-API L1 clustering (git origin, normalized workspace roots, subagent spawn trees, bilingual TF-IDF affinity, trivial title rescue, and noise filtering) plus optional L2 OpenAI-compatible summarization cached permanently by `content_hash`. Manual edits live in `user_overrides` and are never overwritten.
- **Interactive visualization & offline export**: Switch between an Obsidian-style Barnes-Hut force-directed Star Graph, a bilateral XMind tree, and a status board — with Galaxy / Dark / Warm-Paper themes, timeline playback, on-demand cross-machine Markdown transcript viewing, Privacy Demo Blur, and zero-CDN single-file HTML export.
- **Context Baton & dispatch**: Compile 1–5 session or cluster nodes into a compact Markdown handoff packet and optionally route dispatches to remote probes.

---

## 1-Second Demo Quickstart

Requires **Python 3.11+** (no `pip install` needed to run directly from source):

```bash
git clone https://github.com/zhulielie/MindMesh.git
cd MindMesh

# Launch an isolated 3-machine, 6-tool fictional demo (reads zero real host files, needs zero API keys)
python mindmesh.py --demo
```

On Windows PowerShell, you can also run:

```powershell
.\mindmesh.cmd --demo
```

Or install globally via `pip install .` to expose both `mindmesh` and `relayatlas` commands:

```bash
pip install .
mindmesh --demo
```

---

## Daily Local Workflow

```bash
# 1. Scan local AI tools read-only and start the local Hub (127.0.0.1:18790 by default)
python mindmesh.py hub --open

# 2. Run a one-shot local read-only scan and update the SQLite FTS5 ledger
python mindmesh.py scan

# 3. Compile a Context Baton Markdown handoff packet from one or more node IDs (copy <SESSION_UID> from the Web UI drawer or local ledger)
python mindmesh.py baton "<SESSION_UID>" --target codex --privacy
# Or try it against the fictional demo store: MINDMESH_DATA_DIR=data/demo python mindmesh.py baton "workstation-a:antigravity:mm-1" --target codex --privacy

# 4. Export a standalone offline single-file HTML snapshot with anonymized paths
python mindmesh.py export --out out/mindmesh-snapshot.html --privacy

# 5. (Optional) Run incremental L2 LLM summarization (DeepSeek / OpenAI / any OpenAI-compatible API)
python mindmesh.py enrich
```

### Keyboard Shortcuts

| Key | Action |
| :--- | :--- |
| `/` | Focus search bar |
| `1` / `2` / `3` | Switch between **Star Graph / Mindmap / Status Board** |
| `F` or `0` | Fit canvas to viewport |
| `Esc` | Close drawer or modal |

---

## Connecting Remote Machines (`probe_agent.py`)

`relayatlas/probe_agent.py` is a self-contained single-file Python 3.9+ script with zero external dependencies.

**Option A — Encrypted SSH Reverse Tunnel (Recommended, keeps Hub strictly loopback-only):**

```bash
# On your primary Hub machine:
python mindmesh.py hub --port 18790 --token YOUR_SHARED_SECRET

# Stream the probe once over SSH (writes zero files on the remote host):
cat relayatlas/probe_agent.py | ssh -R 18790:127.0.0.1:18790 laptop-b \
  "python -X utf8 - --once --hub http://127.0.0.1:18790 --name laptop-b --token YOUR_SHARED_SECRET"
```

**Option B — Daemon Probe over LAN / Tailscale:**

```bash
# On primary Hub (non-loopback binding requires --token; add --ui-token for LAN browser login):
python mindmesh.py hub --host <LAN_IP> --port 18790 --token YOUR_SHARED_SECRET --ui-token YOUR_UI_PASSCODE

# On a remote machine:
python probe_agent.py --hub http://<LAN_IP>:18790 --name laptop-b --token YOUR_SHARED_SECRET
```

---

## Supported Read-Only Adapters

| Source | Storage Format Read (Strictly Read-Only) | Extracted Metadata & Links |
| :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/antigravity/conversation_summaries.db` + transcript tails | Titles, previews, workspace URIs, step counts, parent/child subagent edges |
| **Codex CLI** | `~/.codex/state_5.sqlite` + `thread_history_1.sqlite` | Threads, git origin/branch, tokens, `thread_spawn_edges` ancestry |
| **Claude Code** | `~/.claude/history.jsonl` + `~/.claude/projects/*/*.jsonl` | Bounded head/tail scan (safe on multi-GB logs), `cwd`, first/last turns |
| **OpenCode** | `~/.local/share/opencode/opencode.db` | Sessions, workspace/worktree roots, fork edges |
| **WorkBuddy** | `~/.workbuddy/workbuddy.db` + project JSONL transcripts | Workspace sessions, usage counters, on-demand scrubbed transcripts |
| **Doubao** | Unencrypted local browser history SQLite + `~/Doubao/chats` workspaces | Chat titles and workspace artifacts (encrypted DBs are never touched) |
| **Grok / ChatGPT Exports** | `grok-bot-export-*.json` & standard `conversations.json` | Bot instructions, memory facts, routines, and exported conversation trees |

---

## Privacy & Security Guarantees

- **Loopback by default**: Hub binds to `127.0.0.1:18790`. Non-loopback binding is refused unless `--token` is provided.
- **Strict Host/Origin/CSRF checks**: Validates `Host` against loopback allowlists and rejects `Origin: null` and `Sec-Fetch-Site: cross-site`.
- **HMAC-SHA256 probe authentication**: Every `/api/v1/probe/*` request signs `METHOD + PATH + NODE_ID + TIMESTAMP + NONCE + SHA256(BODY)` with a ±300s replay window and in-memory nonce deduplication.
- **Neutral LAN login gate**: Non-loopback browser access requires `--ui-token` (`HttpOnly; SameSite=Lax` signed cookie); unauthenticated pages expose zero internal project or hostname identifiers.
- **Pre-storage & pre-transit redaction**: `SecretScrubber` strips API keys (`sk-*`, `sk-ant-*`, `ghp_*`, `github_pat_*`, `AIza*`, `xox*`, AWS keys), PEM private keys, `Bearer` tokens, URL credentials, and `password/token/secret` assignments locally.
- **Path-traversal & symlink guards**: On-demand transcript readers validate `source_id` strictly and confine resolved paths with `is_relative_to(...)`.
- **No arbitrary remote execution by default**: Incoming probe dispatches only write to a local inbox file unless `--allow-exec` is explicitly opted in (`shell=False` allow-listed CLIs only).

---

## Testing & Development

```bash
# Run with Python stdlib unittest (zero installs required)
python -m unittest discover -s tests -v

# Or with pytest
pip install -e ".[dev]"
pytest -v

# Verify Windows legacy console encoding safety (cp1252)
# Bash / macOS / Linux:
PYTHONIOENCODING=cp1252 pytest -v
# Windows PowerShell:
$env:PYTHONIOENCODING = "cp1252"; pytest -v
```

## License

[MIT](LICENSE)
