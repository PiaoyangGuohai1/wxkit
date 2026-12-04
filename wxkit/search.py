"""Full-web WeChat Official Account search (Sogou vertical + clean web fallback, never bypassing CAPTCHAs)."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
from typing import Any, Callable

from .config import WxkitConfig, load_config
from .http_client import DESKTOP_UA, HttpSession, get_shared_session, is_captcha_url
from .parser import clean_text, clean_wechat_url, format_cn_date

_CAPTCHA_HTML_MARKERS = (
    "seccodeImage",
    "请输入验证码",
    "访问过于频繁",
    "安全验证",
    "完成验证后即可继续访问",
    "cf-turnstile",
    "g-recaptcha",
    "h-captcha",
    "verify you are human",
)


def is_captcha_or_antibot(final_url: str, html_text: str) -> bool:
    """Detect anti-bot / CAPTCHA gates without ever attempting to solve or bypass them."""
    if is_captcha_url(final_url):
        return True
    sample = (html_text or "")[:40000]
    lower = sample.lower()
    for mk in _CAPTCHA_HTML_MARKERS:
        if mk.lower() in lower:
            if "mp.weixin.qq.com/s" not in sample and "news-list" not in sample:
                return True
    return False


def _make_session_getter(
    session: HttpSession,
    *,
    connect_timeout: float,
    read_timeout: float,
) -> Callable[[str, int], tuple[str, str]]:
    def _get(url: str, timeout: int = 12) -> tuple[str, str]:
        effective_read = min(float(timeout), read_timeout) if timeout > 0 else read_timeout
        return session.get_text(
            url,
            headers={
                "User-Agent": DESKTOP_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            connect_timeout=connect_timeout,
            read_timeout=effective_read,
        )

    return _get


def is_permanent_wechat_url(url: str) -> bool:
    """Return True if `url` is a permanent WeChat `/s/<id>` or `__biz=`/`sn=` article URL."""
    u = clean_wechat_url(url)
    if not u:
        return False
    parsed = urllib.parse.urlsplit(u)
    if (parsed.hostname or "").lower() != "mp.weixin.qq.com":
        return False
    if re.match(r"^/s/[A-Za-z0-9_-]+$", parsed.path):
        return True
    qs = urllib.parse.parse_qs(parsed.query)
    return bool(qs.get("__biz") or qs.get("sn"))


def _ensure_permanent_field(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        entry = dict(item)
        if "permanent" not in entry:
            entry["permanent"] = is_permanent_wechat_url(str(entry.get("url") or ""))
        else:
            entry["permanent"] = bool(entry["permanent"])
        normalized.append(entry)
    return normalized


def _parse_sogou_next_flight(html_text: str, limit: int) -> list[dict[str, Any]]:
    """Parse Sogou's Next.js SSR `www.sogou.com/iweixin` Flight data."""
    chunks: list[str] = []
    for m in re.finditer(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', html_text, re.S):
        try:
            chunks.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            continue
    if not chunks:
        return []

    payload = "".join(chunks)
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    decoder = json.JSONDecoder()
    key_re = re.compile(r'"jumpUrl"\s*:\s*"')
    pos = 0
    while len(results) < limit:
        km = key_re.search(payload, pos)
        if not km:
            break
        idx = km.start()
        brace_pos = payload.rfind("{", max(0, idx - 4000), idx)
        pos = km.end()
        if brace_pos == -1:
            continue

        candidates: list[int] = []
        c_pos = payload.find("{", max(0, idx - 4000), idx)
        while c_pos != -1 and c_pos < idx:
            candidates.append(c_pos)
            c_pos = payload.find("{", c_pos + 1, idx)

        parsed_obj: dict[str, Any] | None = None
        for cur in reversed(candidates):
            try:
                obj, end_idx = decoder.raw_decode(payload, cur)
                if isinstance(obj, dict) and end_idx > idx and "jumpUrl" in obj:
                    parsed_obj = obj
                    pos = max(pos, end_idx)
                    break
            except json.JSONDecodeError:
                continue

        if not parsed_obj:
            continue

        raw_url = str(parsed_obj.get("jumpUrl") or parsed_obj.get("url") or "")
        url = clean_wechat_url(raw_url)
        if not url or "mp.weixin.qq.com" not in url or url in seen_urls:
            continue
        seen_urls.add(url)

        title = clean_text(re.sub(r"<[^>]+>", "", str(parsed_obj.get("title") or ""))).strip()
        account = clean_text(str(parsed_obj.get("authorName") or parsed_obj.get("showname") or "")).strip()
        date_str = format_cn_date(parsed_obj.get("publishTime") or parsed_obj.get("date") or "")
        snippet = clean_text(
            re.sub(r"<[^>]+>", "", str(parsed_obj.get("summary") or parsed_obj.get("content") or ""))
        ).strip()
        snippet = re.sub(r"\s+", " ", snippet)

        results.append(
            {
                "title": title or "Untitled",
                "account": account,
                "date": date_str,
                "snippet": snippet[:280],
                "url": url,
                "permanent": is_permanent_wechat_url(url),
                "source": "sogou",
            }
        )

    return results


def _parse_sogou_classic_html(html_text: str, limit: int) -> list[dict[str, Any]]:
    """Parse classic `weixin.sogou.com` `<ul class="news-list">` HTML."""
    ul_m = re.search(r'<ul\b[^>]*class=["\'][^"\']*news-list[^"\']*["\'][^>]*>(.*?)</ul>', html_text, re.S)
    if not ul_m:
        return []
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for li_m in re.finditer(r"<li\b[^>]*>(.*?)</li>", ul_m.group(1), re.S):
        if len(results) >= limit:
            break
        block = li_m.group(1)
        h3_m = re.search(r"<h3[^>]*>\s*<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", block, re.S)
        if not h3_m:
            continue
        href = re.sub(r"&(?:amp|#0*38|#x0*26);", "&", h3_m.group(1).strip(), flags=re.IGNORECASE)
        if href.startswith("/"):
            href = "https://weixin.sogou.com" + href
        url = clean_wechat_url(href) if "mp.weixin.qq.com" in href else href
        if url in seen:
            continue
        seen.add(url)
        title = clean_text(re.sub(r"<[^>]+>", "", h3_m.group(2))).strip()
        snip_m = re.search(r'<p\b[^>]*class=["\']txt-info["\'][^>]*>(.*?)</p>', block, re.S)
        snippet = clean_text(re.sub(r"<[^>]+>", "", snip_m.group(1))).strip() if snip_m else ""
        acc_m = re.search(r'<span\b[^>]*class=["\']all-time-y2["\'][^>]*>(.*?)</span>', block, re.S) or re.search(
            r'<a\b[^>]*class=["\']account["\'][^>]*>(.*?)</a>', block, re.S
        )
        account = clean_text(re.sub(r"<[^>]+>", "", acc_m.group(1))).strip() if acc_m else ""
        ts_m = re.search(r"timeConvert\(['\"](\d+)['\"]\)", block)
        date_str = format_cn_date(ts_m.group(1)) if ts_m else ""
        results.append(
            {
                "title": title or "Untitled",
                "account": account,
                "date": date_str,
                "snippet": re.sub(r"\s+", " ", snippet)[:280],
                "url": url,
                "permanent": is_permanent_wechat_url(url),
                "source": "sogou",
            }
        )
    return results


def parse_sogou_response(final_url: str, html_text: str, limit: int = 10) -> dict[str, Any]:
    """Parse Sogou WeChat search response, detecting CAPTCHA gates cleanly."""
    if is_captcha_or_antibot(final_url, html_text):
        return {
            "ok": False,
            "captcha_blocked": True,
            "results": [],
            "error": "Sogou WeChat search returned anti-bot/CAPTCHA challenge; falling back without bypassing.",
        }

    items = _parse_sogou_next_flight(html_text, limit=limit)
    if not items:
        items = _parse_sogou_classic_html(html_text, limit=limit)

    return {
        "ok": True,
        "captcha_blocked": False,
        "results": items[:limit],
    }


def parse_structured_web_search_text(text: str, limit: int = 10) -> list[dict[str, Any]]:
    """Parse structured text search snippets (`Title:/URL:` or Markdown/numbered lists) into result dicts."""
    raw = (text or "").strip()
    if not raw:
        return []

    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    for m_kv in re.finditer(
        r"Title:\s*(?P<title>[^\n]+)\nURL:\s*(?P<url>https?://mp\.weixin\.qq\.com/[^\s<>\"']+)\n(?:The page says:\s*(?P<snip>[^\n]+))?",
        raw,
    ):
        if len(results) >= limit:
            return results
        url = clean_wechat_url(m_kv.group("url").rstrip(").,;]"))
        if not url or url in seen:
            continue
        seen.add(url)
        snip = clean_text(m_kv.group("snip") or "").strip()
        dm = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", snip)
        results.append(
            {
                "title": clean_text(m_kv.group("title")).strip() or "Untitled",
                "account": "",
                "date": dm.group(1) if dm else "",
                "snippet": re.sub(r"\s+", " ", snip)[:280],
                "url": url,
                "permanent": is_permanent_wechat_url(url),
                "source": "web_fallback:text",
            }
        )

    blocks = re.split(r"\n\s*\n", raw)
    for blk in blocks:
        if len(results) >= limit:
            break
        lines = [ln.strip() for ln in blk.strip().splitlines() if ln.strip()]
        if not lines:
            continue
        first = re.sub(r"^\d+\.\s*", "", lines[0])
        md_m = re.search(r"\[([^\]]+)\]\((https?://mp\.weixin\.qq\.com/[^\s)]+)\)", blk)
        if md_m:
            title = clean_text(md_m.group(1)).strip()
            raw_url = md_m.group(2)
        else:
            m_url = re.search(r"(https?://mp\.weixin\.qq\.com/[^\s<>\"']+)", first)
            if m_url:
                title = first[: m_url.start()].strip(" —–-·|")
                raw_url = m_url.group(1)
            else:
                m_url2 = re.search(r"(https?://mp\.weixin\.qq\.com/[^\s<>\"']+)", blk)
                if not m_url2:
                    continue
                title = re.sub(r"^Title:\s*", "", first).strip()
                raw_url = m_url2.group(1)

        url = clean_wechat_url(raw_url.rstrip(").,;]"))
        if not url or url in seen:
            continue
        seen.add(url)
        snippet_lines = [
            re.sub(r"^The page says:\s*", "", ln)
            for ln in lines[1:]
            if not ln.startswith("URL:")
        ]
        snippet = clean_text(" ".join(snippet_lines)).strip()
        date_m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", blk)
        results.append(
            {
                "title": clean_text(title).strip() or "Untitled",
                "account": "",
                "date": date_m.group(1) if date_m else "",
                "snippet": re.sub(r"\s+", " ", snippet)[:280],
                "url": url,
                "permanent": is_permanent_wechat_url(url),
                "source": "web_fallback:text",
            }
        )
    return results


def _search_via_bing_html(
    query: str,
    limit: int = 10,
    http_getter: Callable[[str, int], tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Pure-stdlib `site:mp.weixin.qq.com` Bing HTML fallback (never bypasses CAPTCHAs)."""
    getter = http_getter or _make_session_getter(
        get_shared_session(),
        connect_timeout=5.0,
        read_timeout=12.0,
    )
    q = urllib.parse.quote(f"site:mp.weixin.qq.com {query}")
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()

    for host in ("https://www.bing.com", "https://cn.bing.com"):
        if len(hits) >= limit:
            break
        url = f"{host}/search?q={q}&count={min(30, max(10, limit * 2))}"
        try:
            final_url, html_text = getter(url, 12)
        except Exception:
            continue
        if is_captcha_or_antibot(final_url, html_text):
            continue

        for m in re.finditer(r'<li\b[^>]*class=["\'][^"\']*b_algo[^"\']*["\'][^>]*>(.*?)</li>', html_text, re.S):
            if len(hits) >= limit:
                break
            blk = m.group(1)
            a_m = re.search(r"<h2[^>]*>\s*<a\b[^>]*href=[\"'](https?://[^\"']+)[\"'][^>]*>(.*?)</a>", blk, re.S)
            if not a_m:
                continue
            raw_href = re.sub(r"&(?:amp|#0*38|#x0*26);", "&", a_m.group(1).strip(), flags=re.IGNORECASE)
            qs_href = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_href).query)
            if qs_href.get("u") and qs_href["u"][0].startswith("a1"):
                b64 = qs_href["u"][0][2:]
                b64 += "=" * (-len(b64) % 4)
                try:
                    raw_href = base64.urlsafe_b64decode(b64).decode("utf-8", errors="replace")
                except Exception:
                    pass
            if "mp.weixin.qq.com" not in raw_href:
                continue
            clean_u = clean_wechat_url(raw_href)
            if clean_u in seen:
                continue
            seen.add(clean_u)
            title = clean_text(re.sub(r"<[^>]+>", "", a_m.group(2))).strip()
            title = re.sub(r"\s*[-_|]\s*微信公众平台.*$", "", title)
            p_m = re.search(r"<p\b[^>]*>(.*?)</p>", blk, re.S)
            snippet = clean_text(re.sub(r"<[^>]+>", "", p_m.group(1))).strip() if p_m else ""
            date_m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", snippet) or re.search(
                r"(\d{4}年\d{1,2}月\d{1,2}日)", snippet
            )
            date_str = format_cn_date(date_m.group(1)) if date_m else ""
            hits.append(
                {
                    "title": title or "Untitled",
                    "account": "",
                    "date": date_str,
                    "snippet": re.sub(r"\s+", " ", snippet)[:280],
                    "url": clean_u,
                    "permanent": is_permanent_wechat_url(clean_u),
                    "source": "web_fallback:bing",
                }
            )
        if hits:
            break
    return hits


def search_wechat(
    query: str,
    *,
    limit: int = 10,
    web_only: bool = False,
    config: WxkitConfig | None = None,
    session: HttpSession | None = None,
    sogou_fetcher: Callable[[str, int], tuple[str, str]] | None = None,
    fallback_searcher: Callable[[str, int], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Search WeChat Official Account articles across the web.

    1. Queries Sogou WeChat vertical search first (unless `web_only=True`).
    2. If Sogou triggers an anti-bot/CAPTCHA gate, immediately sets `captcha_blocked: True`
       without retry loops or CAPTCHA bypass attempts, and falls back to `site:mp.weixin.qq.com`.
    """
    q = (query or "").strip()
    if not q:
        return {
            "ok": False,
            "query": "",
            "count": 0,
            "source": "none",
            "captcha_blocked": False,
            "fallback_used": False,
            "results": [],
            "error": "Search query must not be empty.",
        }

    cfg = config or load_config()
    http = session or get_shared_session(
        connect_timeout=cfg.connect_timeout,
        read_timeout=cfg.read_timeout,
    )
    default_getter = _make_session_getter(
        http,
        connect_timeout=cfg.connect_timeout,
        read_timeout=cfg.read_timeout,
    )

    cap = max(1, min(50, int(limit)))
    getter = sogou_fetcher or default_getter
    fb = fallback_searcher or (lambda sq, slim: _search_via_bing_html(sq, limit=slim, http_getter=default_getter))

    captcha_blocked = False
    sogou_error = ""
    if not web_only:
        sogou_url = (
            f"https://weixin.sogou.com/weixin?type=2&s_from=input"
            f"&query={urllib.parse.quote(q)}&ie=utf8"
        )
        try:
            final_url, html_text = getter(sogou_url, int(cfg.read_timeout))
            parsed = parse_sogou_response(final_url, html_text, limit=cap)
            captcha_blocked = bool(parsed.get("captcha_blocked"))
            if parsed.get("ok") and parsed.get("results"):
                items = _ensure_permanent_field(list(parsed["results"][:cap]))
                return {
                    "ok": True,
                    "query": q,
                    "count": len(items),
                    "source": "sogou",
                    "captcha_blocked": False,
                    "fallback_used": False,
                    "results": items,
                }
            if parsed.get("error"):
                sogou_error = str(parsed["error"])
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            sogou_error = f"Sogou request failed: {exc}"

    fb_items = _ensure_permanent_field(fb(q, cap)[:cap])
    fb_source = fb_items[0]["source"] if fb_items else "web_fallback"
    out: dict[str, Any] = {
        "ok": True,
        "query": q,
        "count": len(fb_items),
        "source": fb_source,
        "captcha_blocked": captcha_blocked,
        "fallback_used": not web_only,
        "results": fb_items,
    }
    if sogou_error:
        out["sogou_note"] = sogou_error
    return out
