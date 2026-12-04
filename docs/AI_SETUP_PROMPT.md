# One-Paste AI Setup Prompt for `wxkit`

[English](AI_SETUP_PROMPT.md) | [简体中文](AI_SETUP_PROMPT.zh-CN.md)

Copy the prompt block below and paste it into your local AI coding assistant (**Orca**, **Claude Code**, **OpenAI Codex**, or similar) to install `wxkit`, configure your archive directory, mount the MCP server, and run end-to-end health checks.

---

## Copy & Paste to Your AI Agent

````markdown
Please install and set up the open-source WeChat Official Account search & Markdown archive toolkit `wxkit` (`https://github.com/PiaoyangGuohai1/wxkit`) on my machine, following a minimal-change and safety-first workflow.

### Step 1: Confirm My Preferences Before Changing Anything
First check whether `uv`, `python3` (>= 3.12), and `orca` / `claude` / `codex` are installed on this machine, then briefly confirm 3 questions with me:
1. **Archive directory (`archive_dir`)**: Keep the default `~/.local/share/wxkit`, or store archived WeChat Markdown articles inside a custom folder (for example an Obsidian vault or workspace directory)?
2. **Agent integration mode**: Use the **recommended Lean CLI + Thin Skill** (`skills/wxkit/SKILL.md` — near-zero context overhead for shell-capable coding agents), or also mount the **optional MCP server / Orca Plugin** (`orca plugin install PiaoyangGuohai1/wxkit`) for GUI or shell-less clients?
3. **Optional local WeWe-RSS**: Do I run a local WeWe-RSS instance that `wxkit sync` should connect to, or skip WeWe-RSS and use standalone web search + URL archiving?

### Step 2: Install `wxkit` and Initialize Configuration
Once I confirm:
1. Install `wxkit` with `uv tool install git+https://github.com/PiaoyangGuohai1/wxkit` (or `uv tool install .` if already cloned locally), and verify `wxkit --version` is on `PATH`.
2. Run `wxkit init` (passing `--archive-dir "<chosen_path>"` if I selected a custom folder) to generate `~/.config/wxkit/config.toml` and initialize `content/` + WAL-backed `data/wxkit_fts.db`.
3. If I gave a local WeWe-RSS URL, update `wewe_rss_url` in `~/.config/wxkit/config.toml` (never ask me to paste secrets in chat — if an auth code is needed, show me where to fill `wewe_rss_auth_code` locally in `~/.config/wxkit/config.toml`).

### Step 3: Wire Up the Thin Skill (Default) or Optional MCP Server
- **Recommended default (Lean CLI + Thin Skill)**: Install or symlink `skills/wxkit/SKILL.md` into my active coding agent skill directory (`npx skills add PiaoyangGuohai1/wxkit`, or symlink `skills/wxkit` into `~/.agents/skills/wxkit` / `~/.claude/skills/wxkit` / `~/.orca/bots/<bot>/skills/wxkit`).
- **Optional MCP add-on** (only if I asked for MCP / shell-less client support): Run `wxkit mcp-config --client <orca|claude|codex|json>` and register `wxkit`:
  - **Orca (host-wide plugin)**: `orca plugin install PiaoyangGuohai1/wxkit` (show me any Orca approval prompt before passing `--approve`).
  - **Orca (single bot)**: `orca bot tools add "wxkit mcp" --name wxkit --bot <bot-name>`.
  - **Claude Code / Codex**: `claude mcp add --scope user wxkit -- wxkit mcp` or `codex mcp add wxkit -- wxkit mcp`.

### Step 4: Run Health Diagnostics & Smoke Verification
Run `wxkit doctor --json` and confirm all 5 checks pass (`python`, `config`, `archive`, `sqlite_fts5`, `mcp_server`), then summarize:
- Active `config.toml` path, `archive_dir`, and `db_path`
- Which MCP client(s) now have access to `wx_search`, `wx_fetch`, `wx_query_local`, `wx_list_accounts`, and `wx_sync`
- How to cleanly uninstall later if needed (`orca plugin uninstall piaoyangguohai1.wxkit` + `wxkit uninstall` + `uv tool uninstall wxkit`)
````
