# MindMesh Architecture

## 1. Layered Overview

```mermaid
flowchart LR
    subgraph Probes["Workstations & Remote Hosts (Strictly Read-Only Probes)"]
        P1["workstation-a (Windows)<br/>Antigravity · Codex · Claude · OpenCode"]
        P2["laptop-b (macOS)<br/>Claude · Codex · Cursor · Grok JSON"]
        P3["dev-server (Linux)<br/>Standalone probe_agent.py (Python 3.9+)"]
    end

    subgraph Hub["MindMesh Hub (127.0.0.1:18790 default)"]
        ING["Ingest API<br/>HMAC-SHA256 Auth + Nonce Replay Guard + SecretScrubber"]
        DB["SQLite WAL + FTS5 Ledger<br/>machines · sessions · edges · clusters · overrides · dispatches"]
        CLU["Two-Stage Incremental Clustering<br/>L1 Deterministic (Zero-API) + Optional L2 Cached LLM"]
        BAT["Context Baton Compiler &<br/>On-Demand Transcript / Dispatch Broker"]
    end

    subgraph UI["Zero-CDN Web UI & Offline Exports"]
        CAN["Star Graph (Barnes-Hut) · Bilateral XMind Tree · Status Board<br/>Timeline Replay · Markdown Transcript Modal · Privacy Blur"]
        EXP["Standalone Offline Single-File HTML Snapshot (Strict CSP)"]
    end

    P1 & P2 & P3 -->|"Scrubbed delta + heartbeat"| ING
    ING --> DB --> CLU --> DB
    DB --> CAN
    CAN -->|"Compile baton / fetch transcript / dispatch"| BAT
    BAT -->|"Signed combined poll & local inbox"| Probes
    DB --> EXP
```

---

## 2. Read-Only Host Adapters (`relayatlas/adapters/`)

Every adapter obeys a strict **zero-write contract**:
- Host SQLite databases are opened with `file:...?mode=ro` and `PRAGMA query_only=ON`. When WAL sidecars are locked or missing, MindMesh copies the DB + `-wal/-shm` into a short-lived temporary directory, reads it read-only, and immediately deletes the temporary copy.
- Large JSONL logs (Claude Code, WorkBuddy, Antigravity transcripts) use bounded head/tail reads (`32 KB + 64 KB` for index scanning; `4 MB` tail cap for on-demand full transcripts), keeping scans fast even on multi-GB log directories.
- `SecretScrubber` strips API keys (`sk-*`, `sk-ant-*`, `ghp_*`, `github_pat_*`, `AIza*`, `xox*`, AWS `AKIA/ASIA`), PEM private keys, `Bearer` tokens, URL credentials, and `password/token/secret` assignments **before** storing to SQLite, transmitting from a remote probe, or sending to an optional LLM summarizer.

| Adapter | Local Storage Read (Read-Only) | Extracted Signals |
| :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/antigravity/conversation_summaries.db` + transcript tails | Titles, previews, workspace URIs, step counts, `conversation_parents` edges |
| **Codex CLI** | `~/.codex/state_5.sqlite` + `thread_history_1.sqlite` | Threads, git origin/branch, tokens, `thread_spawn_edges` ancestry |
| **Claude Code** | `~/.claude/history.jsonl` + `~/.claude/projects/*/*.jsonl` | Bounded head/tail turns, `cwd`, branch, step counts |
| **OpenCode** | `~/.local/share/opencode/opencode.db` | `session_v2`, `project`/`worktree`, parent fork edges |
| **WorkBuddy** | `~/.workbuddy/workbuddy.db` + `~/.workbuddy/projects/*/*.jsonl` | Workspace sessions, token usage, on-demand scrubbed transcripts |
| **Doubao** | Unencrypted local Chromium `History` + `~/Doubao/chats` / `~/.doubao/chats` | Chat titles & workspace files (encrypted DBs are never touched) |
| **Grok / ChatGPT Exports** | `grok-bot-export-*.json` & `conversations.json` | Bot instructions, memory banks, routines, exported conversation trees |

---

## 3. Two-Stage Incremental Clustering (`relayatlas/clustering.py`)

1. **L1 Deterministic Clustering (Zero API keys, millisecond runtime)**:
   - Normalizes git repository roots, meaningful workspace directories, and subagent spawn trees.
   - Rescues hollow Turn-1 titles (e.g. `"hi"`, `"在吗"`, clipboard stubs, XML wrappers) using the first substantive prompt or conclusion; filters empty chit-chat stubs out of the main canvas (toggleable).
   - Attaches cwd-less sessions via bilingual TF-IDF inverted-index cosine affinity and automatically splits oversized catch-all buckets.
   - Detects intra-cluster and cross-cluster **Cross-AI / Cross-Machine Relay Arcs** and Obsidian-style shared-concept twin-links.
2. **L2 Optional Cached Summarization (`relayatlas/llm_enricher.py`)**:
   - Opt-in batch distillation via any OpenAI-compatible endpoint (`MINDMESH_LLM_*`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, or Web UI Settings).
   - Every summary is cached permanently in `llm_cache` by `content_hash`.
   - Manual edits, statuses, pins, and memos live in `user_overrides` and are **never** overwritten on re-scan or re-clustering.

---

## 4. Federation Security & Isolation (`hub_server.py` + `probe_agent.py`)

- **Loopback default**: Hub binds to `127.0.0.1:18790` by default and refuses non-loopback binding without `--token`.
- **Origin & CSRF protection**: Browser routes validate `Host` against strict loopback/same-host allowlists, reject `Origin: null` and `Sec-Fetch-Site: cross-site`, and enforce `HttpOnly; SameSite=Lax` signed session cookies (`--ui-token`) with a neutral unauthenticated login page on LAN hosts.
- **HMAC-SHA256 probe protocol**: All `/api/v1/probe/*` endpoints verify `METHOD + PATH + NODE_ID + TIMESTAMP + NONCE + SHA256(BODY)` within a ±300s replay window and in-memory nonce deduplication.
- **Path-traversal & symlink guards**: On-demand transcript readers enforce strict `source_id` regex validation plus `Path.resolve().is_relative_to(...)` confinement.
- **Zero-exec default**: Incoming probe dispatches only write to `~/.relayatlas/probe-inbox.json` unless `--allow-exec` is explicitly opted in (and even then only runs allow-listed CLIs with `shell=False`).
- **Isolated Demo Mode (`--demo`)**: Seeds a 100% fictional 3-machine dataset in `data/demo`, serves synthetic Markdown transcripts, and disables real host scanning on `/api/v1/scan` so demos and recordings never expose private conversations.
