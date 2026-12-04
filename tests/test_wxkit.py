"""Comprehensive unit and integration tests for wxkit (config, HTTP, WAL+FTS5, CAPTCHA fallback, CLI, MCP)."""

from __future__ import annotations

import gzip
import http.server
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from wxkit.cli import main as cli_main
from wxkit.config import load_config, write_starter_config
from wxkit.fetch import fetch_article
from wxkit.http_client import HttpSession
from wxkit.mcp_server import TOOLS
from wxkit.parser import (
    clean_wechat_url,
    parse_markdown_file,
    parse_wechat_html,
    render_markdown_doc,
)
from wxkit.search import (
    _search_via_bing_html,
    is_captcha_or_antibot,
    parse_sogou_response,
    parse_structured_web_search_text,
    search_wechat,
)
from wxkit.store import ArchiveStore

REPO_ROOT = Path(__file__).resolve().parents[1]

SAMPLE_WECHAT_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta property="og:title" content="存储超级周期深度拆解" />
</head>
<body>
  <h1 id="activity-name">  存储超级周期深度拆解 \ue40aAI算力\ue40b </h1>
  <a id="js_name">半导体观察室</a>
  <script>
    var ct = "1782469800";
    var noise = "should not appear in markdown";
  </script>
  <div id="js_content" style="visibility: visible;">
    <section>
      <h2>一、核心结论</h2>
      <p>全球<strong>HBM与DDR5</strong>需求持续超预期，详见<a href="https://example.com/report">研报原文</a>。</p>
      <p style="display:none">隐藏广告噪音不应出现</p>
      <ul>
        <li>企业级SSD放量</li>
        <li>车规存储芯片涨价</li>
      </ul>
      <table>
        <tr><th>品类</th><th>方向</th></tr>
        <tr><td>HBM3E</td><td>高带宽存储</td></tr>
      </table>
      <pre><code>uv run pytest -q</code></pre>
    </section>
  </div>
  <div id="js_tags">标签区</div>
