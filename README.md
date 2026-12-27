<p align="center">
  <img src="docs/banner.png" alt="MindMesh — 多机 AI 会话活脑图与跨 AI 上下文接力中枢" width="100%">
</p>

<h1 align="center">MindMesh</h1>

<p align="center">
  <strong>零依赖、本地优先的多机 AI 会话活脑图、力导向星图与跨 AI 上下文接力中枢。</strong><br>
  自动把分散在多台电脑与多种 AI 编程工具里的对话历史聚合成一张可搜索、可回放、可一键传棒的交互图谱。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/%E8%BF%90%E8%A1%8C%E6%97%B6%E4%BE%9D%E8%B5%96-0%20(%E7%BA%AF%E6%A0%87%E5%87%86%E5%BA%93)-166534" alt="Zero Runtime Dependencies">
  <img src="https://img.shields.io/badge/%E5%AE%BF%E4%B8%BB%E6%95%B0%E6%8D%AE%E5%BA%93-%E4%B8%A5%E6%A0%BC%E5%8F%AA%E8%AF%BB-D97706" alt="Strict Read-Only">
  <img src="https://img.shields.io/badge/%E6%9C%AC%E5%9C%B0%E4%BC%98%E5%85%88-100%25-0D9488" alt="Local-First">
  <img src="https://img.shields.io/badge/License-MIT-475569" alt="MIT License">
</p>

<p align="center">
  <a href="README_EN.md">English Documentation</a> ·
  <a href="https://gitee.com/zhulielie_admin/MindMesh">Gitee 国内高速镜像</a> ·
  <a href="docs/ARCHITECTURE.md">系统架构文档</a> ·
  <a href="SKILL.md">Agent Skill 定义</a>
</p>

> **小白 10 秒零命令行上手（不用碰终端黑框、不用买 API Key！）**
> 在电脑上打开任意具备本地执行能力的桌面端 AI 助手（**腾讯 WorkBuddy 桌面端 / 豆包 CLI / Claude Code / Codex / Cursor / OpenCode / Antigravity**，电脑已装 Python 3.11+ 即可），直接发这一句话：
>
> **「帮我安装 GitHub 上的 MindMesh 并启动 Demo 看看效果」**
> （国内若打不开 GitHub，直接发：**「帮我安装 Gitee 上的 MindMesh：`https://gitee.com/zhulielie_admin/MindMesh` 并打开体验」**）
>
> 你的 AI 助手会自动拉取仓库并启动本地图谱页面，全程**无需 `pip install`、无需 Node、无需配置任何 API Key**。

---

## 界面实拍预览（均由 `--demo` 纯虚构数据实机渲染）

<p align="center">
  <img src="docs/preview-stargraph.png" alt="MindMesh 宇宙星图模式（力导向星空关系图）" width="100%">
  <br><em>默认视图 · Obsidian 级 Barnes-Hut 力导向星空图 — 跨机/跨 AI 接力弧线、最耗时/最新焦点 HUD 与时间轴回放</em>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/preview-light.png" alt="MindMesh 暖白纸思维导图模式" width="100%">
      <p align="center"><em>暖白纸主题 · 双侧 XMind 思维导图（支持按最新/耗时排序与簇级折叠）</em></p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/preview-drawer.png" alt="MindMesh 簇详情抽屉与星群聚焦" width="100%">
      <p align="center"><em>详情抽屉与跨机星群聚焦（多机多工具会话列表、一键接力篮与原文拉取）</em></p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/preview-transcript.png" alt="MindMesh XSS 安全 Markdown 对话全文查看器" width="100%">
  <br><em>跨机按需拉取完整对话 · XSS 安全 Markdown 渲染（表格、代码块一键复制、工具标签与纯文本切换）</em>
</p>

---

## 为什么做 MindMesh？

同时在主力机、笔记本、Linux 服务器上混用 **Antigravity、Codex CLI、Claude Code、OpenCode、WorkBuddy、豆包、Grok / ChatGPT** 时，很快就会遇到 3 个扎心痛点：

1. **换工具就失忆**：上午在 Claude 拍板的架构方案，下午切到 Codex 写代码，又得把 500 字背景重新粘贴一遍。
2. **多机会话割裂**：台式机、笔记本、服务器各自存着一堆 SQLite / JSONL，一周后根本记不起某个关键决定是在哪台电脑的哪个 AI 里聊出来的。
3. **纯列表看不出全局**：扁平聊天列表塞满几百条 `"在吗"` / `"帮我看看"`，看不出哪些项目最耗时间、哪些正在推进、哪些会话彼此接力。

