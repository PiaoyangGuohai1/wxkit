# wxkit

[English](README.md) | [简体中文](README.zh-CN.md)

微信公众号全网检索、干净 Markdown 抓取归档与统一本地 SQLite FTS5 中英文全文检索工具 —— **100% 基于 Python 3.12+ 标准库实现**（零第三方运行时依赖），默认推荐 **Lean CLI + 薄 Skill（`skills/wxkit/SKILL.md`）** 接入模式（对编码 Agent 几乎零上下文开销），并内置**可选的 stdio MCP 服务与 Orca 原生插件**以兼容无终端客户端或一键挂载场景。

## 平台与前置依赖一览（Platform × Prerequisites）

| 运行平台 | 支持能力 | 前置依赖 |
|---|---|---|
| **macOS** (`arm64` / `x86_64`) | 完整 `wxkit` CLI、薄 Skill、MCP 服务、Orca 插件、`--save --images` 原图下载、可选 WeWe-RSS 同步；可配合 `xhskit`（`xhskit ocr` 原生 Apple Vision 长图 OCR）及 `wxshare` / `wxclaw` | **Python 3.12+** 标准库（`dependencies = []`）；推荐 `uv`（`pipx` / `venv` 均可） |
| **Linux** (`x86_64` / `arm64`) | 完整 `wxkit` CLI、薄 Skill、MCP 服务、`--save --images` 原图下载、可选 WeWe-RSS 同步；可配合 `wxclaw` | **Python 3.12+** 标准库（内置 `sqlite3` 启用 FTS5，Debian/Ubuntu/Fedora/`uv python` 默认自带） |
| **Windows / WSL2** | `wxkit` CLI、薄 Skill、MCP 服务、`--save --images`、可选 WeWe-RSS 同步（编码 Agent 建议在 WSL2 下使用） | **Python 3.12+** 标准库 |

