"""Two-stage incremental semantic clustering & Cross-AI Relay edge engine.

Stage L1 (deterministic, zero-API, millisecond-speed):
  - Normalizes git repos & meaningful workspace roots
  - Preserves parent/spawn subagent ancestry
  - Matches cwd-less sessions (Antigravity / Grok / OpenCode) via bilingual keyword + TF-IDF affinity
  - Balances project clusters across bilateral XMind domains
  - Detects Cross-AI and Cross-Machine relay arcs

Stage L2 (optional incremental LLM enrichment):
  - Triggered only when RELAYATLAS_LLM_API_KEY and RELAYATLAS_LLM_BASE_URL are configured
  - Caches cluster rollups by content_hash in SQLite llm_cache
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AppConfig
from .models import GraphEdge, TopicCluster
from .scrubber import SecretScrubber
from .text import (
    clean_display_title,
    extract_substantive_snippet,
    is_chitchat_reply,
    is_trivial_text,
    strip_system_tags,
)

GENERIC_DIRS = {
    "", ".", "/", "users", "home", "desktop", "downloads", "documents", "scratch",
    "tmp", "temp", "work", "codex", "claude", "projects", "repos", "code", "dev",
    "default", "默认项目", "worker-a", "worker-b", "dev-team-lead",
    "administrator", "root", "antigravity", ".gemini", ".codex", ".claude",
    "opencode", "workbuddy", "doubao", "chats", "new-chat",
    Path.home().name.lower(),
}

BOILERPLATE_PREFIXES = (
    "context from ",
    "files mentioned by the user",
    "you are a senior ",
    "you are implementing ",
    "you are an ",
    "you are acting as ",
    "<user_request>",
    "system:",
)

DEFAULT_DOMAINS: list[dict[str, Any]] = [
    {
        "id": "dom-product",
        "title": "工程研发与产品",
        "color": "#2563EB",
        "side": "right",
        "keywords": [
            "app", "ios", "android", "desktop", "swift", "electron", "windows", "web",
            "server", "api", "site", "platform", "deploy", "build", "release", "store",
            "product", "平台", "双端", "桌面端", "客户端", "安卓", "苹果", "服务",
            "frontend", "backend", "worker", "cloudflare", "nginx", "gitea", "github",
        ],
    },
    {
        "id": "dom-ai",
        "title": "AI 工具链与智能体",
        "color": "#0D9488",
        "side": "left",
        "keywords": [
            "mindmesh", "relayatlas", "codex", "claude", "antigravity", "opencode", "cursor",
            "mcp", "agent", "swarm", "llm", "prompt", "skill", "plugin", "probe", "hub",
            "同步", "编排", "脑图", "探针", "工具链", "智能体", "接力",
            "cli", "automation", "workflow", "session", "memory", "rag", "embedding",
        ],
    },
    {
        "id": "dom-media",
        "title": "视频创作与内容运营",
        "color": "#E11D48",
        "side": "right",
        "keywords": [
            "video", "4k", "hyperframes", "tts", "audio", "subtitle",
            "render", "ffmpeg", "media", "screen", "record", "thumbnail", "cover",
            "视频", "口播", "录屏", "剪辑", "自媒体", "发文", "内容",
            "播客", "封面", "配音", "字幕", "动效", "图文",
        ],
    },
    {
        "id": "dom-edu",
        "title": "教学工坊与学习项目",
        "color": "#D97706",
        "side": "left",
        "keywords": [
            "math", "english", "study", "homework", "quiz", "exam",
            "tutor", "socrates", "teacher", "student", "course", "vocab", "word",
            "数学", "英语", "作业", "单词", "教学", "苏格拉底",
            "批改", "错题", "学习", "课程", "绘本", "练习",
        ],
    },
    {
        "id": "dom-knowledge",
        "title": "知识库 · 记忆与战略",
        "color": "#7C3AED",
        "side": "left",
        "keywords": [
            "grok", "strategy", "research", "plan", "roadmap", "compliance",
            "memory bank", "user facts", "instructions", "routine", "patent", "docs",
            "文档", "规范", "战略", "研究", "复盘", "记忆",
            "规划", "调研", "架构", "白皮书", "开源", "设计",
        ],
    },
    {
        "id": "dom-lab",
        "title": "工作区与实验工坊",
        "color": "#475569",
        "side": "right",
        "keywords": [
            "game", "sandbox", "demo", "test", "experiment", "prototype",
            "游戏", "实验", "测试", "原型", "图形", "渲染",
            "shader", "webgl", "3d", "帧动画", "mod", "模组", "benchmark", "jit", "aot",
        ],
    },
]

_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{2,}|[\u4e00-\u9fff]{2,6}")
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are", "not",
    "can", "will", "have", "all", "into", "only", "use", "using", "file", "files",
    "code", "json", "python", "local", "project", "session", "untitled", "default",
    "users", "scratch", "documents", "downloads", "windows", "senior", "engineer",
    "implementing", "create", "update", "check", "run", "test", "tests", "make",
    "astra", "null", "none", "true", "false", "root", "subagent", "ultra",
    "gpt", "claude", "codex", "antigravity", "workbuddy", "opencode", "doubao",
    "home", "master", "worker", "main", "temp", "appdata", "roaming",
    "一个", "这个", "那个", "帮我", "可以", "需要", "进行", "已经", "现在", "一下",
    "怎么", "什么", "如何", "我们", "没有", "问题", "继续", "完成", "查看", "整理",
}


def tokenize(text: str) -> list[str]:
    if not text:
        return []
    raw = _TOKEN_RE.findall(text.lower())
    out: list[str] = []
    for tok in raw:
        if tok in _STOPWORDS:
            continue
        if len(tok) >= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in tok):
            # Split longer CJK phrases into overlapping bigrams + full phrase for matching
            out.append(tok)
            for i in range(0, min(len(tok) - 1, 6)):
                bg = tok[i : i + 2]
                if bg not in _STOPWORDS:
                    out.append(bg)
        else:
            out.append(tok)
    return out


def smart_display_title_info(row: dict[str, Any]) -> tuple[str, str]:
    """Return `(display_title, rescued_from)`.

    When a session's Turn-1 title is a trivial greeting (e.g. "在吗"), clipboard image
    stub, UUID, or prompt boilerplate, automatically rescue a crisp topic title from
    the session's substantive prompt/summary/conclusion.
    """
    title = str(row.get("title") or "").strip()
    raw_title = str(row.get("raw_title") or "").strip()
    first_prompt = str(row.get("first_prompt") or "").strip()
    summary = str(row.get("summary") or "").strip()
    last_message = str(row.get("last_message") or "").strip()
    cwd = str(row.get("cwd") or "").strip()

    if title and not is_trivial_text(title):
        return clean_display_title(title, 72), ""

    original_label = clean_display_title(title or raw_title, 28) if (title or raw_title) else ""
    for blob in (first_prompt, last_message, summary, raw_title):
        rescued = extract_substantive_snippet(blob, 56)
        if rescued and not is_trivial_text(rescued):
            return rescued, original_label

    leaf = _workspace_anchor(cwd)
    if leaf:
        return clean_display_title(f"{leaf} · {row.get('tool', 'session')}", 56), original_label
    return clean_display_title(title or summary or str(row.get("source_id") or "Untitled"), 56), ""


def smart_display_title(row: dict[str, Any]) -> str:
    return smart_display_title_info(row)[0]


def is_noise_session(row: dict[str, Any], override: dict[str, Any] | None = None) -> bool:
    """Classify hollow chit-chat, empty stubs, and automated Guardian approval plumbing.

    Substantive chats that started with "在吗" (and have real conclusions) are RESCUED,
    NOT hidden. Manual/pinned sessions are never marked as noise.
    """
    if override and (override.get("pinned") or override.get("memo") or override.get("title")):
        return False
    if row.get("tool") == "manual":
        return False

    raw_title = str(row.get("raw_title") or row.get("title") or "").strip()
    title_low = raw_title.lower()
    last_msg = str(row.get("last_message") or "").strip()
    summary = str(row.get("summary") or "").strip()
    first_prompt = str(row.get("first_prompt") or "").strip()

    # 1. Internal automated approval plumbing (Codex Guardian review)
    if title_low in ("guardian review", "approval review"):
        return True

    # 2. Check if the session has any substantive content at all
    display_title, rescued_from = smart_display_title_info(row)
    if not is_trivial_text(raw_title):
        return False

    # Trivial Turn-1 title (e.g. "在吗", "hello", UUID, clipboard-only)
    # If we successfully rescued a real substantive topic title -> KEEP IT!
    if rescued_from and not is_trivial_text(display_title):
        # Double-check rescued title wasn't just a generic workspace fallback with zero reply
        has_real_body = any(
            extract_substantive_snippet(blob, 40)
            for blob in (last_msg, summary, first_prompt)
        )
        if has_real_body:
            return False

    # Otherwise check whether it truly had deep multi-turn work
    steps = int(row.get("step_count") or 0)
    tokens = int(row.get("tokens_used") or 0)
    if steps >= 4 or (tokens >= 120_000 and not is_chitchat_reply(last_msg or summary)):
        return False
    return True


def _repo_from_git_url(url: str) -> str:
    if not url:
        return ""
    cleaned = url.strip().rstrip("/").removesuffix(".git")
    parts = [p for p in re.split(r"[/:]", cleaned) if p]
    return parts[-1] if parts else ""


def _workspace_anchor(cwd: str) -> str:
    if not cwd:
        return ""
    parts = [p for p in cwd.replace("\\", "/").split("/") if p and not re.fullmatch(r"[A-Za-z]:", p)]
    for part in reversed(parts):
        low = part.lower()
        if low in GENERIC_DIRS:
            continue
        if low.endswith("-worker") or low.startswith(("new-chat", "automation-20", "scratch-20")):
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:-\d{2}-\d{2}-\d{2})?", low):
            continue
        if re.fullmatch(r"svg-[\d-]+", low) or low.startswith("svg-svg-"):
            continue
        if re.fullmatch(r"[a-z]{1,4}(?:-[a-z0-9]{1,2})?", low):
            continue
        if is_trivial_text(part):
            continue
        return part
    return ""


def _split_oversized_catchalls(
    assignments: dict[str, str],
    cluster_labels: dict[str, str],
    pinned_domains: dict[str, str],
    by_uid: dict[str, dict[str, Any]],
    doc_tokens: dict[str, Counter[str]],
    idf: dict[str, float],
) -> None:
    """Split oversized catch-all buckets (>= 42 sessions) into 2-4 crisp thematic sub-clusters."""
    members: dict[str, list[str]] = defaultdict(list)
    for uid, cid in assignments.items():
        members[cid].append(uid)

    for cid, uids in list(members.items()):
        if len(uids) < 42 or cid == "clu-chitchat-noise":
            continue
        if not (cid.endswith("-bucket") or cid.endswith("-general")):
            continue
        # Rank discriminative tokens present in 10%..55% of this bucket
        local_df: Counter[str] = Counter()
        for u in uids:
            for t in doc_tokens.get(u, ()):
                if len(t) >= 2:
                    local_df[t] += 1
        n_u = len(uids)
        min_df = max(5, int(n_u * 0.08))
        max_df = max(min_df + 1, int(n_u * 0.58))
        candidates = [
            (t, cnt * idf.get(t, 1.0))
            for t, cnt in local_df.items()
            if min_df <= cnt <= max_df
        ]
        candidates.sort(key=lambda kv: kv[1], reverse=True)
        if not candidates:
            continue

        # Greedily select up to 3 orthogonal seed themes that cover disjoint slices
        k_max = 4 if n_u >= 110 else 3
        chosen_seeds: list[tuple[str, set[str]]] = []
        covered: set[str] = set()
        for tok, _ in candidates[:60]:
            if len(chosen_seeds) >= k_max - 1:
                break
            hit_uids = {u for u in uids if tok in doc_tokens.get(u, ()) and u not in covered}
            if len(hit_uids) >= max(8, int(n_u * 0.12)):
                chosen_seeds.append((tok, hit_uids))
                covered.update(hit_uids)

        if not chosen_seeds:
            continue

        # Assign remaining sessions by highest cosine affinity to a chosen seed centroid
        seed_bags: list[tuple[str, Counter[str], list[str]]] = []
        for tok, hit_set in chosen_seeds:
            bag: Counter[str] = Counter()
            for u in hit_set:
                bag.update(doc_tokens.get(u, ()))
            seed_bags.append((tok, bag, list(hit_set)))

        # Precompute norms for seed bags once before loop
        idf_sq = {t: w * w for t, w in idf.items()}
        seed_norms = [
            math.sqrt(sum((v * v) * idf_sq.get(t, 1.0) for t, v in bag.items()))
            for _, bag, _ in seed_bags
        ]

        remainder: list[str] = []
        for u in uids:
            if u in covered:
                continue
            u_toks = doc_tokens.get(u, Counter())
            if not u_toks:
                remainder.append(u)
                continue
            n1 = math.sqrt(sum((v * v) * idf_sq.get(t, 1.0) for t, v in u_toks.items()))
            best_idx = -1
            best_sim = 0.20
            if n1 > 0.0:
                for idx, (_, bag, _) in enumerate(seed_bags):
                    n2 = seed_norms[idx]
                    if n2 <= 0.0:
                        continue
                    dot = 0.0
                    for t, v1 in u_toks.items():
                        v2 = bag.get(t)
                        if v2:
                            dot += v1 * v2 * idf_sq.get(t, 1.0)
                    sim = dot / (n1 * n2)
                    if sim > best_sim:
                        best_sim = sim
                        best_idx = idx
            if best_idx >= 0:
                seed_bags[best_idx][2].append(u)
            else:
                remainder.append(u)

        # Only commit split if at least 2 meaningful sub-groups exist
        non_empty = [(tok, grp) for tok, _, grp in seed_bags if len(grp) >= 8]
        if not non_empty or (len(non_empty) == 1 and len(remainder) < 8):
            continue

        base_label = cluster_labels.get(cid, cid)
        base_dom = pinned_domains.get(cid)
        for idx, (tok, grp) in enumerate(non_empty, start=1):
            sub_cid = _slugify(f"{cid}-sub-{tok}")
            if sub_cid == cid:
                sub_cid = f"{cid}-s{idx}"
            cluster_labels.setdefault(sub_cid, f"{base_label} · {tok}")
            if base_dom:
                pinned_domains[sub_cid] = base_dom
            for u in grp:
                assignments[u] = sub_cid


def _load_domains(data_dir: Path | None) -> list[dict[str, Any]]:
    if data_dir:
        custom = data_dir / "domains.json"
        if custom.is_file():
            try:
                parsed = json.loads(custom.read_text(encoding="utf-8"))
                if isinstance(parsed, list) and parsed:
                    return parsed
            except (OSError, ValueError):
                pass
    return DEFAULT_DOMAINS


def _classify_domain(text: str, tool: str, domains: list[dict[str, Any]]) -> dict[str, Any]:
    low = text.lower()
    best = domains[-1]
    best_score = 0
    for dom in domains:
        score = 0
        for kw in dom.get("keywords", []):
            if kw.lower() in low:
                score += 2 if len(kw) >= 4 else 1
        if score > best_score:
            best_score = score
            best = dom
    if best_score == 0:
        if tool == "grok":
            for dom in domains:
                if dom["id"] == "dom-knowledge":
                    return dom
        elif tool in ("antigravity", "opencode"):
            for dom in domains:
                if dom["id"] == "dom-ai":
                    return dom
    return best


def _slugify(label: str) -> str:
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", label.strip().lower()).strip("-")
    if not slug:
        return "cluster-" + hashlib.sha256(label.encode("utf-8", errors="ignore")).hexdigest()[:8]
    if len(slug) > 40:
        digest = hashlib.sha256(label.encode("utf-8", errors="ignore")).hexdigest()[:6]
        slug = slug[:33] + "-" + digest
    return "clu-" + slug


def _cosine_tf(c1: Counter[str], c2: Counter[str], idf: dict[str, float]) -> float:
    if not c1 or not c2:
        return 0.0
    small, big = (c1, c2) if len(c1) <= len(c2) else (c2, c1)
    dot = 0.0
    for t, v1 in small.items():
        v2 = big.get(t)
        if v2:
            w = idf.get(t, 1.0)
            dot += v1 * v2 * w * w
    if dot <= 0.0:
        return 0.0
    n1 = math.sqrt(sum((v * idf.get(t, 1.0)) ** 2 for t, v in c1.items()))
    n2 = math.sqrt(sum((v * idf.get(t, 1.0)) ** 2 for t, v in c2.items()))
    return dot / (n1 * n2) if n1 and n2 else 0.0


def _optional_llm_enrich(
    cluster: TopicCluster,
    sample_sessions: list[dict[str, Any]],
    config: AppConfig,
    store: Any,
) -> None:
    if not (config.llm_api_key and config.llm_base_url):
        return
    model = config.llm_model or "deepseek-chat"
    finger = hashlib.sha256(
        json.dumps(
            [cluster.cluster_id, [s.get("content_hash") for s in sample_sessions[:8]]],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    cached = store.get_llm_cache(finger) if hasattr(store, "get_llm_cache") else None
    if cached:
        cluster.title = cached.get("title") or cluster.title
        cluster.summary = cached.get("summary") or cluster.summary
        if cached.get("next_step"):
            cluster.meta["next_step"] = cached["next_step"]
        return

    bullets = "\n".join(
        f"- [{s.get('machine_id')}/{s.get('tool')}] {smart_display_title(s)}: {(s.get('summary') or s.get('last_message') or '')[:140]}"
        for s in sample_sessions[:8]
    )
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": "Summarize this cluster of AI sessions into concise JSON: {\"title\": \"<=28 chars\", \"summary\": \"<=120 chars\", \"next_step\": \"<=80 chars\"}. Preserve language (Chinese/English).",
            },
            {"role": "user", "content": f"Cluster: {cluster.title}\nSessions:\n{bullets}"},
        ],
    }
    url = config.llm_base_url.rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.llm_api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            clean = {
                "title": SecretScrubber.scrub_text(str(parsed.get("title") or ""))[:40],
                "summary": SecretScrubber.scrub_text(str(parsed.get("summary") or ""))[:220],
                "next_step": SecretScrubber.scrub_text(str(parsed.get("next_step") or ""))[:140],
            }
            if clean["title"]:
                cluster.title = clean["title"]
            if clean["summary"]:
                cluster.summary = clean["summary"]
            if clean["next_step"]:
                cluster.meta["next_step"] = clean["next_step"]
            if hasattr(store, "set_llm_cache"):
                store.set_llm_cache(finger, model, clean)
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError, OSError):
        return


def run_clustering(
    store: Any,
    config: AppConfig | None = None,
) -> tuple[list[TopicCluster], list[GraphEdge], dict[str, str]]:
    """Run L1 (+ optional L2) clustering on all sessions in `store` and persist results."""
    cfg = config or AppConfig()
    domains = _load_domains(cfg.data_dir)
    sessions = store.list_sessions()
    if not sessions:
        store.replace_clusters_and_relay_edges([], [], {})
        return [], [], {}

    overrides = store.list_user_overrides()
    by_uid = {s["uid"]: s for s in sessions}
    edges = store.list_edges()
    parent_by_child: dict[str, str] = {}
    for e in edges:
        if e["kind"] in ("spawn", "parent") and e["dst_uid"] in by_uid and e["src_uid"] in by_uid:
            parent_by_child[e["dst_uid"]] = e["src_uid"]

    def root_ancestor(uid: str) -> str:
        cur = uid
        seen = {cur}
        while cur in parent_by_child:
            nxt = parent_by_child[cur]
            if nxt in seen:
                break
            seen.add(nxt)
            cur = nxt
        return cur

    # Precompute title info, noise flags, token bags & IDF ONCE per session
    title_cache: dict[str, tuple[str, str]] = {}
    noise_cache: dict[str, bool] = {}
    doc_tokens: dict[str, Counter[str]] = {}
    df: Counter[str] = Counter()
    for s in sessions:
        uid = s["uid"]
        t_info = smart_display_title_info(s)
        title_cache[uid] = t_info
        ov = overrides.get(uid)
        noisy = is_noise_session(s, ov)
        noise_cache[uid] = noisy
        if noisy:
            doc_tokens[uid] = Counter()
            continue
        blob = " ".join([
            t_info[0],
            str(s.get("cwd") or ""),
            str(s.get("git_origin_url") or ""),
            str(s.get("summary") or "")[:240],
            " ".join(s.get("tags") or []),
        ])
        toks = Counter(tokenize(blob))
        doc_tokens[uid] = toks
        for t in toks:
            df[t] += 1
    n_docs = max(1, len(sessions) - sum(noise_cache.values()))
    idf = {t: math.log((n_docs + 1) / (c + 1)) + 1.0 for t, c in df.items()}

    # Pass 1: Deterministic anchors (override -> git repo -> meaningful cwd -> grok bot)
    assignments: dict[str, str] = {}
    cluster_labels: dict[str, str] = {}
    pinned_domains: dict[str, str] = {}
    unassigned: list[dict[str, Any]] = []

    for s in sessions:
        uid = s["uid"]
        ov = overrides.get(uid)
        if ov and ov.get("cluster_id"):
            cid = str(ov["cluster_id"])
            assignments[uid] = cid
            cluster_labels.setdefault(cid, cid.removeprefix("clu-"))
            continue

        if noise_cache[uid]:
            assignments[uid] = "clu-chitchat-noise"
            cluster_labels.setdefault("clu-chitchat-noise", "水聊与系统审批（默认隐藏）")
            pinned_domains["clu-chitchat-noise"] = domains[-1]["id"]
            continue

        anc = by_uid[root_ancestor(uid)]
        repo = _repo_from_git_url(str(anc.get("git_origin_url") or ""))
        ws = _workspace_anchor(str(anc.get("cwd") or ""))
        meta = anc.get("raw_meta") or {}
        bot_name = str(meta.get("bot") or "").strip() if anc.get("tool") == "grok" else ""
        anchor_label = repo or ws or (f"Grok · {bot_name}" if bot_name else "")
        if anchor_label:
            cid = _slugify(anchor_label)
            assignments[uid] = cid
            cluster_labels.setdefault(cid, anchor_label)
        else:
            unassigned.append(s)

    # Build centroids + inverted index + cached squared norms for anchored clusters
    idf_sq: dict[str, float] = {t: w * w for t, w in idf.items()}
    cluster_token_bags: dict[str, Counter[str]] = defaultdict(Counter)
    cluster_sq_norms: dict[str, float] = defaultdict(float)
    token_to_clusters: dict[str, set[str]] = defaultdict(set)
    cluster_machines: dict[str, set[str]] = defaultdict(set)

    def _add_tokens_to_cluster(cid: str, toks: Counter[str]) -> None:
        if not toks:
            return
        bag = cluster_token_bags[cid]
        sq = cluster_sq_norms[cid]
        for t, dv in toks.items():
            old = bag.get(t, 0)
            new = old + dv
            bag[t] = new
            sq += (new * new - old * old) * idf_sq.get(t, 1.0)
            if old == 0:
                token_to_clusters[t].add(cid)
        cluster_sq_norms[cid] = sq

    for uid, cid in assignments.items():
        _add_tokens_to_cluster(cid, doc_tokens[uid])
        cluster_machines[cid].add(str(by_uid[uid].get("machine_id") or ""))

    # Pass 2: Attach unassigned sessions via inverted index (exact cosine, ~30x faster)
    for s in unassigned:
        uid = s["uid"]
        mach = str(s.get("machine_id") or "")
        anc_uid = root_ancestor(uid)
        if anc_uid in assignments:
            assignments[uid] = assignments[anc_uid]
            continue

        toks = doc_tokens[uid]
        best_cid = ""
        best_sim = 0.0
        if toks:
            n1_sq = 0.0
            dots: dict[str, float] = {}
            for t, v1 in toks.items():
                w2 = idf_sq.get(t, 1.0)
                n1_sq += (v1 * v1) * w2
                cands = token_to_clusters.get(t)
                if not cands:
                    continue
                v1_w2 = v1 * w2
                for cid in cands:
                    dots[cid] = dots.get(cid, 0.0) + v1_w2 * cluster_token_bags[cid][t]
            if n1_sq > 0.0 and dots:
                n1 = math.sqrt(n1_sq)
                for cid, dot in dots.items():
                    n2_sq = cluster_sq_norms.get(cid, 0.0)
                    if n2_sq <= 0.0:
                        continue
                    sim = dot / (n1 * math.sqrt(n2_sq))
                    threshold = 0.26 if mach in cluster_machines[cid] else 0.48
                    if sim >= threshold and sim > best_sim:
                        best_sim = sim
                        best_cid = cid

        if best_cid:
            assignments[uid] = best_cid
            _add_tokens_to_cluster(best_cid, toks)
            cluster_machines[best_cid].add(mach)
        else:
            # Group cleanly by (machine, domain) or strong topic prefix
            title = title_cache[uid][0]
            cleaned_title = re.sub(r"^(?:[\[\【][^\]\】]{1,24}[\]\】]\s*)+", "", title).strip()
            dom = _classify_domain(cleaned_title + " " + str(s.get("summary") or "") + " " + str(s.get("last_message") or "")[:200], str(s.get("tool") or ""), domains)
            # Check if title has a clear prefix before `·` or `:` (like "🧠 MindMesh · ...")
            prefix = re.split(r"[·:：|/—–-]", cleaned_title)[0].strip()
            prefix = re.sub(r"^[^\w\u4e00-\u9fff]+", "", prefix).strip()
            if (
                2 <= len(prefix) <= 18
                and prefix.lower() not in _STOPWORDS
                and not is_trivial_text(prefix)
                and not re.fullmatch(r"[a-z]{1,4}", prefix.lower())
            ):
                label = prefix
                cid = _slugify(f"{mach}-{label}") if mach else _slugify(label)
            else:
                label = f"{mach} · {dom['title'].split('与')[0]}" if mach else f"{dom['title'].split('与')[0]} · 综合会话"
                cid = _slugify(f"{mach}-{dom['id']}-general")
                pinned_domains[cid] = dom["id"]
            assignments[uid] = cid
            cluster_labels.setdefault(cid, label)
            _add_tokens_to_cluster(cid, toks)
            cluster_machines[cid].add(mach)

    # Consolidate tiny clusters per-machine while protecting the top 8 clusters OF EACH MACHINE
    members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for uid, cid in assignments.items():
        members[cid].append(by_uid[uid])

    if len(members) > 26:
        protected: set[str] = {"clu-chitchat-noise"}
        by_mach_clu: dict[str, list[tuple[str, list[dict[str, Any]]]]] = defaultdict(list)
        for cid, sess_list in members.items():
            dom_mach = Counter(str(x.get("machine_id") or "") for x in sess_list).most_common(1)[0][0]
            by_mach_clu[dom_mach].append((cid, sess_list))
        for mach_list in by_mach_clu.values():
            mach_list.sort(key=lambda kv: (len(kv[1]), max(x["updated_at"] for x in kv[1])), reverse=True)
            for cid, sess_list in mach_list[:8]:
                if len(sess_list) >= 3:
                    protected.add(cid)
        ranked = sorted(members.items(), key=lambda kv: (len(kv[1]), max(x["updated_at"] for x in kv[1])), reverse=True)
        for cid, _ in ranked[:20]:
            protected.add(cid)

        for cid, sess_list in ranked:
            if cid in protected:
                continue
            tools_here = {x["tool"] for x in sess_list}
            if (len(tools_here) >= 2 and len(sess_list) >= 3) or any(overrides.get(x["uid"], {}).get("pinned") for x in sess_list):
                continue
            # Bucket each session into its OWN machine + domain catch-all so filtering by machine is 100% faithful!
            for x in sess_list:
                x_mach = str(x.get("machine_id") or "")
                x_blob = title_cache[x["uid"]][0] + " " + str(x.get("summary") or "")[:120]
                dom = _classify_domain(x_blob, x["tool"], domains)
                bucket_label = f"{x_mach} · {dom['title']}" if x_mach else f"{dom['title']} · 归档"
                bucket_id = _slugify(f"{x_mach}-{dom['id']}-bucket")
                cluster_labels.setdefault(bucket_id, bucket_label)
                pinned_domains[bucket_id] = dom["id"]
                assignments[x["uid"]] = bucket_id

    # Level-2 semantic split for any remaining oversized catch-all buckets (>= 42 sessions)
    _split_oversized_catchalls(assignments, cluster_labels, pinned_domains, by_uid, doc_tokens, idf)

    # Re-aggregate final clusters
    final_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for uid, cid in assignments.items():
        final_members[cid].append(by_uid[uid])

    clusters: list[TopicCluster] = []
    relay_edges: list[GraphEdge] = []
    cluster_by_id: dict[str, TopicCluster] = {}

    for cid, sess_list in sorted(
        final_members.items(),
        key=lambda kv: max((x.get("updated_at") or 0.0) for x in kv[1]),
        reverse=True,
    ):
        sess_list.sort(key=lambda x: x.get("updated_at") or 0.0, reverse=True)
        label = cluster_labels.get(cid, cid.removeprefix("clu-"))
        blob = label + " " + " ".join(
            smart_display_title(x) + " " + str(x.get("cwd") or "") + " " + str(x.get("summary") or "")[:120]
            for x in sess_list[:10]
        )
        dom_by_id = {d["id"]: d for d in domains}
        if cid in pinned_domains and pinned_domains[cid] in dom_by_id:
            dom = dom_by_id[pinned_domains[cid]]
        else:
            dom = _classify_domain(blob, sess_list[0]["tool"], domains)

        statuses = [overrides.get(x["uid"], {}).get("status") or x.get("status") or "done" for x in sess_list]
        if "action" in statuses:
            c_status = "action"
        elif "doing" in statuses:
            c_status = "doing"
        elif "ready" in statuses:
            c_status = "ready"
        elif all(st == "paused" for st in statuses):
            c_status = "paused"
        else:
            c_status = "done"

        tools_present = sorted({str(x["tool"]) for x in sess_list})
        machines_present = sorted({str(x["machine_id"]) for x in sess_list})
        latest = sess_list[0]
        latest_summary = (latest.get("summary") or latest.get("last_message") or smart_display_title(latest))[:220]
        updated_at = max((x.get("updated_at") or 0.0) for x in sess_list)
        created_at = min((x.get("created_at") or x.get("updated_at") or updated_at) for x in sess_list)

        tc = TopicCluster(
            cluster_id=cid,
            domain_id=dom["id"],
            domain_title=dom["title"],
            domain_color=dom["color"],
            domain_side=dom["side"],
            title=label,
            summary=latest_summary,
            status=c_status,  # type: ignore[arg-type]
            updated_at=updated_at,
            session_count=len(sess_list),
            meta={
                "tools": tools_present,
                "machines": machines_present,
                "created_at": created_at,
                "next_step": f"最新进展：{smart_display_title(latest)}",
                "sample_cwd": next((x["cwd"] for x in sess_list if x.get("cwd")), ""),
            },
        )
        _optional_llm_enrich(tc, sess_list, cfg, store)
        clusters.append(tc)
        cluster_by_id[cid] = tc

        # Detect intra-cluster Cross-AI / Cross-Machine relay transitions
        chrono = sorted(sess_list, key=lambda x: x.get("updated_at") or 0.0)
        added_here = 0
        for i in range(len(chrono) - 1, 0, -1):
            if added_here >= 2:
                break
            dst = chrono[i]
            # Look back up to 5 predecessors for a distinct tool or machine
            for j in range(i - 1, max(-1, i - 6), -1):
                src = chrono[j]
                if src["tool"] != dst["tool"] or src["machine_id"] != dst["machine_id"]:
                    kind_txt = (
                        f"跨机接力 · {src['machine_id']} → {dst['machine_id']}"
                        if src["machine_id"] != dst["machine_id"]
                        else f"跨 AI 接力 · {src['tool']} → {dst['tool']}"
                    )
                    relay_edges.append(
                        GraphEdge(
                            src_uid=src["uid"],
                            dst_uid=dst["uid"],
                            kind="relay",
                            weight=0.95 if src["machine_id"] != dst["machine_id"] else 0.85,
                            label=kind_txt,
                            meta={
                                "srcCluster": cid,
                                "dstCluster": cid,
                                "ts": dst.get("updated_at") or time.time(),
                            },
                        )
                    )
                    added_here += 1
                    break

    # Cross-cluster Obsidian twin-links (shared concepts + cross-AI / cross-machine relays)
    cluster_reps: list[tuple[str, dict[str, Any], Counter[str], float]] = []
    for cid, sess_list in final_members.items():
        if cid == "clu-chitchat-noise":
            continue
        bag: Counter[str] = Counter()
        for s in sess_list[:18]:
            bag.update(doc_tokens[s["uid"]])
        norm = math.sqrt(sum((v * v) * idf_sq.get(t, 1.0) for t, v in bag.items()))
        cluster_reps.append((cid, sess_list[0], bag, norm))

    cross_candidates: list[tuple[float, GraphEdge]] = []
    for idx_a in range(len(cluster_reps)):
        cid_a, rep_a, bag_a, norm_a = cluster_reps[idx_a]
        if norm_a <= 0.0:
            continue
        for idx_b in range(idx_a + 1, len(cluster_reps)):
            cid_b, rep_b, bag_b, norm_b = cluster_reps[idx_b]
            if norm_b <= 0.0:
                continue
            small, big = (bag_a, bag_b) if len(bag_a) <= len(bag_b) else (bag_b, bag_a)
            dot = 0.0
            for t, va in small.items():
                vb = big.get(t)
                if vb:
                    dot += va * vb * idf_sq.get(t, 1.0)
            sim = dot / (norm_a * norm_b)
            if sim < 0.14:
                continue
            shared = sorted(
                (
                    t for t in (set(bag_a) & set(bag_b))
                    if 2 <= len(t) <= 16
                    and t not in _STOPWORDS
                    and "_" not in t
                    and not re.search(r"[0-9a-f]{6,}", t)
                    and not re.fullmatch(r"[a-z0-9-]{1,4}", t)
                ),
                key=lambda t: (1.4 if any("\u4e00" <= c <= "\u9fff" for c in t) else 1.0) * min(bag_a[t], bag_b[t]) * (idf.get(t, 1.0) ** 2),
                reverse=True,
            )[:2]
            if not shared and sim < 0.24:
                continue
            older, newer = (rep_a, rep_b) if rep_a["updated_at"] <= rep_b["updated_at"] else (rep_b, rep_a)
            c_old, c_new = (cid_a, cid_b) if older is rep_a else (cid_b, cid_a)
            cross_mach = older["machine_id"] != newer["machine_id"]
            cross_tool = older["tool"] != newer["tool"]
            topic_hint = " / ".join(shared)
            if cross_mach:
                btype = "relay"
                lbl = f"跨机接力 · {older['machine_id']} → {newer['machine_id']}" + (f" ({topic_hint})" if topic_hint else "")
            elif cross_tool:
                btype = "relay"
                lbl = f"跨 AI 接力 · {older['tool']} → {newer['tool']}" + (f" ({topic_hint})" if topic_hint else "")
            else:
                btype = "concept"
                lbl = f"双链 · {topic_hint}" if topic_hint else "语义双链"
            cross_candidates.append(
                (
                    sim + (0.04 if cross_mach else 0.02 if cross_tool else 0.0),
                    GraphEdge(
                        src_uid=older["uid"],
                        dst_uid=newer["uid"],
                        kind="relay",
                        weight=round(sim, 3),
                        label=lbl,
                        meta={
                            "srcCluster": c_old,
                            "dstCluster": c_new,
                            "bridgeType": btype,
                            "sharedTerms": shared,
                            "ts": newer.get("updated_at") or time.time(),
                        },
                    ),
                )
            )

    cross_candidates.sort(key=lambda pair: pair[0], reverse=True)
    # Keep up to 28 distinct cross-cluster Obsidian twin-links (max 3 per cluster to stay airy & crisp)
    seen_relay: set[str] = set()
    seen_cluster_pairs: set[tuple[str, str]] = set()
    cluster_deg: Counter[str] = Counter()
    final_relays: list[GraphEdge] = []
    for _, edge in cross_candidates:
        c1 = str(edge.meta.get("srcCluster") or "")
        c2 = str(edge.meta.get("dstCluster") or "")
        pair = (c1, c2)
        if pair in seen_cluster_pairs or (c2, c1) in seen_cluster_pairs or edge.edge_id in seen_relay:
            continue
        if cluster_deg[c1] >= 3 or cluster_deg[c2] >= 3:
            continue
        seen_cluster_pairs.add(pair)
        seen_relay.add(edge.edge_id)
        cluster_deg[c1] += 1
        cluster_deg[c2] += 1
        final_relays.append(edge)
        if len(final_relays) >= 28:
            break

    for e in sorted(relay_edges, key=lambda x: (x.weight, x.meta.get("ts", 0)), reverse=True):
        if e.edge_id in seen_relay:
            continue
        seen_relay.add(e.edge_id)
        final_relays.append(e)
        if len(final_relays) >= 56:
            break

    store.replace_clusters_and_relay_edges(clusters, final_relays, assignments)
    return clusters, final_relays, assignments


def _fmt_ts(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def estimate_session_effort_minutes(row: dict[str, Any]) -> float:
    """Estimate active minutes spent in a session from real duration, steps, and tokens."""
    created = float(row.get("created_at") or 0.0)
    updated = float(row.get("updated_at") or created)
    span_min = max(0.0, (updated - created) / 60.0) if (created > 0 and updated >= created) else 0.0
    steps = max(0, int(row.get("step_count") or 0))
    tokens = max(0, int(row.get("tokens_used") or 0))

    step_min = min(200.0, steps * 0.35) if steps > 0 else 0.0
    tok_min = min(180.0, math.log1p(tokens / 25_000.0) * 8.0) if tokens > 0 else 0.0
    work_min = max(step_min, tok_min)

    if span_min >= 0.5:
        if work_min > 0.0:
            upper = max(12.0, work_min * 1.6)
            est = min(span_min, upper) if span_min > work_min else max(span_min, work_min * 0.65)
        else:
            est = min(span_min, 45.0)
    else:
        est = max(3.0, min(120.0, work_min)) if work_min > 0 else 3.0

    return round(max(1.5, min(240.0, est)), 1)


def build_graph_payload(
    store: Any,
    config: AppConfig | None = None,
    *,
    privacy: bool = False,
    include_noise: bool = False,
    mode: str = "live",
) -> dict[str, Any]:
    """Assemble the complete hierarchical XMind graph + machines + relayEdges + inbox JSON."""
    cfg = config or AppConfig()
    domains = _load_domains(cfg.data_dir)
    domain_order = {d["id"]: i for i, d in enumerate(domains)}

    machines_raw = store.list_machines()
    now = time.time()
    machines: list[dict[str, Any]] = []
    for m in machines_raw:
        last_seen = float(m.get("last_seen") or 0.0)
        age = now - last_seen
        live_status = "online" if age <= 90 else ("stale" if age <= 600 else "offline")
        machines.append({
            "machine_id": m["machine_id"],
            "hostname": m["machine_id"] if privacy else (m.get("hostname") or m["machine_id"]),
            "os_name": "" if privacy else (m.get("os_name") or ""),
            "status": live_status if m["machine_id"] != cfg.node_id else "online",
            "active_tools": m.get("active_tools") or [],
            "session_count": int(m.get("session_count") or 0),
            "last_seen": last_seen,
        })

    sessions = store.list_sessions()
    clusters = store.list_clusters()
    edges = store.list_edges()
    overrides = store.list_user_overrides()
    llm_cache = store.list_llm_cache() if hasattr(store, "list_llm_cache") else {}
    dispatches = store.list_dispatches()[:60]
    ai_summarized_count = 0

    # Index sessions, skip soft-deleted, and hide hollow/chit-chat noise by default
    sess_by_uid: dict[str, dict[str, Any]] = {}
    noise_uids: set[str] = set()
    hidden_noise_count = 0
    for s in sessions:
        ov = overrides.get(s["uid"])
        if ov and ov.get("deleted"):
            continue
        noisy = is_noise_session(s, ov)
        if noisy:
            noise_uids.add(s["uid"])
            if not include_noise:
                hidden_noise_count += 1
                continue
        sess_by_uid[s["uid"]] = s

    # Parent-child map for subagent nesting inside the same cluster
    children_map: dict[str, list[str]] = defaultdict(list)
    nested_uids: set[str] = set()
    for e in edges:
        if e["kind"] in ("spawn", "parent"):
            src, dst = e["src_uid"], e["dst_uid"]
            if src in sess_by_uid and dst in sess_by_uid and src != dst:
                if sess_by_uid[src].get("cluster_id") == sess_by_uid[dst].get("cluster_id"):
                    if dst not in nested_uids:
                        children_map[src].append(dst)
                        nested_uids.add(dst)

    def make_session_node(uid: str, depth: int = 0) -> dict[str, Any]:
        s = sess_by_uid[uid]
        ov = overrides.get(uid) or {}
        raw_path = ov.get("path") or s.get("cwd") or ""
        anon_path = SecretScrubber.anonymize_path(raw_path) if raw_path else ""
        chash = str(s.get("content_hash") or uid)
        ai_hit = llm_cache.get(f"sess:{chash}") or {}
        ai_summarized = bool(ai_hit.get("title"))
        if ai_summarized:
            nonlocal ai_summarized_count
            ai_summarized_count += 1
        if ov.get("title") or ai_summarized:
            smart_title, rescued_from = "", ""
        else:
            smart_title, rescued_from = smart_display_title_info(s)
        title = ov.get("title") or ai_hit.get("title") or smart_title
        summary = strip_system_tags(ai_hit.get("summary") or s.get("last_message") or s.get("summary") or "")
        first_prompt = strip_system_tags(s.get("first_prompt") or "")
        last_msg = strip_system_tags(s.get("last_message") or "")
        if privacy:
            raw_path = anon_path
            title = f"会话 · {s.get('tool', 'ai')}"
            rescued_from = ""
            summary = ""
            first_prompt = ""
            last_msg = ""

        sub_children = []
        if depth < 3:
            for c_uid in sorted(children_map.get(uid, []), key=lambda x: sess_by_uid[x].get("updated_at") or 0.0, reverse=True):
                sub_children.append(make_session_node(c_uid, depth + 1))

        return {
            "id": uid,
            "nodeType": "subagent" if depth > 0 else "session",
            "title": title,
            "status": ov.get("status") or s.get("status") or "done",
            "tool": s.get("tool") or "manual",
            "machine": s.get("machine_id") or cfg.node_id,
            "model": s.get("model") or "",
            "tokensUsed": int(s.get("tokens_used") or 0),
            "stepCount": int(s.get("step_count") or 0),
            "effortMin": estimate_session_effort_minutes(s),
            "tag": f"{s.get('tool', '').upper()} · {s.get('machine_id', '')}",
            "summary": summary[:280],
            "firstPrompt": first_prompt[:260],
            "lastMessage": last_msg[:320],
            "next": "" if privacy else (ov.get("next_step") or ai_hit.get("next_step") or ""),
            "owner": f"{s.get('machine_id', '')} / {s.get('tool', '')}" if privacy else (ov.get("owner") or f"{s.get('machine_id', '')} / {s.get('tool', '')}"),
            "path": raw_path,
            "anonPath": anon_path,
            "gitBranch": "" if privacy else (s.get("git_branch") or ""),
            "memo": "" if privacy else (ov.get("memo") or ""),
            "rescuedFrom": rescued_from,
            "aiSummarized": ai_summarized,
            "aiModel": str(ai_hit.get("_model") or "") if ai_summarized else "",
            "noise": uid in noise_uids,
            "pinned": bool(ov.get("pinned")),
            "createdAt": float(s.get("created_at") or s.get("updated_at") or 0.0),
            "updatedAt": float(s.get("updated_at") or s.get("created_at") or 0.0),
            "userCreated": s.get("tool") == "manual",
            "children": sub_children,
        }

    # Group sessions by cluster
    by_cluster: dict[str, list[str]] = defaultdict(list)
    for uid, s in sess_by_uid.items():
        if uid not in nested_uids:
            by_cluster[s.get("cluster_id") or "clu-unclustered"].append(uid)

    # Assemble domains -> clusters -> sessions
    dom_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in clusters:
        cid = c["cluster_id"]
        c_ov = overrides.get(cid) or {}
        if c_ov.get("deleted"):
            continue
        top_uids = sorted(
            by_cluster.get(cid, []),
            key=lambda x: (1 if overrides.get(x, {}).get("pinned") else 0, sess_by_uid[x].get("updated_at") or 0.0),
            reverse=True,
        )
        session_nodes = [make_session_node(u, 0) for u in top_uids]
        if not session_nodes:
            continue
        meta = c.get("meta") or {}
        c_path = c_ov.get("path") or meta.get("sample_cwd") or ""
        c_anon = SecretScrubber.anonymize_path(c_path) if c_path else ""
        c_tools = sorted({n["tool"] for n in session_nodes})
        c_machines = sorted({n["machine"] for n in session_nodes})
        total_in_cluster = sum(1 + _count_desc(n) for n in session_nodes)
        c_effort_min, c_tokens, c_steps, c_days = _agg_desc_metrics(session_nodes)

        c_ai = llm_cache.get(f"clu:{cid}") or {}
        c_ai_done = bool(c_ai.get("title"))
        dom_id = c.get("domain_id") or domains[-1]["id"]
        dom_buckets[dom_id].append({
            "id": cid,
            "nodeType": "cluster",
            "title": c_ov.get("title") or c_ai.get("title") or c.get("title") or cid,
            "status": c_ov.get("status") or c.get("status") or "doing",
            "tag": f"{len(c_machines)} 机 · {len(c_tools)} AI · {total_in_cluster} 会话",
            "summary": "" if privacy else (c_ai.get("summary") or c.get("summary") or ""),
            "next": "" if privacy else (c_ov.get("next_step") or c_ai.get("next_step") or meta.get("next_step") or ""),
            "owner": " / ".join(c_machines) if privacy else (c_ov.get("owner") or " / ".join(c_machines)),
            "path": c_anon if privacy else c_path,
            "anonPath": c_anon,
            "memo": "" if privacy else (c_ov.get("memo") or ""),
            "aiSummarized": c_ai_done,
            "aiModel": str(c_ai.get("_model") or "") if c_ai_done else "",
            "pinned": bool(c_ov.get("pinned")),
            "machines": c_machines,
            "tools": c_tools,
            "sessionCount": total_in_cluster,
            "effortMin": round(c_effort_min, 1),
            "totalTokens": c_tokens,
            "totalSteps": c_steps,
            "activeDays": len(c_days),
            "createdAt": float(meta.get("created_at") or c.get("updated_at") or 0.0),
            "updatedAt": float(c.get("updated_at") or 0.0),
            "children": session_nodes,
        })

    domain_nodes: list[dict[str, Any]] = []
    for dom in sorted(domains, key=lambda d: domain_order.get(d["id"], 99)):
        kids = dom_buckets.get(dom["id"], [])
        if not kids:
            continue
        domain_nodes.append({
            "id": dom["id"],
            "nodeType": "domain",
            "title": dom["title"],
            "color": dom["color"],
            "side": dom["side"],
            "children": kids,
        })

    # Relay edges payload
    relay_payload = []
    for e in edges:
        if e["kind"] != "relay":
            continue
        if e["src_uid"] not in sess_by_uid or e["dst_uid"] not in sess_by_uid:
            continue
        em = e.get("meta") or {}
        relay_payload.append({
            "id": e["edge_id"],
            "src": e["src_uid"],
            "dst": e["dst_uid"],
            "srcCluster": em.get("srcCluster") or sess_by_uid[e["src_uid"]].get("cluster_id") or "",
            "dstCluster": em.get("dstCluster") or sess_by_uid[e["dst_uid"]].get("cluster_id") or "",
            "bridgeType": em.get("bridgeType") or "relay",
            "label": e.get("label") or "跨 AI 接力",
            "ts": float(em.get("ts") or sess_by_uid[e["dst_uid"]].get("updated_at") or 0.0),
            "weight": float(e.get("weight") or 1.0),
        })

    timestamps = [float(s.get("updated_at") or 0.0) for s in sess_by_uid.values() if float(s.get("updated_at") or 0.0) > 0]
    min_ts = min(timestamps) if timestamps else now - 86400
    max_ts = max(timestamps) if timestamps else now

    inbox_payload = [] if privacy else [
        {
            "id": d["id"],
            "ts": _fmt_ts(float(d.get("created_at") or 0.0)),
            "updatedAt": _fmt_ts(float(d.get("updated_at") or 0.0)),
            "nodeId": d.get("node_id") or "",
            "nodeTitle": d.get("node_title") or "全局指令",
            "targetMachine": d.get("target_machine") or cfg.node_id,
            "targetTool": d.get("target_tool") or "antigravity",
            "instruction": d.get("instruction") or "",
            "batonMd": d.get("baton_md") or "",
            "status": d.get("status") or "pending",
            "reply": d.get("reply") or "",
        }
        for d in dispatches
    ]

    as_of = datetime.now().strftime("%Y-%m-%d %H:%M")
    return {
        "ok": True,
        "mode": mode,
        "demo": bool(cfg.demo_mode),
        "mtime": store.get_state_mtime(),
        "updatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "appName": cfg.app_name,
        "privacy": privacy,
        "includeNoise": include_noise,
        "stats": {
            "totalSessions": len(sess_by_uid),
            "visibleSessions": len(sess_by_uid),
            "hiddenNoiseCount": hidden_noise_count,
            "noiseCount": len(noise_uids),
            "aiSummarizedCount": ai_summarized_count,
            "machineCount": max(1, len(machines)),
            "clusterCount": sum(len(d["children"]) for d in domain_nodes),
            "relayEdgeCount": len(relay_payload),
            "minTs": min_ts,
            "maxTs": max_ts,
        },
        "machines": machines,
        "root": {
            "id": "root",
            "nodeType": "root",
            "title": f"{cfg.app_name} · 多机 AI 活脑图",
            "subtitle": "多机联邦 · 多引擎聚簇 · 一键上下文接力",
            "asOf": as_of,
            "children": domain_nodes,
        },
        "relayEdges": relay_payload,
        "inbox": inbox_payload,
    }


def _count_desc(node: dict[str, Any]) -> int:
    kids = node.get("children") or []
    return sum(1 + _count_desc(k) for k in kids)


def _agg_desc_metrics(nodes: list[dict[str, Any]]) -> tuple[float, int, int, set[str]]:
    effort = 0.0
    tokens = 0
    steps = 0
    days: set[str] = set()

    def walk(n: dict[str, Any]) -> None:
        nonlocal effort, tokens, steps
        effort += float(n.get("effortMin") or 0.0)
        tokens += int(n.get("tokensUsed") or 0)
        steps += int(n.get("stepCount") or 0)
        ts = float(n.get("updatedAt") or 0.0)
        if ts > 0:
            days.add(datetime.fromtimestamp(ts).strftime("%Y-%m-%d"))
        for k in n.get("children") or []:
            walk(k)

    for node in nodes:
        walk(node)
    return effort, tokens, steps, days
