# wxkit

[English](README.md) | [简体中文](README.zh-CN.md)

WeChat Official Account (`微信公众号`) web search, clean YAML-frontmatter Markdown archiver, and unified local WAL-backed CJK SQLite FTS5 full-text search — built entirely on the **Python 3.12+ standard library** (`dependencies = []`), designed around the **Lean CLI + Thin Skill** pattern (`skills/wxkit/SKILL.md`, near-zero context overhead for coding agents) with an **optional stdio MCP server & Native Orca Plugin** for GUI or shell-less clients.

## Platform × Prerequisites

| Platform | Supported Capabilities | Prerequisites |
|---|---|---|
| **macOS** (`arm64` / `x86_64`) | Full `wxkit` CLI, Thin Skill, MCP server, Orca Plugin, `--save --images`, optional WeWe-RSS sync; pairs with `xhskit` (`xhskit ocr` Apple Vision OCR) and `wxshare` / `wxclaw` | **Python 3.12+** stdlib (`dependencies = []`); `uv` recommended (`pipx` / `venv` ok) |
| **Linux** (`x86_64` / `arm64`) | Full `wxkit` CLI, Thin Skill, MCP server, `--save --images`, optional WeWe-RSS sync; pairs with `wxclaw` | **Python 3.12+** stdlib (`sqlite3` compiled with FTS5, standard on Debian/Ubuntu/Fedora/`uv python`) |
| **Windows / WSL2** | `wxkit` CLI, Thin Skill, MCP server, `--save --images`, optional WeWe-RSS sync (WSL2 recommended for POSIX agent shells) | **Python 3.12+** stdlib |

