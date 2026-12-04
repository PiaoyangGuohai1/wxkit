# `wxkit` AI 一键安装与接入提示词

[English](AI_SETUP_PROMPT.md) | [简体中文](AI_SETUP_PROMPT.zh-CN.md)

把下面整段提示词直接复制发给你本地拥有终端权限的 AI 助手（**Orca**、**Claude Code**、**OpenAI Codex** 等），它会先和你确认归档目录与挂载端，再自动完成安装、初始化、MCP 注册与健康自检。

---

## 复制以下内容发给你的 AI

````markdown
请帮我在本机安装并接入开源微信公众号检索与 Markdown 归档工具 `wxkit`（`https://github.com/PiaoyangGuohai1/wxkit`），全程遵循最小改动与安全优先原则。

### 第一步：动手前先确认环境与 3 个偏好问题
请先检查本机 `uv`、`python3`（需 >= 3.12）以及 `orca` / `claude` / `codex` 命令是否可用，然后向我简要确认 3 个问题：
1. **归档目录（`archive_dir`）**：使用默认的 `~/.local/share/wxkit`，还是存到我指定的自定义目录（例如 Obsidian 笔记库子目录或工作区归档文件夹）？
2. **Agent 接入方式**：采用**默认推荐的 Lean CLI + 薄 Skill**（`skills/wxkit/SKILL.md`，对编码 Agent 几乎零上下文开销），还是需要额外开启**可选的 MCP 服务 / Orca 插件挂载**（用于无 Shell 客户端或一键挂载）？
3. **可选本地 WeWe-RSS**：我本机是否运行了需要对接 `wxkit sync` 的 WeWe-RSS 服务？如果没有，直接使用默认的独立搜文章 + 抓链接归档模式即可。

### 第二步：安装 `wxkit` 并初始化本地配置
拿到我的确认后：
1. 运行 `uv tool install git+https://github.com/PiaoyangGuohai1/wxkit`（若当前已在本地克隆仓库则用 `uv tool install .`），确认 `wxkit --version` 可正常执行。
2. 运行 `wxkit init`（若我指定了自定义目录则加上 `--archive-dir "<目录路径>"`），生成 `~/.config/wxkit/config.toml` 并初始化 `content/` 与 WAL 模式的 `data/wxkit_fts.db`。
3. 若我使用本地 WeWe-RSS，请帮我在 `~/.config/wxkit/config.toml` 中填好 `wewe_rss_url`；**不要让我把访问口令发到聊天框里**，如需配置 `wewe_rss_auth_code`，请提示我自己编辑 `~/.config/wxkit/config.toml` 填入。

### 第三步：接入薄 Skill（默认推荐）或按需注册可选 MCP 服务
- **默认推荐（Lean CLI + 薄 Skill）**：将仓库中的 `skills/wxkit` 安装或软链接到我常用的编码 Agent 技能目录（如 `npx skills add PiaoyangGuohai1/wxkit`，或软链至 `~/.agents/skills/wxkit`、`~/.claude/skills/wxkit`、`~/.orca/bots/<bot>/skills/wxkit`）。
- **可选 MCP 扩展**（仅在我明确选择启用 MCP 时执行）：运行 `wxkit mcp-config --client <orca|claude|codex|json>` 并按需挂载：
  - **Orca（原生插件一键挂载）**：运行 `orca plugin install PiaoyangGuohai1/wxkit`（若返回 `approval_required`，请先把权限清单展示给我确认后再执行 `--approve`）。
  - **Orca（仅挂载给指定 Bot）**：运行 `orca bot tools add "wxkit mcp" --name wxkit --bot <Bot名称>`。
  - **Claude Code / Codex**：`claude mcp add --scope user wxkit -- wxkit mcp` 或 `codex mcp add wxkit -- wxkit mcp`。

### 第四步：运行健康自检并汇报结果
运行 `wxkit doctor --json`，确认 `python`、`config`、`archive`、`sqlite_fts5`、`mcp_server` 五项检查全部 `ok: true`，最后向我汇总：
- 当前生效的配置文件路径、`archive_dir` 与 `db_path`
- 已成功挂载 `wx_search`、`wx_fetch`、`wx_query_local`、`wx_list_accounts`、`wx_sync` 五个工具的客户端
- 后续如需卸载的标准清理命令（`orca plugin uninstall piaoyangguohai1.wxkit` + `wxkit uninstall` + `uv tool uninstall wxkit`）
````
