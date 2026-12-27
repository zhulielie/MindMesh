"""Fictional, zero-PII multi-machine demo dataset & transcript generator.

Run `python mindmesh.py --demo` (or `python -m relayatlas demo --open`) to explore
a complete 3-machine, 6-AI-tool force-directed Star Graph, XMind mindmap,
Timeline Replay, Cross-AI Context Baton, and Markdown transcript viewer in 1 second —
with zero local host scanning and zero API keys required.
"""

from __future__ import annotations

import time
from typing import Any

from .clustering import run_clustering
from .config import AppConfig
from .models import GraphEdge, MachineNode, SessionRecord
from .storage import AtlasStore


def seed_demo_store(store: AtlasStore, config: AppConfig | None = None) -> dict[str, Any]:
    """Populate `store` with a rich fictional 3-machine / 6-AI engineering universe."""
    now = time.time()
    cfg = config or AppConfig()

    machines = [
        MachineNode(
            "workstation-a",
            hostname="workstation-a",
            os_name="Windows 11",
            status="online",
            active_tools=["antigravity", "codex", "claude", "opencode"],
            session_count=16,
            last_seen=now - 6,
        ),
        MachineNode(
            "laptop-b",
            hostname="laptop-b",
            os_name="macOS 15",
            status="online",
            active_tools=["claude", "codex", "cursor", "grok"],
            session_count=12,
            last_seen=now - 12,
        ),
        MachineNode(
            "dev-server",
            hostname="dev-server",
            os_name="Ubuntu 24.04",
            status="online",
            active_tools=["opencode", "workbuddy", "codex"],
            session_count=11,
            last_seen=now - 19,
        ),
    ]
    for m in machines:
        store.upsert_machine(m)

    # (cluster_cwd, project_tag, sessions: list of (machine, tool, id, title, summary, hours_ago, dur_min, steps, tokens, status))
    specs: list[tuple[str, str, list[tuple[str, str, str, str, str, float, float, int, int, str]]]] = [
        ("~/workspace/mindmesh-core", "mindmesh", [
            ("workstation-a", "antigravity", "mm-1", "设计 Obsidian 级力导向星空图谱架构", "完成 Barnes-Hut 四叉树斥力与 16:9 宽屏弹簧均衡方案，实测 400 节点稳态 60fps。", 0.08, 95, 180, 12_400_000, "doing"),
            ("workstation-a", "codex", "mm-2", "实现 HMAC-SHA256 联邦探针与防重放校验", "补齐 method+path+nonce 签名绑定、5 分钟时间窗和只读 SQLite 快照兜底，单测全绿。", 0.6, 72, 96, 8_600_000, "done"),
            ("laptop-b", "claude", "mm-3", "打磨跨 AI 上下文接力棒 Markdown 编译器", "支持多节点篮子合并、敏感路径脱敏与跨终端一键续接指令生成。", 2.8, 58, 84, 5_100_000, "done"),
            ("dev-server", "opencode", "mm-4", "接入增量批处理摘要缓存与回退策略", "按 content_hash 永久缓存单条会话与项目簇摘要，零重复调用并支持纯离线降级。", 6.2, 45, 62, 4_200_000, "done"),
            ("workstation-a", "antigravity", "mm-5", "排查超大 JSONL 日志内存溢出问题", "改为头 32KB + 尾 64KB 限界读取，10GB+ 日志目录扫描从卡死降至 0.4 秒。", 18.0, 66, 112, 6_800_000, "done"),
            ("laptop-b", "grok", "mm-6", "梳理多机 AI 会话图谱开源核心架构", "对比现有只读日志列表与单工具画布，锁定跨机联邦 + 语义聚簇 + 上下文接力核心体验。", 48.0, 40, 28, 1_800_000, "done"),
            ("dev-server", "codex", "mm-7", "验证三机局域网探针并发增量同步", "优化 200 条分片推送与尾片聚簇，三台设备并发同步零超时。", 11.5, 42, 55, 3_900_000, "done"),
        ]),
        ("~/workspace/webgl-physics-engine", "webgl-physics", [
            ("workstation-a", "antigravity", "wp-1", "实现 WebGL2 刚体碰撞检测与 BVH 宽相裁剪", "将 2,000 个动态刚体的宽相碰撞耗时从 14.2ms 压至 2.1ms，稳定 60fps。", 0.35, 88, 165, 10_200_000, "doing"),
            ("laptop-b", "claude", "wp-2", "排查顺序冲量求解器堆叠抖动问题", "引入 Baumgarte 位置修正与 Warm-Starting 缓存，12 层方块塔静止零抖动。", 4.1, 64, 92, 6_100_000, "done"),
            ("dev-server", "codex", "wp-3", "移植窄相 SAT 碰撞算法至 WASM SIMD", "利用 f32x4 批量计算分离轴投影，单帧碰撞求解吞吐提升 2.8 倍。", 15.5, 76, 118, 7_400_000, "done"),
            ("laptop-b", "cursor", "wp-4", "补齐 Canvas 调试线框与接触法线可视化", "增加碰撞点、AABB 包围盒与速度矢量开关，定位穿透问题效率翻倍。", 34.0, 44, 58, 3_200_000, "done"),
            ("workstation-a", "codex", "wp-5", "编写确定性固定时间步长回归基准套件", "校验跨浏览器 1,000 帧物理回放状态哈希 100% 一致。", 62.0, 48, 64, 3_800_000, "done"),
        ]),
        ("~/workspace/rust-cli-refactor", "rust-cli", [
            ("dev-server", "codex", "rc-1", "重构 Rust 日志流式解析器为零拷贝字节切片", "消除热路径 UTF-8 String 重复分配，4GB 日志扫描内存峰值从 1.9GB 降至 28MB。", 1.5, 104, 174, 13_600_000, "doing"),
            ("workstation-a", "claude", "rc-2", "拆分异步任务管道与优雅背压退出机制", "使用 tokio 有界通道配合 CancellationToken，Ctrl-C 退出零丢行、零死锁。", 9.4, 70, 98, 6_500_000, "done"),
            ("dev-server", "opencode", "rc-3", "打通 Windows/Linux/macOS 三平台交叉编译 CI", "产物体积经 LTO + strip 压缩至 3.8MB，附带 SHA-256 校验清单。", 26.0, 52, 66, 4_100_000, "done"),
            ("laptop-b", "codex", "rc-4", "优化命令行子命令报错文案与彩色诊断提示", "接入 miette 风格源码高亮片段，配置语法错误可直指行列号。", 54.0, 38, 46, 2_700_000, "done"),
        ]),
        ("~/workspace/sql-query-optimizer", "sql-optimizer", [
            ("dev-server", "opencode", "sq-1", "实现基于代价模型的 SQLite 多表连接重排器", "引入选择率直方图估算，4 表关联查询执行时间从 820ms 降至 19ms。", 3.4, 96, 152, 11_400_000, "doing"),
            ("workstation-a", "codex", "sq-2", "构建 B-Tree 复合索引推荐与冗余索引诊断器", "分析慢查询 AST 的 WHERE/ORDER BY 列序，自动输出最优联合索引建议。", 14.0, 68, 94, 6_300_000, "done"),
            ("laptop-b", "claude", "sq-3", "对比 SQLite FTS5 BM25 与前缀倒排索引延迟", "中英文混合检索 Top-20 命中耗时稳定在 6ms 内，索引膨胀率控制在 18%。", 36.0, 50, 62, 4_000_000, "done"),
            ("dev-server", "workbuddy", "sq-4", "生成 TPC-H 轻量合成压测数据集与回归报表", "支持一键对比优化前后 EXPLAIN QUERY PLAN 与 P95 延迟曲线。", 74.0, 42, 48, 2_900_000, "done"),
        ]),
        ("~/workspace/design-system-tokens", "design-tokens", [
            ("laptop-b", "antigravity", "ds-1", "统一暖白纸与深空星图双套语义 Design Tokens", "完成 42 个色彩/间距/圆角变量收敛与 WCAG AA 对比度自动校验。", 1.1, 62, 102, 6_100_000, "done"),
            ("workstation-a", "claude", "ds-2", "优化画布悬停驻留延迟与平滑聚焦动画", "加入 280ms 驻留防误触与缓动焦点渐隐，消除快速划过画布时的闪烁感。", 0.25, 42, 68, 4_100_000, "done"),
            ("laptop-b", "codex", "ds-3", "修复 390px 窄屏抽屉与底部时间轴适配", "验证 390x844、1360x900 与 1920x1080 三视口 0px 横向溢出。", 22.0, 38, 48, 2_900_000, "done"),
            ("workstation-a", "workbuddy", "ds-4", "补齐全站键盘快捷键与无障碍焦点环", "支持 `/` 搜索、`1/2/3` 视图切换、`F` 自适应全屏与 `Esc` 关闭抽屉。", 7.8, 36, 52, 3_100_000, "ready"),
        ]),
        ("~/workspace/edge-auth-gateway", "auth-gateway", [
            ("workstation-a", "codex", "ea-1", "实现 PKCE OAuth 2.0 回调与短时令牌签发", "完成无密钥客户端 PKCE 校验、state 防 CSRF 与内存令牌轮换。", 2.1, 84, 134, 9_800_000, "doing"),
            ("laptop-b", "claude", "ea-2", "审计网关 Origin/CSRF 与 Cookie SameSite 边界", "阻断 sandbox iframe Origin: null 绕过并统一 HttpOnly + SameSite=Lax。", 8.5, 60, 88, 5_900_000, "done"),
            ("dev-server", "codex", "ea-3", "压测边缘鉴权中间件冷启动与签名验算开销", "P99 从 165ms 压至 21ms，HMAC 验签与 Nonce 防重放零误伤。", 31.0, 50, 66, 4_300_000, "done"),
            ("laptop-b", "codex", "ea-4", "编写安全合规单元测试与故障注入用例", "覆盖过期时间戳、重复 Nonce、路径穿越与跨机冒充 ACK 全部红线场景。", 46.0, 44, 58, 3_400_000, "done"),
        ]),
        ("~/workspace/realtime-collab-crdt", "collab-crdt", [
            ("laptop-b", "claude", "cr-1", "设计离线多端编辑 CRDT 状态向量增量同步", "基于紧凑状态向量只传缺失操作块，断网重连合并带宽节省 88%。", 5.2, 74, 110, 7_100_000, "doing"),
            ("workstation-a", "cursor", "cr-2", "修复富文本光标选区在并发插入下的偏移", "改用相对锚点追踪光标位置，多人同段输入零跳动。", 20.5, 56, 78, 4_800_000, "done"),
            ("dev-server", "workbuddy", "cr-3", "模拟高丢包弱网下的 WebSocket 背压重传实验", "验证 20% 随机丢包与乱序到达下的最终一致性收敛。", 66.0, 46, 54, 3_200_000, "ready"),
        ]),
        ("~/workspace/local-rag-workbench", "local-rag", [
            ("dev-server", "opencode", "rg-1", "搭建本地混合检索评测台（BM25 + HNSW）", "引入 RRF 融合排序，技术文档 Top-5 召回率从 72% 提升至 92%。", 10.2, 78, 108, 7_600_000, "done"),
            ("laptop-b", "grok", "rg-2", "整理长文档结构化分块与引用溯源最佳实践", "对比按标题层级分块与滑动窗口重叠率，沉淀评估基准与调参清单。", 58.0, 42, 32, 2_100_000, "done"),
            ("workstation-a", "workbuddy", "rg-3", "实现离线单文件 HTML 检索诊断报告导出", "高亮命中片段、得分拆解与误召回样本，支持浏览器零依赖打开。", 92.0, 40, 46, 2_500_000, "paused"),
        ]),
    ]

    records: list[SessionRecord] = []
    edges: list[GraphEdge] = []

    model_by_tool = {
        "codex": "gpt-5.4-codex",
        "claude": "claude-sonnet-4",
        "antigravity": "gemini-2.5-pro",
        "opencode": "deepseek-chat",
        "workbuddy": "deepseek-chat",
        "cursor": "claude-sonnet-4",
        "grok": "grok-3",
    }

    for cwd, tag, items in specs:
        for idx, (mach, tool, sid, title, summary, hrs_ago, dur_m, steps, toks, status) in enumerate(items):
            upd = now - hrs_ago * 3600.0
            cre = upd - dur_m * 60.0
            rec = SessionRecord(
                machine_id=mach,
                tool=tool,  # type: ignore[arg-type]
                source_id=sid,
                title=title,
                raw_title=title,
                summary=summary,
                first_prompt=title,
                last_message=summary,
                status=status,  # type: ignore[arg-type]
                cwd=cwd,
                git_branch="main" if idx % 2 == 0 else "feat/v2",
                model=model_by_tool.get(tool, "local-llm"),
                tokens_used=toks,
                step_count=steps,
                created_at=cre,
                updated_at=upd,
                tags=[tag, tool, mach],
            )
            records.append(rec)
            if idx == 1 and tag in ("mindmesh", "webgl-physics", "auth-gateway"):
                sub_rec = SessionRecord(
                    machine_id=mach,
                    tool=tool,
                    source_id=f"{sid}-sub",
                    title=f"{title[:12]} · 子代理回归核验",
                    raw_title=f"{title[:12]} · 子代理回归核验",
                    summary="独立子代理执行边界回归与安全自检，全部用例通过。",
                    first_prompt="运行边界回归与安全检查",
                    last_message="全部回归测试通过，零高危问题。",
                    status="done",
                    cwd=cwd,
                    parent_source_id=sid,
                    model=model_by_tool.get(tool, "local-llm"),
                    tokens_used=toks // 3,
                    step_count=max(12, steps // 3),
                    created_at=cre + 300,
                    updated_at=upd - 120,
                    tags=[tag, "subagent"],
                )
                records.append(sub_rec)
                edges.append(GraphEdge(src_uid=rec.uid, dst_uid=sub_rec.uid, kind="spawn", label="subagent"))

    store.upsert_sessions(records)
    store.upsert_edges(edges)
    clusters, relays, _ = run_clustering(store, cfg)
    return {
        "ok": True,
        "demo": True,
        "machines": len(machines),
        "sessions": len(records),
        "clusters": len(clusters),
        "relay_edges": len(relays),
    }


_DEMO_CODE_SNIPPETS: dict[str, tuple[str, str]] = {
    "mm": (
        "python",
        "def verify_probe_hmac(secret: str, method: str, path: str, ts: int, nonce: str, body: bytes) -> bool:\n"
        "    if abs(time.time() - ts) > 300:\n"
        "        return False\n"
        "    digest = hashlib.sha256(body).hexdigest()\n"
        "    payload = f'{method}\\n{path}\\n{ts}\\n{nonce}\\n{digest}'.encode()\n"
        "    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()\n"
        "    return hmac.compare_digest(expected, received_sig)",
    ),
    "wp": (
        "typescript",
        "export function stepRigidBodies(bodies: RigidBody[], dt: number): void {\n"
        "  const pairs = broadphaseBVH.queryPairs(bodies);\n"
        "  for (const [a, b] of pairs) {\n"
        "    const manifold = narrowphaseSAT(a, b);\n"
        "    if (manifold) solveSequentialImpulse(a, b, manifold, dt);\n"
        "  }\n"
        "}",
    ),
    "rc": (
        "rust",
        "pub fn parse_record<'a>(line: &'a [u8]) -> Option<LogFrame<'a>> {\n"
        "    let sep = memchr::memchr(b'\\t', line)?;\n"
        "    Some(LogFrame { ts: &line[..sep], payload: &line[sep + 1..] })\n"
        "}",
    ),
    "sq": (
        "sql",
        "CREATE INDEX IF NOT EXISTS idx_sessions_machine_updated\n"
        "  ON sessions(machine_id, updated_at DESC);\n"
        "EXPLAIN QUERY PLAN\n"
        "SELECT uid, title FROM sessions WHERE machine_id = 'workstation-a' ORDER BY updated_at DESC LIMIT 50;",
    ),
    "ds": (
        "css",
        ":root {\n"
        "  --paper: #F7F4EE;\n"
        "  --ink: #19283E;\n"
        "  --accent: #255BCE;\n"
        "  --border: #E3E3DF;\n"
        "}",
    ),
    "ea": (
        "python",
        "def check_origin(host: str, origin: str | None) -> bool:\n"
        "    if not origin:\n"
        "        return True\n"
        "    ohost = (urlparse(origin).hostname or '').lower()\n"
        "    return bool(ohost) and ohost == host",
    ),
    "cr": (
        "typescript",
        "export function computeMissingOps(remoteClock: StateVector, localLog: Op[]): Op[] {\n"
        "  return localLog.filter((op) => op.seq > (remoteClock.get(op.replica) ?? 0));\n"
        "}",
    ),
    "rg": (
        "python",
        "def rrf_fuse(bm25_ids: list[str], vec_ids: list[str], k: int = 60) -> list[str]:\n"
        "    scores: dict[str, float] = {}\n"
        "    for rank, doc_id in enumerate(bm25_ids, 1):\n"
        "        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)\n"
        "    for rank, doc_id in enumerate(vec_ids, 1):\n"
        "        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)\n"
        "    return sorted(scores, key=scores.__getitem__, reverse=True)",
    ),
}


def get_demo_transcript(session: dict[str, Any]) -> dict[str, Any]:
    """Build a crisp, 100% fictional multi-turn Markdown transcript for demo sessions."""
    uid = str(session.get("uid") or "")
    sid = str(session.get("source_id") or "")
    mach = str(session.get("machine_id") or "workstation-a")
    tool = str(session.get("tool") or "codex")
    title = str(session.get("title") or sid or "Demo Session")
    summary = str(session.get("summary") or session.get("last_message") or "已完成核心实现并通过验证。")
    cwd = str(session.get("cwd") or "~/workspace/demo")
    branch = str(session.get("git_branch") or "main")
    upd = float(session.get("updated_at") or time.time())
    cre = float(session.get("created_at") or (upd - 1800))

    prefix = sid.split("-", 1)[0]
    lang, code = _DEMO_CODE_SNIPPETS.get(prefix, _DEMO_CODE_SNIPPETS["mm"])

    turns = [
        {
            "role": "user",
            "text": (
                f"我们现在在 `{mach}` 的 `{cwd}`（分支 `{branch}`）推进：**{title}**。\n\n"
                "要求：\n"
                "- 严守零外部重依赖与最小改动面\n"
                "- 补齐边界条件和性能对比指标\n"
                "- 完成后给出一份可直接交接给下一台机器的验证清单"
            ),
            "tools": [],
            "ts": cre,
        },
        {
            "role": "assistant",
            "text": (
                f"已定位核心模块并复现瓶颈。以下是重构前后的关键指标对比：\n\n"
                "| 指标 | 优化前 | 优化后 | 说明 |\n"
                "| :--- | :--- | :--- | :--- |\n"
                "| 热路径延迟 | 142 ms | **12 ms** | 消除重复扫描与全量加载 |\n"
                "| 峰值内存 | 480 MB | **36 MB** | 限界流式读取 + 增量缓存 |\n"
                "| 回归测试 | 18 passed | **32 passed** | 覆盖并发与异常边界 |\n\n"
                f"核心改动片段如下：\n\n```{lang}\n{code}\n```"
            ),
            "tools": ["read_file", "edit_file", "run_tests"],
            "ts": cre + max(120.0, (upd - cre) * 0.42),
        },
        {
            "role": "user",
            "text": "很好，帮我再核查一遍安全和跨平台兼容边界，确认无误后总结给下一轮接力。",
            "tools": [],
            "ts": cre + max(240.0, (upd - cre) * 0.72),
        },
        {
            "role": "assistant",
            "text": (
                f"### 阶段交付结论\n\n"
                f"> {summary}\n\n"
                "- [x] 严格只读访问宿主数据，不触碰锁文件\n"
                "- [x] 敏感令牌与绝对路径在落库与外发前完成自动脱敏\n"
                "- [x] Windows / macOS / Linux 编码与路径分隔符兼容已通过\n\n"
                "如需在另一台机器继续扩展，可直接点击右侧抽屉的 **「编译跨 AI 接力棒」** 一键生成交接上下文。"
            ),
            "tools": ["pytest", "security_audit"],
            "ts": upd,
        },
    ]
    return {
        "ok": True,
        "uid": uid,
        "machine": mach,
        "tool": tool,
        "turns": turns,
        "totalTurns": len(turns),
        "truncated": False,
        "cached": False,
        "demo": True,
    }