> Looking for Xiaohongshu slide OCR, desktop WeChat merged-chat forwarding, or mobile WeChat ClawBot bridging? Jump to **[Which Tool Should I Install? (4-Tool Companion Matrix)](#which-tool-should-i-install-4-tool-companion-matrix)** — `wxkit` is the cross-platform entry point.

---

## Why `wxkit`?

WeChat Official Accounts host a huge share of Chinese deep-dive technical posts, industry reports, and research notes, yet searching and archiving them for local knowledge bases or AI agents is painful. `wxkit` solves the full loop with zero external Python dependencies:

1. **Full-Web WeChat Search (`wxkit search` / `wx_search`)**: Queries Sogou WeChat vertical search first (`weixin.sogou.com`), tags every hit with `"permanent": true|false` so agents know whether a link is a permanent `mp.weixin.qq.com` URL or a temporary Sogou redirect, and if an anti-bot or CAPTCHA gate appears, **never attempts to solve or bypass it** — immediately short-circuiting (`captcha_blocked: true`) and falling back to `site:mp.weixin.qq.com` web search without retry loops.
2. **Clean Markdown & Optional Image Archiver (`wxkit fetch` / `wx_fetch`)**: Fetches any `mp.weixin.qq.com` article over a persistent keep-alive HTTP session, strips scripts/ads/hidden nodes/PUA highlight codepoints, follows account migration links (`transferTargetLink`), preserves `<img>` tags (`data-src` / `src`) as clean `![](<img_url>)` placeholders by default, and outputs YAML-frontmatter Markdown (`title`, `account`, `date`, `url`, `fetched_at`). Passing `--save` writes `<archive_dir>/content/<account>/<YYYY-MM-DD>-<title>.md` with an **O(1) atomic single-article FTS5 upsert**; adding `--images` downloads article images to `<collection_dir>/_assets/<slug_or_id>/img_XX.<ext>` and rewrites links to `./_assets/...` (without bundling OCR — pair with `xhskit ocr` on macOS when image OCR is needed).
3. **Unified Chinese + English SQLite FTS5 Search (`wxkit query` / `wx_query_local`)**: Segments CJK characters into positional FTS5 `unicode61` phrases (`存储芯片` -> `"存 储 芯 片"`) alongside ASCII prefix tokens (`DDR5` -> `"ddr5"*`), enabling accurate 1-character, 2-character, and multi-character Chinese substring queries, mixed CJK/English queries, and `OR` boolean filters with `WAL` concurrency and `mtime`/`size` incremental indexing — across both WeChat articles and any other Markdown collections under `<archive_dir>/content/` (such as Xiaohongshu notes archived by [`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)).
4. **Optional Local WeWe-RSS Integration (`wxkit sync` / `wx_sync`)**: Pulls recent full-text entries from a self-hosted local [WeWe-RSS](https://github.com/cooderl/wewe-rss) Atom/RSS feed and optionally indexes historical `wewe-rss.db` metadata strictly in SQLite read-only mode (`?mode=ro`).
5. **Lean CLI + Thin Skill First (Optional MCP & Orca Plugin)**: Coding agents (`Claude Code`, `Codex`, `Orca`, `Antigravity`) work best with **`wxkit` CLI + [`skills/wxkit/SKILL.md`](skills/wxkit/SKILL.md)** — zero always-on MCP schema bloat in every turn. For shell-less GUI clients or users who prefer 1-click MCP mounting, `wxkit mcp` and `orca-plugin.json` remain built in as an optional add-on.

```mermaid
flowchart LR
  Web["WeChat Web (Sogou -> clean Web Fallback)"] -->|"Persistent HTTP (5s connect / 15s read)"| CLI["wxkit CLI & MCP Server"]
  MP["mp.weixin.qq.com Article"] -->|"HTML -> YAML + Markdown"| MD["<archive_dir>/content/<account>/*.md"]
  RSS["Optional Local WeWe-RSS"] -->|"Atom/RSS sync + ?mode=ro DB"| CLI
  CLI <-->|"Atomic O(1) upsert & mtime incremental scan"| FTS["SQLite FTS5 (WAL + CJK positional phrases)"]
  MD --> FTS
```

---

## Quick Start

Requires **Python 3.12+** (macOS and Linux).

### 1. Install `wxkit` CLI

```sh
uv tool install git+https://github.com/PiaoyangGuohai1/wxkit
# Or from a local checkout:
# uv tool install .

# Initialize ~/.config/wxkit/config.toml and ~/.local/share/wxkit/{content,data/wxkit_fts.db}
wxkit init
wxkit doctor
```

> **China mainland PyPI tip**: `wxkit` itself has **zero** runtime third-party dependencies. If installing `pytest` for development on a slow network, pass `--index-url https://pypi.tuna.tsinghua.edu.cn/simple` to `uv` or `pip`.

### Optional WeRead Sync

Install the optional `wechrss` extra to enable `wechrss-sync`, which reads followed Official Accounts through the WeRead protocol and archives new articles into the same `wxkit` archive:

```sh
uv tool install ".[wechrss]"
wechrss-sync status
wechrss-sync pull --precheck
```

Set `wxclaw_bot` in `~/.config/wxkit/config.toml` if `wechrss-sync login --notify-wxclaw` should report the login result through `wxclaw`. The optional implementation vendors the WeRSS modules under `wxkit/_wechrss/` (MIT; see `wxkit/_wechrss/LICENSE`).

### 2. Connect Your Coding Agent: CLI + Thin Skill (Recommended Default)

For shell-capable coding agents (**Orca**, **Claude Code**, **OpenAI Codex**, **Antigravity**), install the thin skill [`skills/wxkit/SKILL.md`](skills/wxkit/SKILL.md) instead of mounting an always-on MCP server. Only a single-line skill description stays in context until WeChat search/archiving is actually needed:

```sh
# Install via skills CLI (works with Claude Code, Codex, Cursor, Antigravity, etc.):
npx skills add PiaoyangGuohai1/wxkit

# Or symlink from a local checkout into your agent's skills directory:
mkdir -p ~/.agents/skills ~/.claude/skills
ln -s "$(pwd)/skills/wxkit" ~/.agents/skills/wxkit
ln -s "$(pwd)/skills/wxkit" ~/.claude/skills/wxkit

# For a specific Orca Bot (~/.orca/bots/<bot>/skills/):
ln -s "$(pwd)/skills/wxkit" ~/.orca/bots/<bot>/skills/wxkit
```

### 3. Optional Add-On: MCP Server & 1-Click Orca Plugin

If you use a GUI / shell-less MCP client (such as Claude Desktop) or prefer 1-click host-wide MCP tool mounting without shell commands, `wxkit` also ships a zero-dependency stdio MCP server (`wxkit mcp`) and Native Orca Plugin:

```sh
# Orca (1-click plugin mounting under Settings -> MCP servers -> From plugins):
orca plugin install PiaoyangGuohai1/wxkit
# Or attach to a single Orca bot only:
orca bot tools add "wxkit mcp" --name wxkit

# Claude Code / OpenAI Codex (optional MCP mode):
claude mcp add --scope user wxkit -- wxkit mcp
codex mcp add wxkit -- wxkit mcp
```

Run `wxkit mcp-config --client json` (or `--client orca|claude|codex`) to print raw `mcpServers` config snippets for any other MCP client.

Want your AI agent to install `wxkit`, wire up the Thin Skill (or optional MCP), customize your archive folder, and run health checks automatically? Paste **[`docs/AI_SETUP_PROMPT.md`](docs/AI_SETUP_PROMPT.md)** into your agent chat.

---

## Configuration (4-Layer Precedence)

`wxkit` resolves settings from highest to lowest priority without any hardcoded personal paths:

1. **CLI flags**: `--config`, `--archive-dir`, `--db-path`, `--feed-url`, `--auth-code`
2. **Environment variables**:
   - `WXKIT_CONFIG` — Path to TOML config file (default `~/.config/wxkit/config.toml`)
   - `WXKIT_ARCHIVE_DIR` — Root archive directory (default `~/.local/share/wxkit`)
   - `WXKIT_DB_PATH` — Explicit SQLite FTS5 DB path (default `<archive_dir>/data/wxkit_fts.db`)
   - `WXKIT_WEWE_RSS_URL` — Local WeWe-RSS Atom/RSS URL (default `http://127.0.0.1:4000/feeds/all.atom`)
   - `WXKIT_WEWE_RSS_AUTH_CODE` — Optional WeWe-RSS auth code (default `""`)
3. **User config file**: `~/.config/wxkit/config.toml` (parsed with Python 3.12 `tomllib`; see [`examples/config.example.toml`](examples/config.example.toml))
4. **Built-in defaults**: `~/.local/share/wxkit` (`content/` + `data/wxkit_fts.db`)

### Storing Articles Inside an Obsidian Vault or Custom Folder

Point `archive_dir` to any folder during `init` (or edit `~/.config/wxkit/config.toml`):

```sh
wxkit init --archive-dir "~/Documents/ObsidianVault/WeChat"
```

Saved articles land cleanly in `~/Documents/ObsidianVault/WeChat/content/<account>/<YYYY-MM-DD>-<title>.md`, while the SQLite FTS5 index stays in `data/wxkit_fts.db` (or anywhere specified by `db_path` / `WXKIT_DB_PATH`).

---

## CLI & MCP Reference

### CLI Commands

```sh
# Search WeChat Official Account articles across the web
wxkit search "single-cell transcriptomics" --limit 10
wxkit search "HBM memory" --web --json

# Fetch an article as clean Markdown (add --save to archive & index; add --images to save local _assets/)
wxkit fetch "https://mp.weixin.qq.com/s/..."
wxkit fetch "https://mp.weixin.qq.com/s/..." --save
wxkit fetch "https://mp.weixin.qq.com/s/..." --save --images

# Search your local archive (Chinese substrings, English prefixes, OR boolean)
wxkit query "单细胞 OR Visium" --since 2026-01-01 --limit 20
wxkit query "HBM" --account "TechInsights" --json

# Incrementally index manual edits in content/ (skips unchanged files via mtime/size; --full rebuilds all)
wxkit index
wxkit index --full

# List archived / followed Official Accounts and article counts
wxkit accounts

# Optional: pull recent full-text articles from a local WeWe-RSS instance
wxkit sync --hours 168

# Health diagnostics, self-update & MCP config helpers
wxkit doctor
wxkit update --check
wxkit update
wxkit mcp-config --client orca
```

### MCP Tools (`wxkit mcp`)

| Tool | Description |
|---|---|
| `wx_search` | Full-web WeChat Official Account search (Sogou vertical + clean `site:mp.weixin.qq.com` fallback on CAPTCHA; includes `permanent` URL flag). |
| `wx_fetch` | Convert a `mp.weixin.qq.com` URL to clean YAML-frontmatter Markdown preserving `<img>` links; `save=true` archives & upserts into FTS5 (`download_images=true` saves local `_assets/`). |
| `wx_query_local` | Millisecond CJK/English SQLite FTS5 search across WeChat articles and other `content/` Markdown collections (e.g. `xhskit`) with `account`, `since`, and `limit` filters. |
| `wx_list_accounts` | List archived/followed Official Accounts and `content/` collections with Markdown counts, metadata counts, and latest publish dates. |
| `wx_sync` | Incrementally pull recent articles from a local WeWe-RSS Atom/RSS feed and refresh FTS5. |

---

## Updating

Check for upstream releases/commits or self-update in one command (auto-detects editable Git checkouts vs `uv tool` installs, runs `wxkit doctor`, and never touches `~/.config/wxkit/` or your `archive_dir`):

```sh
wxkit update --check          # read-only check against GitHub releases/latest (fallback commits/main)
wxkit update                  # git pull --ff-only (clean checkout) or uv tool install --force
wxkit update --ref v0.2.0     # install or fetch a specific tag or branch
```

---

## Clean Uninstall

Remove configuration, plugin registration, and the CLI binary cleanly:

```sh
# 1. Remove Orca plugin (if installed)
orca plugin uninstall piaoyangguohai1.wxkit

# 2. Remove ~/.config/wxkit while keeping your archived Markdown articles:
wxkit uninstall --yes

# (Optional) Also delete the default ~/.local/share/wxkit archive:
# Note: custom archive_dir paths outside ~/.local/share/wxkit are NEVER deleted
# unless --purge-custom-archive is also explicitly passed.
wxkit uninstall --purge-data --yes

# 3. Uninstall the CLI binary
uv tool uninstall wxkit
```

---

## Which Tool Should I Install? (4-Tool Companion Matrix)

Each tool in the local Chinese social/knowledge × AI agent suite stays small, single-purpose, and independently installable. **Start with `wxkit`** as the zero-dependency, cross-platform foundation, then add only the macOS or mobile bridges you actually need:

| Tool | Primary Job | Platform & Prerequisites | Install When You Want To… |
|---|---|---|---|
| **[`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)** *(entry point)* | WeChat Official Account (`mp.weixin.qq.com`) web search, clean Markdown + optional `_assets/` image archiver, and unified local CJK SQLite FTS5 search over `content/` | **macOS / Linux / WSL** · Python 3.12+ stdlib only (`dependencies = []`) | Search, fetch, archive, and FTS-query WeChat articles (plus any shared `content/` Markdown collections) from any coding agent or terminal. |
| **[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)** | Xiaohongshu (`小红书`, `xhslink.com` / `xiaohongshu.com`) share-link archiver + native macOS Apple Vision slide/long-image OCR (`xhskit ocr`) | **macOS** · Python 3.12+ + Xcode Command Line Tools (`VNRecognizeTextRequest`) | Archive Xiaohongshu slide/card notes into the shared `content/` FTS5 library, **or** run local Chinese/English OCR (`xhskit ocr ./_assets/<id>`) on images downloaded by `wxkit fetch --save --images`. |
| **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** | Native macOS Share Extension (`com.apple.share-services`) + zip-slip-safe unpacker for desktop WeChat merged chat histories (`合并转发`), links, and files | **macOS** · WeChat for Mac + Xcode Command Line Tools + Orca + Python 3.12+ | Forward desktop WeChat multi-selected group chats, cards, and files into local Orca bots in one click with strict `UNTRUSTED DATA` isolation. |
| **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** | Zero-LLM 1:1 mobile WeChat ClawBot (official Tencent iLink Bot API) ↔ Orca multi-bot bridge with voice, attachments, `Needs you` sync, and WYSIWYS approval cards | **macOS / Linux** · Python 3.12+ + Orca + WeChat iLink ClawBot | Chat with, trigger, and approve your local Orca bots remotely from WeChat on your phone without exposing public ports. |

## Development & Verification

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,wechrss]"
.venv/bin/pytest -v
python3 scripts/check_sanitized.py
orca plugin validate . --json
```

## License

[MIT](LICENSE)
