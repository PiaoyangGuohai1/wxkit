"""Pure-stdlib MCP (Model Context Protocol) stdio server for WeChat search & archive."""

from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from . import __version__
from .config import WxkitConfig, load_config
from .fetch import fetch_article
from .search import search_wechat
from .store import ArchiveStore

TOOLS: list[dict[str, Any]] = [
    {
        "name": "wx_search",
        "description": (
            "Search WeChat Official Account (`微信公众号`) articles across the web "
            "(Sogou WeChat vertical search with immediate fallback to `site:mp.weixin.qq.com` web search "
            "if Sogou blocks or shows a CAPTCHA; never attempts to solve or bypass CAPTCHAs). "
            "Returns title, account, date, snippet, url, `permanent` boolean (`true` for permanent "
            "`mp.weixin.qq.com` `/s/<id>` or `__biz`/`sn` URLs; `false` for Sogou `/link?url=...` redirects "
            "or temporary signed links — re-run with `web_only=true` before calling `wx_fetch`), "
            "source, and `captcha_blocked` metadata."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keywords (Chinese or English)."},
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 10, max 50).",
                    "default": 10,
                },
                "web_only": {
                    "type": "boolean",
                    "description": "Skip Sogou and query `site:mp.weixin.qq.com` web search directly for permanent `/s/<id>` links.",
                    "default": False,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "wx_fetch",
        "description": (
            "Fetch a `mp.weixin.qq.com` article URL and convert to clean Markdown "
            "(YAML frontmatter with title, account, date, url + clean body preserving `<img>` tags as Markdown image links). "
            "When `save=true`, saves to `<archive_dir>/content/<account>/<YYYY-MM-DD>-<title>.md` "
            "and atomically updates the local SQLite FTS5 index; additionally setting `download_images=true` "
            "downloads article images to `<collection_dir>/_assets/<slug_or_id>/img_XX.<ext>` and rewrites "
            "Markdown image links to relative `./_assets/...` paths."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full `mp.weixin.qq.com` article URL."},
                "save": {
                    "type": "boolean",
                    "description": "Save Markdown to local archive and update FTS5 index.",
                    "default": False,
                },
                "download_images": {
                    "type": "boolean",
                    "description": (
                        "When used with `save=true`, download article images to "
                        "`<collection_dir>/_assets/<slug_or_id>/img_XX.<ext>` and rewrite Markdown links to `./_assets/...`."
                    ),
                    "default": False,
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "wx_query_local",
        "description": (
            "Fast Chinese/English full-text search across the local SQLite FTS5 archive "
            "(indexes saved WeChat Official Account Markdown articles in `<archive_dir>/content/`, "
            "any other Markdown sources placed under `<archive_dir>/content/` such as Xiaohongshu notes "
            "archived by `xhskit`, and optional read-only `wewe-rss.db` metadata)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "terms": {
                    "type": "string",
                    "description": "Search terms (supports Chinese substrings, English tokens, and `OR`).",
                },
                "account": {
                    "type": "string",
                    "description": "Optional exact Official Account or `content/` collection name filter.",
                },
                "since": {
                    "type": "string",
                    "description": "Optional start date filter (`YYYY-MM-DD`).",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 20).",
                    "default": 20,
                },
            },
            "required": ["terms"],
        },
    },
    {
        "name": "wx_list_accounts",
        "description": (
            "List followed and locally archived WeChat Official Accounts — plus any other Markdown collections "
            "indexed under `<archive_dir>/content/` (such as Xiaohongshu notes archived by `xhskit`) — "
            "with full-text Markdown counts, historical metadata counts, total article counts, and latest publish dates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "wx_sync",
        "description": (
            "Incrementally pull recent articles from a locally running WeWe-RSS instance "
            "into `content/` as Markdown and refresh the local SQLite FTS5 index."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "feed_url": {
                    "type": "string",
                    "description": "Optional WeWe-RSS Atom/RSS feed URL override (defaults to configured `wewe_rss_url`).",
                },
                "auth_code": {
                    "type": "string",
                    "description": "Optional WeWe-RSS auth code override (defaults to configured `wewe_rss_auth_code`).",
                },
                "hours": {
                    "type": "integer",
                    "description": "Lookback window in hours (default 168 = 7 days).",
                    "default": 168,
                },
            },
        },
    },
]