> 还不确定该装哪几个配套工具？可直达文末 **[我该安装哪个工具？（四仓配套矩阵）](#我该安装哪个工具四仓配套矩阵)** —— `wxkit` 是跨平台零依赖的基础入口。

---

## 解决什么问题

微信公众号沉淀了大量中文技术长文、行业研报与学术解读，但在本地知识库与 AI Agent 中检索和留存公众号内容一直有两个痛点：网页端反爬严重、正文中夹杂大量样式噪音与隐藏标签。`wxkit` 用纯标准库把整条链路收敛为一个轻量工具：

1. **全网搜公众号（`wxkit search` / `wx_search`）**：优先检索搜狗微信垂直源（`weixin.sogou.com`），为每条结果标注 `"permanent": true|false`（区分可直接抓取的 `mp.weixin.qq.com` 永久链接与搜狗临时跳转链接）；遇到验证码或反爬拦截时**绝不尝试破解或绕过**，立即短路标记 `captcha_blocked: true` 并自动回退到 `site:mp.weixin.qq.com` 网页检索，不做无意义重试。
2. **抓取转干净 Markdown 与可选配图归档（`wxkit fetch` / `wx_fetch`）**：基于持久连接（Keep-Alive，连接/读取双超时分离）拉取 `mp.weixin.qq.com` 文章，自动跟踪账号迁移跳转（`transferTargetLink`），剥离脚本、隐藏广告与微信私有区高亮字符（PUA），默认保留正文 `<img>` 标签（优先取 `data-src` 再取 `src`，跳过空白与统计像素）为 `![](<img_url>)` 链接。加 `--save` 时写入 `<archive_dir>/content/<account>/<YYYY-MM-DD>-<title>.md` 并以 **O(1) 单篇原子事务**毫秒级更新 FTS5 索引；同时传入 `--images` 时将正文图片下载至 `<collection_dir>/_assets/<slug_or_id>/img_XX.<ext>` 并改写为 `./_assets/...` 相对路径（不捆绑 OCR，macOS 下如需识别图中文字可直接调用 `xhskit ocr`）。
3. **统一本地中英文 SQLite FTS5 全文检索（`wxkit query` / `wx_query_local`）**：对中文按单字位置短语切分索引（如 `存储芯片` -> `"存 储 芯 片"`），配合英文/数字前缀词元与 `OR` 布尔组合，原生支持 1 字、2 字、多字中文精确子串检索与中英混搜；开启 `WAL` 并发模式，按 `mtime`/`size` 增量扫描 `<archive_dir>/content/` 下的公众号文章及其他 Markdown 归档源（如 [`xhskit`](https://github.com/PiaoyangGuohai1/xhskit) 归档的小红书图文笔记）。
4. **可选接入本地 WeWe-RSS（`wxkit sync` / `wx_sync`）**：支持从本机自建的 [WeWe-RSS](https://github.com/cooderl/wewe-rss) Atom/RSS 源增量拉取近期全文，并以严格只读模式（`?mode=ro`）合并索引 `wewe-rss.db` 中的历史文章元数据。
5. **Lean CLI + 薄 Skill 优先（可选 MCP 与 Orca 插件）**：面向具备终端能力的编码 Agent（`Orca`、`Claude Code`、`Codex`、`Antigravity`），默认采用 **`wxkit` CLI + [`skills/wxkit/SKILL.md`](skills/wxkit/SKILL.md)**，平时只占一行描述指针，避免常驻加载 5 个 MCP 工具 JSON Schema 浪费上下文；面向无 Shell 的桌面端客户端或偏好一键挂载的场景，仍内置完整的 `wxkit mcp` 与 `orca-plugin.json`。

```mermaid
flowchart LR
  Web["公众号全网检索 (搜狗垂直源 -> 验证码自动回退网页搜索)"] -->|"持久 HTTP 会话 (5s 连接 / 15s 读取)"| CLI["wxkit CLI & MCP 服务"]
  MP["mp.weixin.qq.com 文章链接"] -->|"HTML 清洗 -> YAML + Markdown"| MD["<archive_dir>/content/<公众号>/*.md"]
  RSS["可选本地 WeWe-RSS"] -->|"Atom/RSS 增量同步 + ?mode=ro 只读库"| CLI
  CLI <-->|"单篇 O(1) 原子更新 & mtime 增量扫描"| FTS["SQLite FTS5 (WAL + 中文位置短语索引)"]
  MD --> FTS
```

---

## 快速上手

环境要求：**Python 3.12+**（支持 macOS 与 Linux）。

### 1. 安装并初始化

```sh
uv tool install git+https://github.com/PiaoyangGuohai1/wxkit
# 或在本地克隆目录安装：
# uv tool install .

# 生成 ~/.config/wxkit/config.toml 并初始化 ~/.local/share/wxkit/{content,data/wxkit_fts.db}
wxkit init
wxkit doctor
```

> **国内网络提示**：`wxkit` 运行时无任何第三方包依赖，安装极快；开发测试安装 `pytest` 时若官方 PyPI 较慢，可在命令行显式加 `--index-url https://pypi.tuna.tsinghua.edu.cn/simple`。

### 可选：微信读书协议追更

安装 `wechrss` 可选依赖后可使用 `wechrss-sync`，通过微信读书协议读取关注的公众号，并把新文章归档进同一套 `wxkit` 归档库：

```sh
uv tool install ".[wechrss]"
wechrss-sync status
wechrss-sync pull --precheck
```

如需在 `wechrss-sync login --notify-wxclaw` 时用 `wxclaw` 汇报登录结果，请在 `~/.config/wxkit/config.toml` 中设置 `wxclaw_bot`。可选实现来自 WeRSS（MIT，见 `wxkit/_wechrss/LICENSE`）。

### 2. 接入编码 Agent：CLI + 薄 Skill（默认推荐，近零上下文开销）

对于具备终端执行能力的编码 Agent（**Orca**、**Claude Code**、**OpenAI Codex**、**Antigravity** 等），推荐直接安装薄 Skill [`skills/wxkit/SKILL.md`](skills/wxkit/SKILL.md)，按需触发调用 `wxkit` CLI，无需常驻挂载 MCP Schema：

```sh
# 方式一：使用 skills CLI 一键安装
npx skills add PiaoyangGuohai1/wxkit

# 方式二：从本地克隆目录软链接到 Agent 的 skills 目录
mkdir -p ~/.agents/skills ~/.claude/skills
ln -s "$(pwd)/skills/wxkit" ~/.agents/skills/wxkit
ln -s "$(pwd)/skills/wxkit" ~/.claude/skills/wxkit

# 给指定的 Orca Bot 挂载薄 Skill（~/.orca/bots/<bot>/skills/）：
ln -s "$(pwd)/skills/wxkit" ~/.orca/bots/<bot>/skills/wxkit
```

### 3. 可选扩展：MCP 服务与 Orca 原生插件一键挂载

若你使用的是无终端执行能力的纯 GUI 客户端（如 Claude Desktop），或希望一键在宿主机挂载 MCP 工具，可按需启用内置的 `wxkit mcp` 与 Orca 插件：

```sh
# Orca（一键安装插件，自动出现在 Settings -> MCP servers -> From plugins）：
orca plugin install PiaoyangGuohai1/wxkit
# 或仅挂载给单个 Orca Bot：
orca bot tools add "wxkit mcp" --name wxkit

# Claude Code / OpenAI Codex（可选 MCP 模式）：
claude mcp add --scope user wxkit -- wxkit mcp
codex mcp add wxkit -- wxkit mcp
```

运行 `wxkit mcp-config --client json`（或 `--client orca|claude|codex`）可随时输出标准 `mcpServers` JSON 片段。

希望让你的本地 AI 助手自动完成安装、薄 Skill 接入、自定义归档路径设置与全套验收？直接把 **[`docs/AI_SETUP_PROMPT.zh-CN.md`](docs/AI_SETUP_PROMPT.zh-CN.md)** 粘贴给它即可。

---

## 四层配置与自定义归档目录

`wxkit` 按从高到低的四层优先级解析配置，代码内置零个人路径硬编码：

1. **命令行参数**：`--config`、`--archive-dir`、`--db-path`、`--feed-url`、`--auth-code`
2. **环境变量**：
   - `WXKIT_CONFIG` — 配置文件路径（默认 `~/.config/wxkit/config.toml`）
   - `WXKIT_ARCHIVE_DIR` — 归档根目录（默认 `~/.local/share/wxkit`）
   - `WXKIT_DB_PATH` — SQLite FTS5 数据库路径（默认 `<archive_dir>/data/wxkit_fts.db`）
   - `WXKIT_WEWE_RSS_URL` — 本地 WeWe-RSS Atom/RSS 地址（默认 `http://127.0.0.1:4000/feeds/all.atom`）
   - `WXKIT_WEWE_RSS_AUTH_CODE` — 可选 WeWe-RSS 访问口令（默认 `""`）
3. **用户配置文件**：`~/.config/wxkit/config.toml`（完整模板见 [`examples/config.example.toml`](examples/config.example.toml)）
4. **内置安全默认值**：`~/.local/share/wxkit`（下设 `content/` 与 `data/wxkit_fts.db`）

### 将公众号归档直接存入 Obsidian 库或自定义知识库目录

初始化时指定 `--archive-dir`（或直接编辑 `~/.config/wxkit/config.toml` 中的 `archive_dir`）：

```sh
wxkit init --archive-dir "~/Documents/ObsidianVault/WeChat"
```

此后保存的文章会自动落入 `~/Documents/ObsidianVault/WeChat/content/<公众号>/<YYYY-MM-DD>-<标题>.md`，若希望把 SQLite 索引文件与笔记目录分离，可单独设置 `db_path`（或环境变量 `WXKIT_DB_PATH`）。

---

## 常用命令与 MCP 工具

### CLI 命令速查

```sh
# 1. 全网检索公众号文章（--web 跳过搜狗直接走 site:mp.weixin.qq.com 拿永久短链）
wxkit search "单细胞空间转录组" --limit 10
wxkit search "HBM 存储" --web --json

# 2. 抓取单篇文章转干净 Markdown（加 --save 落盘并原子更新索引；加 --images 同步保存配图至 _assets/）
wxkit fetch "https://mp.weixin.qq.com/s/..."
wxkit fetch "https://mp.weixin.qq.com/s/..." --save
wxkit fetch "https://mp.weixin.qq.com/s/..." --save --images

# 3. 本地归档库中英文全文检索（支持中文子串、英文前缀与 OR 组合）
wxkit query "单细胞 OR Visium" --since 2026-01-01 --limit 20
wxkit query "HBM" --account "TechInsights" --json

# 4. 增量同步手动放入 content/ 的 Markdown（按 mtime/size 跳过未变文件；--full 强制全量重建）
wxkit index
wxkit index --full

# 5. 查看已归档/已关注公众号列表与篇数统计
wxkit accounts

# 6. 可选：从本机 WeWe-RSS 增量拉取近期文章入库
wxkit sync --hours 168

# 7. 环境自检、一键升级与 MCP 配置片段输出
wxkit doctor
wxkit update --check
wxkit update
wxkit mcp-config --client orca
```

### MCP 工具清单（`wxkit mcp`）

| 工具名 | 说明 |
|---|---|
| `wx_search` | 全网检索微信公众号文章（搜狗垂直源 + 遇到验证码时自动干净回退至 `site:mp.weixin.qq.com`，返回每条结果的 `permanent` 永久链接标记）。 |
| `wx_fetch` | 将 `mp.weixin.qq.com` 链接转为带 YAML frontmatter 的干净 Markdown（保留 `<img>` 配图链接）；`save=true` 落盘并原子更新 FTS5，`download_images=true` 同步下载配图至 `_assets/`。 |
| `wx_query_local` | 毫秒级检索本地 SQLite FTS5 归档库（覆盖微信公众号文章及 `content/` 下如 `xhskit` 等其他 Markdown 集合，支持中英混搜、`OR` 语法及按来源/日期过滤）。 |
| `wx_list_accounts` | 列出本地已归档/已关注公众号及 `content/` 下其他集合的全文篇数、历史元数据篇数与最新日期。 |
| `wx_sync` | 从本机运行中的 WeWe-RSS 实例增量拉取新文章并刷新本地 FTS5 索引。 |

---

## 一键升级

单条命令检查远端更新或完成自升级（自动识别本地 Git 开发目录与 `uv tool` 安装模式，升级后自动执行 `wxkit doctor` 自检，绝不触碰 `~/.config/wxkit/` 与已归档文章）：

```sh
wxkit update --check          # 只读检查 GitHub 最新 Release（无 Release 时自动回退 commits/main）
wxkit update                  # 干净源码仓执行 git pull --ff-only，打包安装执行 uv tool install --force
wxkit update --ref v0.2.0     # 指定目标版本标签或分支
```

---

## 干净卸载

按需移除插件、配置文件、归档数据与 CLI 命令：

```sh
# 1. 卸载 Orca 插件（如已安装）
orca plugin uninstall piaoyangguohai1.wxkit

# 2. 删除 ~/.config/wxkit 配置，保留已归档的公众号文章：
wxkit uninstall --yes

# （可选）连同默认的 ~/.local/share/wxkit 归档数据一并清理：
# 安全保护：若你在 config.toml 中指定了自定义的 archive_dir（如 Obsidian 目录），
# 即使传了 --purge-data --yes 也绝不会自动删除该自定义目录，除非额外显式传入 --purge-custom-archive。
wxkit uninstall --purge-data --yes

# 3. 卸载 CLI 工具
uv tool uninstall wxkit
```

---

## 我该安装哪个工具？（四仓配套矩阵）

整套中文内容采集 × 本地 AI 协作工具拆分为 4 个职责单一、互不强耦合的独立仓库。**建议优先安装跨平台零依赖的 `wxkit`** 作为统一检索与归档底座，再按操作系统与使用场景选装其余组件：

| 工具仓库 | 核心定位 | 平台与前置条件 | 什么时候安装它？ |
|---|---|---|---|
| **[`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)** *(跨平台入口)* | 微信公众号全网检索、干净 Markdown + 可选 `_assets/` 配图归档，以及覆盖 `content/` 全目录的本地 SQLite FTS5 中英文检索引擎 | **macOS / Linux / WSL** · 仅需 Python 3.12+ 标准库（零第三方依赖） | 需要在任意终端或编码 Agent 中搜公众号、存 `mp.weixin.qq.com` 文章，或统一全文检索本地 `content/` 归档库时首选安装。 |
| **[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)** | 小红书分享链接（`xhslink.com` / `xiaohongshu.com`）图文抓取 + macOS 原生 Apple Vision 长图卡片 OCR 工具（`xhskit ocr`） | **macOS** · Python 3.12+ + Xcode Command Line Tools（原生 `VNRecognizeTextRequest`） | 需要把小红书图文/长图笔记归档进同一套 `content/` FTS5 检索库，**或**需要对 `wxkit fetch --save --images` 下载的贴图/表格截图执行本机高精度中英文 OCR（`xhskit ocr ./_assets/<id>`）时安装。 |
| **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** | macOS 原生系统分享扩展（`com.apple.share-services`）+ 防 Zip Slip 解包投递 CLI，承接桌面微信「合并转发」、文章卡片与文件 | **macOS** · Mac 微信 + Xcode Command Line Tools + Orca + Python 3.12+ | 需要从桌面端 Mac 微信一键把多选合并的群聊记录、公众号卡片或文件安全投递给本地 Orca Bot（严格隔离 `UNTRUSTED DATA`）时安装。 |
| **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** | 零 LLM、零 Shell 执行的手机微信 ClawBot（腾讯官方 iLink Bot API）↔ Orca 多 Bot 桥接服务，支持语音、加密附件、`Needs you` 同步与 WYSIWYS 审批卡 | **macOS / Linux** · Python 3.12+ + Orca + 微信 iLink ClawBot | 需要在外出时用手机微信 1:1 远程给本机 Orca Bot 派活、收发文件并对敏感操作做引用确认审批（免公网端口）时安装。 |

## 本地开发与验证

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,wechrss]"
.venv/bin/pytest -v
python3 scripts/check_sanitized.py
orca plugin validate . --json
```

## 开源许可

[MIT](LICENSE)