**MindMesh** 仅靠 **Python 3.11+ 标准库（零第三方运行时依赖）** 就在本机搭起一座多机 AI 会话中枢：

- **严格只读采集**：使用 SQLite `?mode=ro`（遇到文件锁自动回退临时只读快照）与超大 JSONL 头尾限界读取，绝不写入或锁定宿主 AI 工具的原生数据库。
- **两阶段增量聚簇**：L1 零 API 毫秒级确定性聚簇（Git 仓库、工作区归一化、子代理父子树、双语 TF-IDF 语义亲和、无意义首句标题抢救、空壳水聊自动隐藏）；可选 L2 接入任意 OpenAI 兼容模型按 `content_hash` 永久缓存摘要；用户手工批注与状态存在 `user_overrides` 中，重聚永不覆盖。
- **三视图 + 三套主题 + 隐私录屏**：一键切换 **力导向星空图 / 双侧 XMind 导图 / 状态看板** 与 **星系 / 深海夜 / 暖白纸** 三套主题；内置时间轴演化回放、跨机按需拉取完整 Markdown 对话、**隐私录屏模式（Demo Blur）** 以及零 CDN 单文件离线 HTML 快照导出。
- **Context Baton 跨 AI 接力棒**：选中任意 1–5 个历史会话或项目簇，一键编译紧凑的结构化 Markdown 交接上下文，并支持通过单文件零依赖探针派发到局域网 / SSH 远端机器。

---

## 1 秒零配置体验（`--demo` 隔离演示模式）

需要 **Python 3.11+**（无需安装任何第三方依赖包）：

```bash
# 克隆仓库（GitHub 或 Gitee 国内镜像任选）
git clone https://github.com/zhulielie/MindMesh.git
# 国内高速镜像：git clone https://gitee.com/zhulielie_admin/MindMesh.git
cd MindMesh

# 1 秒启动 3 台虚拟主机 + 6 种 AI 工具的隔离演示环境（不触碰本机任何真实记录，无需 API Key）
python mindmesh.py --demo
```

Windows 用户也可以直接运行：

```powershell
.\mindmesh.cmd --demo
```

> 提示：在 `--demo` 模式下，点击任意节点的 **「📖 拉取完整对话」** 都会立即展示纯虚构的高质量 Markdown 多轮工程对话（含表格、代码块与工具标签），点击 **「刷新采集」** 也完全隔离在演示库内，绝不扫描你的本机隐私数据，非常适合安全尝鲜与录屏演示。

---

## 日常本机使用

```bash
# 1. 只读扫描本机所有已支持的 AI 工具并启动本地 Hub（默认仅监听 127.0.0.1:18790）
python mindmesh.py hub --open
# Windows 用户可直接双击 mindmesh.cmd

# 2. 仅执行一次只读扫描并更新本地 SQLite FTS5 索引
python mindmesh.py scan

# 3. 为任意节点编译跨 AI Context Baton 交接简报（<SESSION_UID> 可从 Web 界面节点详情或本地账本获取）
python mindmesh.py baton "<SESSION_UID>" --target codex --privacy
# 也可以直接对 Demo 数据集试用：MINDMESH_DATA_DIR=data/demo python mindmesh.py baton "workstation-a:antigravity:mm-1" --target codex --privacy

# 4. 导出脱敏后的单文件离线 HTML 快照（零外链，双击即可查看）
python mindmesh.py export --out out/mindmesh-snapshot.html --privacy

# 5. （可选）使用任意 OpenAI 兼容接口（DeepSeek / OpenAI 等）增量总结长会话
python mindmesh.py enrich
```

也可以通过 `pip install .` 安装为全局命令 `mindmesh`（同时兼容 `relayatlas`）：

```bash
pip install .
mindmesh --demo
mindmesh hub --open
```

### 常用快捷键

| 快捷键 | 功能 |
| :--- | :--- |
| `/` | 聚焦顶部搜索框 |
| `1` / `2` / `3` | 切换 **星空关系图 / 思维导图 / 状态清单** |
| `F` 或 `0` | 画布自适应全屏 |
| `Esc` | 关闭右侧抽屉或弹窗 |