</body>
</html>
"""


def test_four_layer_config_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    for k in (
        "WXKIT_CONFIG",
        "WXKIT_ARCHIVE_DIR",
        "WXKIT_DB_PATH",
        "WXKIT_WEWE_RSS_URL",
        "WXKIT_WEWE_RSS_AUTH_CODE",
    ):
        monkeypatch.delenv(k, raising=False)

    # Layer 4: Built-in defaults
    cfg_default = load_config()
    assert cfg_default.config_path == (fake_home / ".config" / "wxkit" / "config.toml").resolve()
    assert cfg_default.config_exists is False
    assert cfg_default.archive_dir == (fake_home / ".local" / "share" / "wxkit").resolve()
    assert cfg_default.db_path == (fake_home / ".local" / "share" / "wxkit" / "data" / "wxkit_fts.db").resolve()
    assert cfg_default.wewe_rss_url == "http://127.0.0.1:4000/feeds/all.atom"
    assert cfg_default.wewe_rss_auth_code == ""
    assert cfg_default.is_default_archive_dir() is True

    # Layer 3: User TOML file
    custom_toml = fake_home / ".config" / "wxkit" / "config.toml"
    custom_toml.parent.mkdir(parents=True, exist_ok=True)
    custom_toml.write_text(
        '\n'.join(
            [
                'archive_dir = "~/vault/wechat"',
                'db_path = "~/vault/index/fts.db"',
                'wewe_rss_url = "http://127.0.0.1:4500/feeds/all.atom"',
                'wewe_rss_auth_code = "toml-token"',
                "connect_timeout = 3.5",
                "read_timeout = 9.0",
            ]
        ),
        encoding="utf-8",
    )
    cfg_toml = load_config()
    assert cfg_toml.config_exists is True
    assert cfg_toml.archive_dir == (fake_home / "vault" / "wechat").resolve()
    assert cfg_toml.db_path == (fake_home / "vault" / "index" / "fts.db").resolve()
    assert cfg_toml.wewe_rss_url == "http://127.0.0.1:4500/feeds/all.atom"
    assert cfg_toml.wewe_rss_auth_code == "toml-token"
    assert cfg_toml.connect_timeout == 3.5
    assert cfg_toml.read_timeout == 9.0
    assert cfg_toml.is_default_archive_dir() is False

    # Layer 2: Environment variable overrides
    env_archive = tmp_path / "env_archive"
    env_db = tmp_path / "env_db" / "custom.db"
    alt_cfg = tmp_path / "alt_config.toml"
    write_starter_config(alt_cfg, archive_dir=str(tmp_path / "ignored_by_env"))
    monkeypatch.setenv("WXKIT_CONFIG", str(alt_cfg))
    monkeypatch.setenv("WXKIT_ARCHIVE_DIR", str(env_archive))
    monkeypatch.setenv("WXKIT_DB_PATH", str(env_db))
    monkeypatch.setenv("WXKIT_WEWE_RSS_URL", "http://127.0.0.1:4999/feeds/all.atom")
    monkeypatch.setenv("WXKIT_WEWE_RSS_AUTH_CODE", "env-token")

    cfg_env = load_config()
    assert cfg_env.config_path == alt_cfg.resolve()
    assert cfg_env.archive_dir == env_archive.resolve()
    assert cfg_env.db_path == env_db.resolve()
    assert cfg_env.wewe_rss_url == "http://127.0.0.1:4999/feeds/all.atom"
    assert cfg_env.wewe_rss_auth_code == "env-token"

    # Layer 1: Explicit CLI / caller arguments override env & TOML
    cli_archive = tmp_path / "cli_archive"
    cli_db = tmp_path / "cli_archive" / "override.db"
    cfg_cli = load_config(
        archive_dir=cli_archive,
        db_path=cli_db,
        wewe_rss_url="http://127.0.0.1:5000/rss",
        wewe_rss_auth_code="",
    )
    assert cfg_cli.archive_dir == cli_archive.resolve()
    assert cfg_cli.db_path == cli_db.resolve()
    assert cfg_cli.wewe_rss_url == "http://127.0.0.1:5000/rss"
    assert cfg_cli.wewe_rss_auth_code == ""


def test_http_session_keepalive_gzip_and_captcha_redirect_shortcircuit() -> None:
    accepted_sockets: list[int] = []
    captcha_page_hits = 0

    class _KeepAliveHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            return

        def do_GET(self) -> None:
            nonlocal captcha_page_hits
            accepted_sockets.append(self.connection.fileno())
            if self.path == "/ok":
                raw = gzip.compress("你好 KeepAlive".encode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif self.path == "/redirect-captcha":
                self.send_response(302)
                self.send_header("Location", "/antispider/?from=test")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path.startswith("/antispider/"):
                captcha_page_hits += 1
                self.send_response(200)
                self.send_header("Content-Length", "7")
                self.end_headers()
                self.wfile.write(b"blocked")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    try:
        with HttpSession(connect_timeout=2.0, read_timeout=4.0) as sess:
            u1, t1 = sess.get_text(f"http://127.0.0.1:{port}/ok")
            u2, t2 = sess.get_text(f"http://127.0.0.1:{port}/ok")
            assert t1 == "你好 KeepAlive"
            assert t2 == "你好 KeepAlive"
            assert u1.endswith("/ok") and u2.endswith("/ok")
            # Persistent HTTP/1.1 keep-alive reused the same socket
            assert sess.pooled_connection_count() == 1
            assert len(set(accepted_sockets)) == 1

            # Redirect to /antispider/ must short-circuit immediately without hitting /antispider/
            cap_url, cap_body = sess.get_text(f"http://127.0.0.1:{port}/redirect-captcha")
            assert "/antispider/" in cap_url
            assert cap_body == ""
            assert captcha_page_hits == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_parse_wechat_html_and_atomic_single_file_upsert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed = parse_wechat_html(SAMPLE_WECHAT_HTML, url="http://mp.weixin.qq.com/s/AbCdEf123#rd")
    assert parsed["ok"] is True
    assert parsed["captcha_blocked"] is False
    assert parsed["title"] == "存储超级周期深度拆解 AI算力"
    assert parsed["account"] == "半导体观察室"
    assert parsed["date"] == "2026-06-26"
    assert parsed["url"] == "https://mp.weixin.qq.com/s/AbCdEf123"

    body = parsed["body"]
    assert "## 一、核心结论" in body
    assert "**HBM与DDR5**" in body
    assert "[研报原文](https://example.com/report)" in body
    assert "- 企业级SSD放量" in body
    assert "| HBM3E | 高带宽存储 |" in body
    assert "uv run pytest -q" in body
    assert "should not appear in markdown" not in body
    assert "隐藏广告噪音不应出现" not in body

    # Verify CAPTCHA gate refusal + migrated account 1-hop follow + atomic O(1) save without full scan
    captcha_html = "<html><body><div>环境异常，完成验证后即可继续访问 wappoc_appmsgcaptcha</div></body></html>"
    blocked = parse_wechat_html(captcha_html, url="https://mp.weixin.qq.com/s/blocked")
    assert blocked["ok"] is False
    assert blocked["captcha_blocked"] is True

    migrated_html = """<html><head><title>账号已迁移</title></head><body>
    <script>var transferTargetLink = 'http://mp.weixin.qq.com/s/NewTarget99';</script>
    </body></html>"""

    calls: list[str] = []

    def fake_get(url: str, _timeout: int) -> tuple[str, str]:
        calls.append(url)
        if "OldLink" in url:
            return url, migrated_html
        return url, SAMPLE_WECHAT_HTML

    store = ArchiveStore(tmp_path)
    # Forbid full directory scanning during single-article `fetch --save`
    monkeypatch.setattr(
        store,
        "_scan_markdown_disk",
        lambda: (_ for _ in ()).throw(AssertionError("save_article_markdown must not scan whole archive")),
    )
    res = fetch_article("https://mp.weixin.qq.com/s/OldLink", save=True, store=store, http_getter=fake_get)
    assert res["ok"] is True
    assert len(calls) == 2
    assert res["saved_path"] is not None
    saved = Path(res["saved_path"])
    assert saved.is_file()

    re_parsed = parse_markdown_file(saved, content_root=store.content_dir)
    assert re_parsed["title"] == "存储超级周期深度拆解 AI算力"
    assert re_parsed["account"] == "半导体观察室"
    assert re_parsed["url"] == "https://mp.weixin.qq.com/s/NewTarget99"

    # Immediately searchable via WAL-backed FTS5
    hit = store.query("高带宽存储 DDR5")
    assert hit["ok"] is True
    assert hit["count"] == 1
    assert hit["results"][0]["account"] == "半导体观察室"


def test_sqlite_wal_pragmas_incremental_indexing_and_cjk_search(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content_dir = tmp_path / "content"
    (content_dir / "硬件深读").mkdir(parents=True)
    legacy_md = (
        "# 存储芯片供需格局梳理\n\n"
        "> 来源: 硬件深读\n"
        "> 链接: https://mp.weixin.qq.com/s/SharedId001\n"
        "> 发布: 2026-06-26 18:30\n\n"
        "---\n\n"
        "服务器DDR5与HBM算力需求激增，高带宽存储持续扩产。\n"
    )
    md_file_1 = content_dir / "硬件深读" / "2026-06-26-存储芯片供需格局梳理.md"
    md_file_1.write_text(legacy_md, encoding="utf-8")

    (content_dir / "生信前沿").mkdir(parents=True)
    yaml_md = render_markdown_doc(
        title="单细胞空间转录组最新综述",
        account="生信前沿",
        date="2026-07-02",
        url="https://mp.weixin.qq.com/s/BioInfo777",
        body="本文评述Visium HD与Stereo-seq在发育生物学中的应用。存货储蓄无关词测试。",
    )
    md_file_2 = content_dir / "生信前沿" / "2026-07-02-单细胞空间转录组最新综述.md"
    md_file_2.write_text(yaml_md, encoding="utf-8")

    # Simulated read-only wewe-rss.db
    wewe_dir = tmp_path / "wewe-rss" / "data"
    wewe_dir.mkdir(parents=True)
    wewe_db = wewe_dir / "wewe-rss.db"
    conn = sqlite3.connect(str(wewe_db))
    conn.executescript(
        """
        CREATE TABLE feeds (id TEXT PRIMARY KEY, mp_name TEXT, mp_intro TEXT, status INTEGER);
        CREATE TABLE articles (id TEXT PRIMARY KEY, mp_id TEXT, title TEXT, publish_time INTEGER);
        INSERT INTO feeds VALUES ('MP_1', '硬件深读', '硬科技研究', 1);
        INSERT INTO feeds VALUES ('MP_2', '宏观笔记', '全球宏观观察', 1);
        INSERT INTO articles VALUES ('SharedId001', 'MP_1', '存储芯片供需格局梳理', 1782469800);
        INSERT INTO articles VALUES ('DbOnly002', 'MP_2', '全球利率周期下的资产配置', 1782383400);
        """
    )
    conn.commit()
    conn.close()
    before_bytes = wewe_db.read_bytes()

    store = ArchiveStore(tmp_path)
    idx1 = store.rebuild_index()
    assert idx1["ok"] is True
    assert idx1["markdown_files"] == 2
    assert idx1["updated_files"] == 2
    assert idx1["skipped_unchanged"] == 0
    assert idx1["wewe_db_records"] == 2
    assert idx1["merged_with_markdown"] == 1
    assert idx1["wewe_db_only"] == 1
    assert idx1["total_indexed"] == 3
    assert wewe_db.read_bytes() == before_bytes

    # Verify SQLite PRAGMAs (journal_mode=WAL, synchronous=NORMAL=1, busy_timeout=5000)
    fts_conn = store._connect_fts()
    try:
        assert fts_conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert int(fts_conn.execute("PRAGMA synchronous").fetchone()[0]) == 1
        assert int(fts_conn.execute("PRAGMA busy_timeout").fetchone()[0]) == 5000
    finally:
        fts_conn.close()

    # Verify incremental index skips unchanged files completely (0 parses)
    import wxkit.store as store_mod

    parse_calls: list[Path] = []
    real_parse = store_mod.parse_markdown_file

    def tracked_parse(path: Path, content_root: Path | None = None) -> dict[str, str]:
        parse_calls.append(path)
        return real_parse(path, content_root=content_root)

    monkeypatch.setattr(store_mod, "parse_markdown_file", tracked_parse)

    idx2 = store.rebuild_index()
    assert idx2["updated_files"] == 0
    assert idx2["skipped_unchanged"] == 2
    assert len(parse_calls) == 0

    # Add 1 new Markdown file -> only that 1 file is parsed
    md_file_3 = content_dir / "生信前沿" / "2026-08-10-虚拟细胞建模进展.md"
    md_file_3.write_text(
        render_markdown_doc(
            title="虚拟细胞建模进展",
            account="生信前沿",
            date="2026-08-10",
            url="https://mp.weixin.qq.com/s/VirtualCell888",
            body="探讨基础模型在单细胞扰动预测中的表现。",
        ),
        encoding="utf-8",
    )
    idx3 = store.rebuild_index()
    assert idx3["updated_files"] == 1
    assert idx3["skipped_unchanged"] == 2
    assert idx3["total_indexed"] == 4
    assert len(parse_calls) == 1

    # Remove md_file_3 -> removed_files == 1, 0 parses
    parse_calls.clear()
    md_file_3.unlink()
    idx4 = store.rebuild_index()
    assert idx4["removed_files"] == 1
    assert idx4["skipped_unchanged"] == 2
    assert idx4["total_indexed"] == 3
    assert len(parse_calls) == 0

    # Test 2-char Chinese substring query ("存储") — matches "存储芯片", NOT "存货储蓄"
    q_cjk2 = store.query("存储")
    assert q_cjk2["count"] == 1
    assert q_cjk2["results"][0]["account"] == "硬件深读"
    assert q_cjk2["results"][0]["has_fulltext"] is True

    # Test mixed Chinese + English query ("空间转录组 Visium")
    q_mix = store.query("空间转录组 Visium")
    assert q_mix["count"] == 1
    assert q_mix["results"][0]["account"] == "生信前沿"

    # Test DB-only historical record search ("利率周期")
    q_db = store.query("利率周期")
    assert q_db["count"] == 1
    assert q_db["results"][0]["account"] == "宏观笔记"
    assert q_db["results"][0]["has_fulltext"] is False

    # Test OR query & date filter
    q_or = store.query("利率周期 OR 单细胞")
    assert q_or["count"] == 2
    q_since = store.query("利率周期 OR 单细胞", since="2026-07-01")
    assert q_since["count"] == 1
    assert q_since["results"][0]["account"] == "生信前沿"


def test_captcha_detection_and_clean_web_fallback() -> None:
    sogou_captcha_html = (
        '<html><head><title>搜狗搜索</title></head>'
        '<body><img id="seccodeImage" src="/antispider/util/seccode.php"/>请输入验证码</body></html>'
    )
    assert is_captcha_or_antibot("https://weixin.sogou.com/antispider/?from=...", sogou_captcha_html) is True

    sogou_calls = 0
    fallback_called = False

    def fake_sogou(_url: str, _timeout: int) -> tuple[str, str]:
        nonlocal sogou_calls
        sogou_calls += 1
        return "https://weixin.sogou.com/antispider/?from=%2fweixin", sogou_captcha_html

    def fake_fallback(query: str, limit: int) -> list[dict[str, str]]:
        nonlocal fallback_called
        fallback_called = True
        sample = (
            f"1. {query}深度研报 — https://mp.weixin.qq.com/s/Fallback111\n"
            "2026-11-20 行业供需拐点已至。\n"
        )
        return parse_structured_web_search_text(sample, limit=limit)

    res = search_wechat("存储芯片", limit=5, sogou_fetcher=fake_sogou, fallback_searcher=fake_fallback)
    assert res["ok"] is True
    assert sogou_calls == 1  # Zero retry loops on CAPTCHA
    assert res["captcha_blocked"] is True
    assert res["fallback_used"] is True
    assert fallback_called is True
    assert res["count"] == 1
    assert res["results"][0]["url"] == "https://mp.weixin.qq.com/s/Fallback111"
    assert res["results"][0]["date"] == "2026-11-20"

    # Sogou Next.js Flight SSR parsing
    flight_item = json.dumps(
        {
            "isIweixin": True,
            "title": "全球\ue40a存储芯片\ue40b百强",
            "summary": "详细梳理DRAM与NAND产业链",
            "authorName": "芯片智库",
            "publishTime": "2026-11-16",
            "jumpUrl": "http://mp.weixin.qq.com/s?__biz=MzA1&mid=100&idx=1&sn=abc123#rd",
        },
        ensure_ascii=False,
    )
    flight_html = f"<script>self.__next_f.push([1,{json.dumps(flight_item, ensure_ascii=False)}])</script>"
    parsed = parse_sogou_response("https://www.sogou.com/iweixin?query=x", flight_html, limit=5)
    assert parsed["ok"] is True
    assert parsed["captcha_blocked"] is False
    assert parsed["results"][0]["title"] == "全球存储芯片百强"
    assert parsed["results"][0]["account"] == "芯片智库"
    assert parsed["results"][0]["url"] == "https://mp.weixin.qq.com/s?__biz=MzA1&mid=100&idx=1&sn=abc123"

    # Classic Sogou HTML + Bing HTML fallback parsing + URL timestamp preservation
    classic_html = """
    <html><body><ul class="news-list">
      <li>
        <div class="txt-box">
          <h3><a href="http://mp.weixin.qq.com/s/Classic999">经典版<em>搜索</em>标题</a></h3>
          <p class="txt-info">这里是经典版摘要片段</p>
          <div class="s-p"><span class="all-time-y2">经典公众号</span>
          <script>document.write(timeConvert('1782469800'))</script></div>
        </div>
      </li>
    </ul></body></html>
    """
    classic_parsed = parse_sogou_response("https://weixin.sogou.com/weixin?type=2&query=x", classic_html, limit=5)
    assert classic_parsed["ok"] is True
    assert classic_parsed["results"][0]["url"] == "https://mp.weixin.qq.com/s/Classic999"

    bing_html = """
    <html><body>
      <li class="b_algo">
        <h2><a href="https://mp.weixin.qq.com/s/BingHit001">单细胞图谱进展 - 微信公众平台</a></h2>
        <p>2026-09-15 最新单细胞多组学方法评述。</p>
      </li>
    </body></html>
    """
    bing_hits = _search_via_bing_html("单细胞", limit=5, http_getter=lambda _u, _t: ("https://www.bing.com/search", bing_html))
    assert len(bing_hits) == 1
    assert bing_hits[0]["title"] == "单细胞图谱进展"
    assert bing_hits[0]["date"] == "2026-09-15"

    sogou_sig_url = "http://mp.weixin.qq.com/s?src=11&timestamp=1796230060&ver=7124&signature=abc123&amp;new=1#rd"
    assert "&timestamp=1796230060" in clean_wechat_url(sogou_sig_url)


def test_wewe_rss_atom_sync_and_offline_graceful(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    atom_xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>WeWe-RSS</title>
      <entry>
        <title>今日算力观察</title>
        <link href="https://mp.weixin.qq.com/s/SyncEntry01"/>
        <author><name>算力研究组</name></author>
        <published>{now_iso}</published>
        <content type="html">&lt;div id="js_content"&gt;&lt;p&gt;高速光模块最新进展。&lt;/p&gt;&lt;/div&gt;</content>
      </entry>
    </feed>
    """.encode("utf-8")

    sync_ok = store.sync_wewe_rss(http_getter=lambda _u, _h, _t: atom_xml)
    assert sync_ok["ok"] is True
    assert sync_ok["saved_new"] == 1
    hit = store.query("光模块")
    assert hit["count"] == 1
    assert hit["results"][0]["account"] == "算力研究组"

    offline = store.sync_wewe_rss(feed_url="http://127.0.0.1:9/feeds/all.atom")
    assert offline["ok"] is False
    assert offline["reachable"] is False


