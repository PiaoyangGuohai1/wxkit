"""Fetch a `mp.weixin.qq.com` article and convert to clean Markdown (stdlib only)."""

from __future__ import annotations

import urllib.error
import urllib.parse
from typing import Any, Callable

from .config import WxkitConfig, load_config
from .http_client import IPHONE_SAFARI_UA, HttpSession, get_shared_session
from .parser import clean_wechat_url, parse_wechat_html, render_markdown_doc
from .store import ArchiveStore


def _make_article_getter(
    session: HttpSession,
    *,
    connect_timeout: float,
    read_timeout: float,
) -> Callable[[str, int], tuple[str, str]]:
    def _get(url: str, timeout: int = 15) -> tuple[str, str]:
        effective_read = min(float(timeout), read_timeout) if timeout > 0 else read_timeout
        return session.get_text(
            url,
            headers={
                "User-Agent": IPHONE_SAFARI_UA,
                "Referer": "https://mp.weixin.qq.com/",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
            connect_timeout=connect_timeout,
            read_timeout=effective_read,
        )

    return _get


def fetch_article(
    url: str,
    *,
    save: bool = False,
    store: ArchiveStore | None = None,
    config: WxkitConfig | None = None,
    session: HttpSession | None = None,
    http_getter: Callable[[str, int], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Fetch a `mp.weixin.qq.com` article URL into clean YAML-frontmatter Markdown."""
    norm_url = clean_wechat_url(url)
    parsed_u = urllib.parse.urlsplit(norm_url)
    if not norm_url or "mp.weixin.qq.com" not in parsed_u.netloc.lower():
        return {
            "ok": False,
            "url": norm_url,
            "error": "Expected a valid mp.weixin.qq.com article URL.",
        }

    cfg = config or (store.config if store is not None else load_config())
    http = session or get_shared_session(
        connect_timeout=cfg.connect_timeout,
        read_timeout=cfg.read_timeout,
    )
    getter = http_getter or _make_article_getter(
        http,
        connect_timeout=cfg.connect_timeout,
        read_timeout=cfg.read_timeout,
    )

    try:
        final_url, html_text = getter(norm_url, int(cfg.read_timeout))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "ok": False,
            "url": norm_url,
            "error": f"HTTP fetch failed: {exc}",
        }

    parsed = parse_wechat_html(html_text, url=final_url or norm_url)

    # Follow one hop if account migrated and provided `transferTargetLink`
    if not parsed.get("ok") and parsed.get("migrated_to"):
        mig_url = str(parsed["migrated_to"])
        try:
            final_url2, html_text2 = getter(mig_url, int(cfg.read_timeout))
            parsed = parse_wechat_html(html_text2, url=final_url2 or mig_url)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return {
                "ok": False,
                "url": mig_url,
                "error": f"Migrated article fetch failed: {exc}",
            }

    if not parsed.get("ok"):
        return parsed

    markdown = render_markdown_doc(
        title=parsed["title"],
        account=parsed["account"],
        date=parsed["date"],
        url=parsed["url"],
        body=parsed["body"],
    )

    result: dict[str, Any] = {
        "ok": True,
        "captcha_blocked": False,
        "title": parsed["title"],
        "account": parsed["account"],
        "date": parsed["date"],
        "url": parsed["url"],
        "body": parsed["body"],
        "markdown": markdown,
        "saved_path": None,
    }

    if save:
        archive = store or ArchiveStore(config=cfg)
        saved_path = archive.save_article_markdown(
            title=parsed["title"],
            account=parsed["account"],
            date=parsed["date"],
            url=parsed["url"],
            body=parsed["body"],
        )
        result["saved_path"] = str(saved_path)

    return result