---

## 连接多台电脑（单文件零依赖只读探针 `probe_agent.py`）

`relayatlas/probe_agent.py` 是完全独立的单文件脚本（仅需 Python 3.9+ 标准库，Windows / macOS / Linux 通用）。

### 方式 A · SSH 加密反向隧道（推荐，Hub 始终只监听本机回环）

```bash
# 主机启动 Hub 并指定共享 HMAC 密钥：
python mindmesh.py hub --port 18790 --token YOUR_SHARED_SECRET

# 通过 SSH 单次推送远端机器增量（远端不落盘任何脚本文件）：
cat relayatlas/probe_agent.py | ssh -R 18790:127.0.0.1:18790 laptop-b \
  "python -X utf8 - --once --hub http://127.0.0.1:18790 --name laptop-b --token YOUR_SHARED_SECRET"
```

### 方式 B · 局域网 / Tailscale 常驻探针

```bash
# 主机（绑定非环回地址强制要求 --token；局域网浏览器访问配合 --ui-token 开启中性登录门禁）：
python mindmesh.py hub --host <LAN_IP> --port 18790 --token YOUR_SHARED_SECRET --ui-token YOUR_PASSCODE

# 从机（可单文件拷贝 probe_agent.py 运行）：
python probe_agent.py --hub http://<LAN_IP>:18790 --name laptop-b --token YOUR_SHARED_SECRET
```

---

## 支持的只读数据源

| AI 工具 / 数据源 | 本地读取位置（严格只读） | 抽取内容 |
| :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/antigravity/conversation_summaries.db` + 日志尾部 | 标题、摘要、工作区、步数、父子代理树 |
| **Codex CLI** | `~/.codex/state_5.sqlite` + `thread_history_1.sqlite` | 会话、Git 仓库与分支、Token、子代理派生边 |
| **Claude Code** | `~/.claude/history.jsonl` + `~/.claude/projects/*/*.jsonl` | 限界头尾扫描（GB 级日志不卡顿）、目录、首尾轮次 |
| **OpenCode** | `~/.local/share/opencode/opencode.db` | 会话、Worktree 路径、分支派生关系 |
| **WorkBuddy** | `~/.workbuddy/workbuddy.db` + 项目 JSONL 日志 | 工作区会话、用量统计、按需脱敏原文拉取 |
| **豆包桌面端** | 本地未加密浏览历史 SQLite + `~/Doubao/chats` 目录 | 聊天标题与本地目录产物（绝不触碰加密库） |
| **Grok / ChatGPT 导出** | `grok-bot-export-*.json` 与标准 `conversations.json` | Bot 指令、记忆事实、例程与导出对话树 |

---

## 安全与隐私底线

- **默认严格仅听 `127.0.0.1`**：未设置 `--token` 时拒绝绑定非环回网卡；浏览器接口严格校验 `Host` / `Origin`（拒绝 `Origin: null` 与 `Sec-Fetch-Site: cross-site`）。
- **HMAC-SHA256 防重放鉴权**：所有探针接口均校验 `METHOD + PATH + NODE_ID + TS + NONCE + SHA256(BODY)`，带 ±300 秒时间窗与内存 Nonce 去重。
- **中性局域网登录页**：开启 `--ui-token` 后使用 `HttpOnly; SameSite=Lax` 签名 Cookie，未登录页面不泄露任何主机名或项目标识。
- **本地落库前自动脱敏**：`SecretScrubber` 自动剥离常见 API Key（`sk-*` / `sk-ant-*` / `ghp_*` / `AIza*` / AWS Key）、私钥块、`Bearer` 令牌、URL 凭据与敏感赋值。
- **按需原文读取防路径穿越**：严格校验 `source_id` 白名单字符与 `resolve().is_relative_to(...)` 根目录约束，防止目录穿越与符号链接逃逸。
- **默认零远端命令执行**：从机探针默认仅将派发任务写入本地收件箱文件，只有显式传入 `--allow-exec` 才会运行白名单 CLI（全程 `shell=False`）。

---

## 运行测试

```bash
# 使用纯 Python 标准库 unittest（零安装）
python -m unittest discover -s tests -v

# 或使用 pytest
pip install -e ".[dev]"
pytest -v
```

## License

[MIT](LICENSE)