def call_tool(
    name: str,
    args: dict[str, Any],
    *,
    config: WxkitConfig | None = None,
) -> dict[str, Any]:
    cfg = config or load_config()
    store = ArchiveStore(config=cfg)

    if name == "wx_search":
        return search_wechat(
            str(args.get("query") or ""),
            limit=int(args.get("limit") or 10),
            web_only=bool(args.get("web_only", False)),
            config=cfg,
        )

    if name == "wx_fetch":
        return fetch_article(
            str(args.get("url") or ""),
            save=bool(args.get("save", False)),
            download_images=bool(args.get("download_images", False)),
            store=store,
            config=cfg,
        )

    if name == "wx_query_local":
        return store.query(
            str(args.get("terms") or ""),
            account=str(args.get("account") or ""),
            since=str(args.get("since") or ""),
            limit=int(args.get("limit") or 20),
        )

    if name == "wx_list_accounts":
        return store.list_accounts()

    if name == "wx_sync":
        raw_feed = args.get("feed_url")
        raw_auth = args.get("auth_code")
        return store.sync_wewe_rss(
            feed_url=str(raw_feed) if raw_feed is not None and str(raw_feed).strip() else None,
            auth_code=str(raw_auth) if raw_auth is not None else None,
            hours=int(args.get("hours") or 168),
        )

    raise ValueError(f"Unknown tool: {name}")


def _read_mcp_message(in_stream: BinaryIO) -> tuple[dict[str, Any] | None, str]:
    """Read one JSON-RPC message supporting BOTH `Content-Length` headers and newline-delimited JSON."""
    while True:
        first = in_stream.readline()
        if not first:
            return None, "jsonl"
        stripped = first.strip()
        if not stripped:
            continue

        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = in_stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = in_stream.read(length)
            return json.loads(body.decode("utf-8")), "framed"

        return json.loads(stripped.decode("utf-8")), "jsonl"


def _write_mcp_message(out_stream: BinaryIO, msg: dict[str, Any], framing: str) -> None:
    raw = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    if framing == "framed":
        out_stream.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    else:
        out_stream.write(raw + b"\n")
    out_stream.flush()


def serve_mcp_stdio(
    *,
    config: WxkitConfig | None = None,
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
) -> int:
    """Run MCP JSON-RPC 2.0 server over stdin/stdout (or custom binary streams)."""
    reader = in_stream if in_stream is not None else sys.stdin.buffer
    writer = out_stream if out_stream is not None else sys.stdout.buffer
    framing = "jsonl"

    while True:
        try:
            req, framing = _read_mcp_message(reader)
        except Exception:
            break
        if req is None:
            break

        method = req.get("method", "")
        msg_id = req.get("id")
        if msg_id is None:
            continue

        try:
            if method == "initialize":
                client_proto = (req.get("params") or {}).get("protocolVersion") or "2024-11-05"
                result: Any = {
                    "protocolVersion": client_proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "wxkit", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                params = req.get("params") or {}
                out = call_tool(
                    str(params.get("name") or ""),
                    dict(params.get("arguments") or {}),
                    config=config,
                )
                is_err = out.get("ok") is False
                result = {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                    "isError": is_err,
                }
            else:
                _write_mcp_message(
                    writer,
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    },
                    framing,
                )
                continue
            _write_mcp_message(writer, {"jsonrpc": "2.0", "id": msg_id, "result": result}, framing)
        except Exception as exc:
            _write_mcp_message(
                writer,
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                            }
                        ],
                        "isError": True,
                    },
                },
                framing,
            )
    return 0
