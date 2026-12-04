# wxkit

[English](README.md) | [简体中文](README.zh-CN.md)

微信公众号全网检索、干净 Markdown 抓取归档与本地 SQLite FTS5 中英文全文检索工具 —— **100% 基于 Python 3.12+ 标准库实现**（零第三方运行时依赖），默认推荐 **Lean CLI + 薄 Skill（`skills/wxkit/SKILL.md`）** 接入模式（对编码 Agent 几乎零上下文开销），并内置**可选的 stdio MCP 服务与 Orca 原生插件**以兼容无终端客户端或一键挂载场景。

---

## 解决什么问题

微信公众号沉淀了大量中文技术长文、行业研报与学术解读，但在本地知识库与 AI Agent 中检索和留存公众号内容一直有两个痛点：网页端反爬严重、正文中夹杂大量样式噪音与隐藏标签。`wxkit` 用纯标准库把整条链路收敛为一个轻量工具：

1. **全网搜公众号（`wxkit search` / `wx_search`）**：优先检索搜狗微信垂直源（`weixin.sogou.com`）；遇到验证码或反爬拦截时**绝不尝试破解或绕过**，立即短路标记 `captcha_blocked: true` 并自动回退到 `site:mp.weixin.qq.com` 网页检索，不做无意义重试。
2. **抓取转干净 Markdown 并原子入库（`wxkit fetch` / `wx_fetch`）**：基于持久连接（Keep-Alive，连接/读取双超时分离）拉取 `mp.weixin.qq.com` 文章，自动跟踪账号迁移跳转（`transferTargetLink`），剥离脚本、隐藏广告与微信私有区高亮字符（PUA），生成带 YAML frontmatter 的标准 Markdown。加 `--save` 时写入 `<archive_dir>/content/<account>/<YYYY-MM-DD>-<title>.md`，并以 **O(1) 单篇原子事务**毫秒级更新 FTS5 索引，无需重扫全库。
3. **中英文精准 SQLite FTS5 全文检索（`wxkit query` / `wx_query_local`）**：对中文按单字位置短语切分索引（如 `存储芯片` -> `"存 储 芯 片"`），配合英文/数字前缀词元与 `OR` 布尔组合，原生支持 1 字、2 字、多字中文精确子串检索与中英混搜；开启 `WAL` 并发模式，全量同步时按文件 `mtime` 与 `size` 增量跳过未改动文件。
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

# 2. 抓取单篇文章转干净 Markdown（加 --save 落盘并毫秒级原子更新索引）
wxkit fetch "https://mp.weixin.qq.com/s/..."
wxkit fetch "https://mp.weixin.qq.com/s/..." --save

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
| `wx_search` | 全网检索微信公众号文章（搜狗垂直源 + 遇到验证码时自动干净回退至 `site:mp.weixin.qq.com`）。 |
| `wx_fetch` | 将 `mp.weixin.qq.com` 链接转为带 YAML frontmatter 的干净 Markdown；`save=true` 时落盘并原子更新 FTS5 索引。 |
| `wx_query_local` | 毫秒级检索本地微信公众号归档库（支持中英文混合、`OR` 语法及按公众号/日期过滤）。 |
| `wx_list_accounts` | 列出本地已归档与已关注公众号及全文篇数、历史元数据篇数、最新发文日期。 |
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

## 同系列工具（微信 × 本地 AI 协作套件）

- **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** — 零 LLM、零 Shell 执行的微信 ClawBot（腾讯官方 iLink API）↔ Orca 多 Bot 手机端桥接器，支持手机微信文字、语音、加密附件收发与 `Needs you` 审批卡片同步。
- **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** — macOS 原生系统分享扩展（Share Extension），支持从桌面端微信一键把公众号文章、合并聊天记录与文件转发至本地 AI 收件箱。

## 本地开发与验证

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
python3 scripts/check_sanitized.py
orca plugin validate . --json
```

## 开源许可

[MIT](LICENSE)
