"""L2 Incremental Batch LLM Summarizer (OpenAI / DeepSeek / OpenAI-compatible).

Design principles:
- Zero hardcoded keys; resolves endpoint from MINDMESH_LLM_* / RELAYATLAS_LLM_*
  env vars, data/settings.json, or standard provider env vars (DEEPSEEK_API_KEY,
  OPENAI_API_KEY, OPENCODE_GO_API_KEY).
- Strict SecretScrubber redaction BEFORE any text is sent to the LLM.
- Batches 12 sessions per API call with bounded concurrency and caches every
  summary permanently in SQLite `llm_cache` by content_hash so unchanged
  sessions are never summarized twice.
- Supports both local Hub enrichment and HMAC-signed remote Hub cache sync
  (so a workstation can enrich a LAN Hub without copying keys onto the Hub host).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .config import AppConfig
from .scrubber import SecretScrubber
from .text import clean_display_title, is_trivial_text

OPENCODE_GO_BASE_URL = "https://opencode.ai/zen/go/v1"
DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"
DEFAULT_OPENAI_MODEL = "gpt-4.1-mini"

_SESSION_SYS_PROMPT = (
    "你是资深研发项目总监。请把下面多条 AI 会话记录逐条提炼为简洁中文人话标题与摘要。"
    "严格返回 JSON 对象：{\"items\":[{\"id\":\"原id\",\"title\":\"8-20字中文干货标题，直说做了什么项目/解决了什么问题，不要照抄英文提示词、不要保留'在吗'/路径/UUID\",\"summary\":\"20-55字中文一句话进展或结论\",\"next_step\":\"10-30字下一步（已完成可留空）\"}]}。"
    "严禁编造不存在的事实，严禁输出 JSON 以外的解释。"
)

_CLUSTER_SYS_PROMPT = (
    "你是资深研发项目总监。请把下面多个 AI 会话项目簇整理为干净、直观的中文项目名与一句话定位。"
    "严格返回 JSON 对象：{\"items\":[{\"id\":\"原cluster_id\",\"title\":\"4-16字干净中文项目名（把 codex-threads-xxx / svg-xxx / 杂乱英文目录改写成真正项目主题名）\",\"summary\":\"20-60字项目当前进展综述\",\"next_step\":\"10-35字建议下一步\"}]}。"
    "已有清晰项目名（如 relayatlas、auth-gateway、vector-index）可保留或微调更清晰。严禁输出 JSON 以外的文字。"
)


def resolve_llm_endpoint(config: AppConfig | None = None) -> tuple[str, str, str]:
    """Resolve `(base_url, api_key, model)` with zero hardcoded secrets."""
    cfg = config or AppConfig()
    if cfg.llm_base_url and cfg.llm_api_key:
        return cfg.llm_base_url.rstrip("/"), cfg.llm_api_key, cfg.llm_model or DEFAULT_LLM_MODEL

    ds_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if ds_key:
        return DEEPSEEK_BASE_URL, ds_key, cfg.llm_model or DEFAULT_LLM_MODEL

    oa_key = os.getenv("OPENAI_API_KEY", "").strip()
    if oa_key:
        return OPENAI_BASE_URL, oa_key, cfg.llm_model or DEFAULT_OPENAI_MODEL

    go_key = os.getenv("OPENCODE_GO_API_KEY", "").strip()
    if go_key:
        return OPENCODE_GO_BASE_URL, go_key, cfg.llm_model or os.getenv("OPENCODE_GO_MODEL", "").strip() or DEFAULT_LLM_MODEL

    return "", "", ""


def _extract_json_object(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if not s:
        return {}
    # Strip optional markdown code fences
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", s, re.I)
    if fence:
        s = fence.group(1).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        start = s.find("{")
        end = s.rfind("}")
        if 0 <= start < end:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else {}
            except ValueError:
                return {}
    return {}


def _call_chat_json(
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_payload: str,
    timeout: float = 45.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": 2200,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_payload},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data["choices"][0]["message"]["content"]
    return _extract_json_object(content)


def needs_session_summary(item: dict[str, Any]) -> bool:
    """Return True if a session benefits from LLM title/summary distillation."""
    title = str(item.get("title") or "").strip()
    raw_title = str(item.get("raw_title") or title).strip()
    if is_trivial_text(raw_title) or is_trivial_text(title):
        return True
    if len(title) > 24:
        return True
    # English prompts, XML system tags, Chinese agent preambles, command snippets, paths, or clipped excerpts
    if re.search(r"(?:^You |^NEVER |^Read |^Work |^Perform |^First,|^This session |^Plan updated:|^你是资深|<[a-zA-Z_-]{3,}>|codex-clipboard|http://|https://|[A-Z]:[/\\]|\.{3}|…$)", title):
        return True
    # Pure ASCII multi-word prompts
    if sum(1 for c in title if ord(c) < 128) / max(1, len(title)) > 0.72 and len(title) > 14:
        return True
    # Missing summary
    if not str(item.get("summary") or "").strip() and str(item.get("last_message") or "").strip():
        return True
    return False


def _prepare_session_digest(item: dict[str, Any]) -> dict[str, str]:
    key = str(item.get("cache_key") or "")
    cwd = SecretScrubber.anonymize_path(str(item.get("cwd") or ""))
    title = SecretScrubber.scrub_text(str(item.get("raw_title") or item.get("title") or ""))[:140]
    prompt = SecretScrubber.scrub_text(str(item.get("first_prompt") or ""))[:220]
    last = SecretScrubber.scrub_text(str(item.get("last_message") or item.get("summary") or ""))[:260]
    return {
        "id": key,
        "tool": f"{item.get('machine_id', '')}/{item.get('tool', '')}",
        "cwd": cwd[-60:],
        "title": title,
        "prompt": prompt,
        "conclusion": last,
    }


def _prepare_cluster_digest(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("cache_key") or ""),
        "current_name": SecretScrubber.scrub_text(str(item.get("title") or ""))[:60],
        "domain": str(item.get("domain_title") or ""),
        "count": int(item.get("session_count") or 0),
        "samples": [SecretScrubber.scrub_text(str(s))[:90] for s in (item.get("samples") or [])[:8]],
    }


def enrich_pending_items(
    session_items: list[dict[str, Any]],
    cluster_items: list[dict[str, Any]],
    *,
    config: AppConfig | None = None,
    batch_size: int = 12,
    workers: int = 4,
    on_batch: Any = None,
) -> tuple[list[tuple[str, str, dict[str, str]]], dict[str, Any]]:
    """Batch-summarize pending sessions and clusters via configured LLM.

    Returns `(cache_entries, stats)` where each entry is `(cache_key, model, payload)`.
    """
    base_url, api_key, model = resolve_llm_endpoint(config)
    if not (base_url and api_key):
        return [], {"ok": False, "error": "No LLM endpoint configured (set MINDMESH_LLM_* / DEEPSEEK_API_KEY / OPENAI_API_KEY or configure Settings in the web UI)"}

    entries: list[tuple[str, str, dict[str, str]]] = []
    errors = 0

    def run_batch(sys_prompt: str, digests: list[dict[str, Any]], is_cluster: bool) -> list[tuple[str, str, dict[str, str]]]:
        valid_ids = {d["id"] for d in digests}
        user_msg = json.dumps({"items": digests}, ensure_ascii=False)
        parsed: dict[str, Any] = {}
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                parsed = _call_chat_json(base_url, api_key, model, sys_prompt, user_msg, timeout=55.0)
                if isinstance(parsed.get("items"), list):
                    last_err = None
                    break
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, OSError) as exc:
                last_err = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
        if last_err is not None and not isinstance(parsed.get("items"), list):
            raise last_err
        raw_items = parsed.get("items")
        if not isinstance(raw_items, list):
            return []
        out: list[tuple[str, str, dict[str, str]]] = []
        max_title = 24 if is_cluster else 36
        for obj in raw_items:
            if not isinstance(obj, dict):
                continue
            cid = str(obj.get("id") or "").strip()
            if cid not in valid_ids:
                continue
            t = clean_display_title(SecretScrubber.scrub_text(str(obj.get("title") or "")), max_title)
            s = SecretScrubber.scrub_text(str(obj.get("summary") or "")).strip()[:220]
            nxt = SecretScrubber.scrub_text(str(obj.get("next_step") or "")).strip()[:140]
            if not t or is_trivial_text(t):
                continue
            out.append((cid, model, {"title": t, "summary": s, "next_step": nxt}))
        return out

    tasks: list[tuple[str, list[dict[str, Any]], bool]] = []
    if cluster_items:
        c_digests = [_prepare_cluster_digest(c) for c in cluster_items]
        for i in range(0, len(c_digests), 10):
            tasks.append((_CLUSTER_SYS_PROMPT, c_digests[i : i + 10], True))
    if session_items:
        s_digests = [_prepare_session_digest(s) for s in session_items]
        for i in range(0, len(s_digests), batch_size):
            tasks.append((_SESSION_SYS_PROMPT, s_digests[i : i + batch_size], False))

    if not tasks:
        return [], {"ok": True, "model": model, "batches": 0, "summarized": 0, "errors": 0}

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(tasks)))) as pool:
        futs = [pool.submit(run_batch, sp, dg, is_c) for sp, dg, is_c in tasks]
        done_batches = 0
        for fut in as_completed(futs):
            done_batches += 1
            try:
                batch_entries = fut.result()
                entries.extend(batch_entries)
                if on_batch is not None and batch_entries:
                    on_batch(done_batches, len(tasks), batch_entries)
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, OSError):
                errors += 1

    return entries, {
        "ok": True,
        "model": model,
        "batches": len(tasks),
        "summarized": len(entries),
        "errors": errors,
    }


def collect_pending_from_store(store: Any, *, max_sessions: int = 600, all_sessions: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Gather un-cached non-noise sessions and clusters from `store`."""
    from .clustering import is_noise_session, smart_display_title

    cached = store.list_llm_cache()
    overrides = store.list_user_overrides()
    sessions = store.list_sessions()
    clusters = store.list_clusters()

    pending_sessions: list[dict[str, Any]] = []
    by_cluster: dict[str, list[dict[str, Any]]] = {}
    for s in sessions:
        ov = overrides.get(s["uid"])
        if ov and ov.get("deleted"):
            continue
        if is_noise_session(s, ov):
            continue
        cid = s.get("cluster_id") or ""
        if cid:
            by_cluster.setdefault(cid, []).append(s)
        chash = str(s.get("content_hash") or s["uid"])
        ckey = f"sess:{chash}"
        if len(pending_sessions) < max_sessions and ckey not in cached:
            if all_sessions or needs_session_summary(s):
                pending_sessions.append({
                    "cache_key": ckey,
                    "uid": s["uid"],
                    "machine_id": s.get("machine_id") or "",
                    "tool": s.get("tool") or "",
                    "cwd": s.get("cwd") or "",
                    "title": s.get("title") or "",
                    "raw_title": s.get("raw_title") or s.get("title") or "",
                    "first_prompt": s.get("first_prompt") or "",
                    "last_message": s.get("last_message") or "",
                    "summary": s.get("summary") or "",
                })

    pending_clusters: list[dict[str, Any]] = []
    for c in clusters:
        cid = c["cluster_id"]
        if cid == "clu-chitchat-noise":
            continue
        members = by_cluster.get(cid, [])
        if not members:
            continue
        ckey = f"clu:{cid}"
        if ckey in cached:
            continue
        pending_clusters.append({
            "cache_key": ckey,
            "cluster_id": cid,
            "title": c.get("title") or cid,
            "domain_title": c.get("domain_title") or "",
            "session_count": len(members),
            "samples": [
                cached.get(f"sess:{m.get('content_hash') or m['uid']}", {}).get("title")
                or smart_display_title(m)
                for m in members[:8]
            ],
        })

    return pending_sessions, pending_clusters


def enrich_store_local(store: Any, config: AppConfig | None = None, *, max_sessions: int = 600, all_sessions: bool = False) -> dict[str, Any]:
    """Run incremental L2 LLM enrichment directly against a local `AtlasStore`."""
    p_sess, p_clu = collect_pending_from_store(store, max_sessions=max_sessions, all_sessions=all_sessions)
    entries, stats = enrich_pending_items(p_sess, p_clu, config=config)
    saved = store.set_llm_cache_batch(entries) if entries else 0
    stats["saved"] = saved
    stats["pending_sessions"] = len(p_sess)
    stats["pending_clusters"] = len(p_clu)
    return stats