def test_mcp_tool_sanitization_and_stdio_protocols(tmp_path: Path) -> None:
    expected_tools = {"wx_search", "wx_fetch", "wx_query_local", "wx_list_accounts", "wx_sync"}
    assert {t["name"] for t in TOOLS} == expected_tools
    tools_serialized = json.dumps(TOOLS, ensure_ascii=False)
    assert "/Users/" not in tools_serialized
    assert "/home/" not in tools_serialized

    store = ArchiveStore(tmp_path)
    store.save_article_markdown(
        title="MCP端到端检索测试",
        account="测试号",
        date="2026-12-01",
        url="https://mp.weixin.qq.com/s/McpTest01",
        body="验证MCP工具wx_query_local与wx_list_accounts正常工作。",
    )

    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "wx_query_local", "arguments": {"terms": "端到端检索"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "wx_list_accounts", "arguments": {}},
        },
    ]
    stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs) + "\n"
    env = {**os.environ, "WXKIT_ARCHIVE_DIR": str(tmp_path)}
    proc = subprocess.run(
        [sys.executable, "-m", "wxkit", "mcp"],
        input=stdin_payload,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
        timeout=10,
        check=True,
    )
    lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert len(lines) == 4
    assert lines[0]["result"]["serverInfo"]["name"] == "wxkit"
    assert {t["name"] for t in lines[1]["result"]["tools"]} == expected_tools
    assert json.loads(lines[2]["result"]["content"][0]["text"])["count"] == 1
    assert json.loads(lines[3]["result"]["content"][0]["text"])["count"] == 1

    # Also test Content-Length framed stdio
    init_msg = json.dumps(
        {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    ).encode("utf-8")
    framed_in = f"Content-Length: {len(init_msg)}\r\n\r\n".encode("ascii") + init_msg
    proc_framed = subprocess.run(
        [sys.executable, "-m", "wxkit", "mcp"],
        input=framed_in,
        capture_output=True,
        env=env,
        cwd=str(REPO_ROOT),
        timeout=10,
        check=True,
    )
    assert b"Content-Length:" in proc_framed.stdout


def test_cli_init_mcp_config_doctor_and_safe_uninstall(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    for k in ("WXKIT_CONFIG", "WXKIT_ARCHIVE_DIR", "WXKIT_DB_PATH"):
        monkeypatch.delenv(k, raising=False)

    # 1. `wxkit init` with default archive_dir
    rc = cli_main(["init", "--json"])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["ok"] is True
    assert (fake_home / ".config" / "wxkit" / "config.toml").is_file()
    assert (fake_home / ".local" / "share" / "wxkit" / "content").is_dir()
    assert (fake_home / ".local" / "share" / "wxkit" / "data" / "wxkit_fts.db").is_file()

    # 2. `wxkit mcp-config` across all client targets
    for client in ("json", "orca", "claude", "codex"):
        assert cli_main(["mcp-config", "--client", client]) == 0
        txt = capsys.readouterr().out
        assert "wxkit" in txt
        if client == "json":
            parsed_json = json.loads(txt)
            assert parsed_json["mcpServers"]["wxkit"]["args"] == ["mcp"]

    # 3. `wxkit doctor --json`
    assert cli_main(["doctor", "--json"]) == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["ok"] is True
    for check_name in ("python", "config", "archive", "sqlite_fts5", "mcp_server"):
        assert doc_out["checks"][check_name]["ok"] is True
    assert doc_out["checks"]["sqlite_fts5"]["journal_mode"] == "wal"

    # 4. `wxkit uninstall` refuses non-TTY without `--yes`
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert cli_main(["uninstall", "--json"]) == 1
    _ = capsys.readouterr()

    # 5. `wxkit uninstall --yes` removes config dir while preserving default archive data
    assert cli_main(["uninstall", "--yes", "--json"]) == 0
    un1 = json.loads(capsys.readouterr().out)
    assert un1["ok"] is True
    assert not (fake_home / ".config" / "wxkit").exists()
    assert (fake_home / ".local" / "share" / "wxkit").is_dir()

    # 6. `wxkit uninstall --purge-data --yes` removes default `~/.local/share/wxkit`
    assert cli_main(["init", "--json"]) == 0
    _ = capsys.readouterr()
    assert cli_main(["uninstall", "--purge-data", "--yes", "--json"]) == 0
    un2 = json.loads(capsys.readouterr().out)
    assert un2["ok"] is True
    assert not (fake_home / ".local" / "share" / "wxkit").exists()

    # 7. SAFETY GATE: Custom `archive_dir` outside default MUST NOT be deleted by `--purge-data --yes`
    #    unless `--purge-custom-archive` is also passed!
    obsidian_vault = fake_home / "Documents" / "ObsidianVault" / "WeChat"
    assert cli_main(["init", "--archive-dir", str(obsidian_vault), "--json"]) == 0
    _ = capsys.readouterr()
    precious_note = obsidian_vault / "content" / "keep.md"
    precious_note.write_text("# Keep me\n", encoding="utf-8")

    assert cli_main(["uninstall", "--purge-data", "--yes", "--json"]) == 0
    un_custom = json.loads(capsys.readouterr().out)
    assert un_custom["ok"] is True
    assert obsidian_vault.is_dir()
    assert precious_note.is_file()
    assert str(obsidian_vault.resolve()) in un_custom["preserved"]


def test_sanitization_scanner_passes_repo_and_catches_leaks() -> None:
    spec = importlib.util.spec_from_file_location(
        "check_sanitized",
        REPO_ROOT / "scripts" / "check_sanitized.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    count, violations = mod.scan_repository(REPO_ROOT)
    assert count >= 15
    assert violations == []

    assert mod.scan_line("path = '/Users/" + "jdoe/secret'") != []
    assert mod.scan_line("path = '/Users/alice/example'") == []
    assert mod.scan_line('url = "https://pypi.tuna.' + 'tsinghua.edu.cn/simple"', rel_name="pyproject.toml") != []


def test_thin_skill_structure_and_line_budget() -> None:
    skill_path = REPO_ROOT / "skills" / "wxkit" / "SKILL.md"
    assert skill_path.is_file()
    content = skill_path.read_text(encoding="utf-8")
    lines = content.splitlines()
    assert len(lines) <= 150
    assert content.startswith("---\n")
    assert "\nname: wxkit\n" in content
    assert "\ndescription: " in content
    for subcmd in ("wxkit query", "wxkit fetch", "wxkit search", "wxkit accounts", "wxkit doctor", "wxkit --help"):
        assert subcmd in content
