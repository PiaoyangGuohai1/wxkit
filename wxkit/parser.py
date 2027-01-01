"""WeChat Official Account HTML/Markdown parser and sanitizer (stdlib only)."""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .http_client import is_captcha_url

CN_TZ = timezone(timedelta(hours=8))

_PUA_RE = re.compile(r"[\ue400-\ue4ff\u200b\u200c\u200d\ufeff]")
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\n\r\t]+')
_DIV_TAG_RE = re.compile(r"<(/?)div\b[^>]*>", re.IGNORECASE)
_TINY_DIM_RE = re.compile(r"^\s*(\d+)(?:px)?\s*$", re.IGNORECASE)
_TINY_STYLE_DIM_RE = re.compile(
    r"(?:^|;)\s*(?:width|height)\s*:\s*([0-4])(?:px)?\s*(?:!important)?\s*(?:;|$)",
    re.IGNORECASE,
)
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^\s)]+)\)")

_TRACKING_IMG_MARKERS = (
    "spacer.gif",
    "blank.gif",
    "pixel.gif",
    "clear.gif",
    "1x1.gif",
    "1x1.png",
    "/hm.gif",
    "/beacon",
)

_BODY_END_MARKERS = (
    'id="js_tags"',
    'id="js_sg_bar"',
    'id="js_tags_preview_toast"',
    'id="content_bottom_area"',
    'class="rich_media_area_extra',
)

_DELETED_MARKERS = (
    "该内容已被发布者删除",
    "此内容因违规无法查看",
    "内容已被作者删除",
    "此账号已被屏蔽",
    "参数错误",
)

_WECHAT_CAPTCHA_MARKERS = (
    "wappoc_appmsgcaptcha",
    "secitptpage/verify",
)

_WECHAT_CAPTCHA_TEXT_MARKERS = (
    "完成验证后即可继续访问",
    "去验证",
    "环境异常",
)


def clean_text(val: str) -> str:
    """Unescape HTML entities and strip PUA highlight/zero-width characters."""
    s = html.unescape(val or "")
    s = _PUA_RE.sub("", s)
    return s.replace("\xa0", " ")


def safe_filename(name: str, max_len: int = 80) -> str:
    """Sanitize an account or article title for safe filesystem paths."""
    cleaned = clean_text(name)
    cleaned = _UNSAFE_FILENAME_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:max_len]).strip(" .") or "untitled"


def clean_wechat_url(url: str) -> str:
    """Normalize a WeChat article URL without corrupting query params like `&timestamp=`."""
    u = (url or "").strip()
    if not u:
        return ""
    # Only unescape explicit semicolon-terminated `&amp;` / numeric ampersand entities;
    # full `html.unescape()` corrupts `&timestamp=` into `×tamp=` via legacy HTML5 `&times`!
    u = re.sub(r"&(?:amp|#0*38|#x0*26);", "&", u, flags=re.IGNORECASE)
    u = u.replace("×tamp=", "&timestamp=")
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("http://mp.weixin.qq.com"):
        u = "https://" + u[len("http://") :]
    for frag in ("#rd", "#wechat_redirect"):
        if u.endswith(frag):
            u = u[: -len(frag)]
    u = re.sub(r"(&amp;=)+", "", u)
    return u


def canonical_wechat_id(url: str, fallback_key: str = "") -> str:
    """Compute a stable deduplication key for a WeChat article URL."""
    u = clean_wechat_url(url)
    if not u:
        return fallback_key
    parsed = urllib.parse.urlsplit(u)
    host = parsed.netloc.lower()
    if "mp.weixin.qq.com" in host:
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("sn"):
            mid = qs.get("mid", [""])[0]
            idx = qs.get("idx", [""])[0]
            sn = qs["sn"][0]
            return f"wx:sn:{sn}:{mid}:{idx}"
        m = re.match(r"^/s/([A-Za-z0-9_-]+)$", parsed.path)
        if m:
            return f"wx:short:{m.group(1)}"
    return f"url:{u}"


def article_asset_slug(url: str, *, date: str = "", title: str = "") -> str:
    """Compute a filesystem- and Markdown-safe `<slug_or_id>` directory name under `_assets/`."""
    u = clean_wechat_url(url)
    if u:
        parsed = urllib.parse.urlsplit(u)
        if (parsed.hostname or "").lower() == "mp.weixin.qq.com":
            m = re.match(r"^/s/([A-Za-z0-9_-]+)$", parsed.path)
            if m:
                return m.group(1)[:64]
            qs = urllib.parse.parse_qs(parsed.query)
            sn = (qs.get("sn") or [""])[0].strip()
            if sn and re.match(r"^[A-Za-z0-9_-]+$", sn):
                return sn[:64]

    raw_slug = f"{format_cn_date(date)}-{safe_filename(title, max_len=48)}".strip("-")
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", raw_slug).strip("._-")
    return slug[:64] or "article"


def _extract_img_url(attr_map: dict[str, str]) -> str:
    """Extract a clean HTTP(S) image URL from `<img>` (`data-src` first, then `src`), skipping tracking/empty URLs."""
    for dim_key in ("width", "height", "data-w"):
        m_dim = _TINY_DIM_RE.match(attr_map.get(dim_key, ""))
        if m_dim and int(m_dim.group(1)) <= 4:
            return ""

    if _TINY_STYLE_DIM_RE.search(attr_map.get("style", "")):
        return ""

    for attr_name in ("data-src", "src"):
        raw = (attr_map.get(attr_name) or "").strip()
        if not raw:
            continue
        u = clean_wechat_url(raw)
        if u.startswith("http://mmbiz.qpic.cn/"):
            u = "https://" + u[len("http://") :]
        if not u.startswith(("http://", "https://")):
            continue
        parsed = urllib.parse.urlsplit(u)
        if not parsed.netloc:
            continue
        low_target = f"{parsed.path}?{parsed.query}".lower()
        if any(mk in low_target for mk in _TRACKING_IMG_MARKERS):
            continue
        return u.replace(" ", "%20").replace("(", "%28").replace(")", "%29")

    return ""


def extract_markdown_image_urls(markdown_body: str) -> list[str]:
    """Return unique HTTP(S) image URLs in order of appearance outside fenced code blocks."""
    urls: list[str] = []
    seen: set[str] = set()
    in_fence = False
    for line in (markdown_body or "").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for m in _MD_IMAGE_RE.finditer(line):
            img_u = m.group(2)
            if img_u not in seen:
                seen.add(img_u)
                urls.append(img_u)
    return urls


def rewrite_markdown_image_urls(markdown_body: str, url_map: dict[str, str]) -> str:
    """Rewrite Markdown image links `![alt](remote_url)` to local relative paths outside fenced code blocks."""
    if not markdown_body or not url_map:
        return markdown_body
    out_lines: list[str] = []
    in_fence = False
    for line in markdown_body.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            out_lines.append(line)
            continue
        if in_fence:
            out_lines.append(line)
            continue
        out_lines.append(
            _MD_IMAGE_RE.sub(
                lambda m: f"![{m.group(1)}]({url_map.get(m.group(2), m.group(2))})",
                line,
            )
        )
    return "\n".join(out_lines)


def format_cn_date(ts: int | str | None) -> str:
    """Convert Unix seconds or date string into YYYY-MM-DD (UTC+8)."""
    if ts is None or ts == "":
        return ""
    s = str(ts).strip()
    m_iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m_iso:
        return f"{int(m_iso.group(1)):04d}-{int(m_iso.group(2)):02d}-{int(m_iso.group(3)):02d}"
    m_cn = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日", s)
    if m_cn:
        return f"{int(m_cn.group(1)):04d}-{int(m_cn.group(2)):02d}-{int(m_cn.group(3)):02d}"
    if s.isdigit():
        val = int(s)
        if val > 10_000_000_000:
            val //= 1000
        try:
            return datetime.fromtimestamp(val, tz=CN_TZ).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            return ""
    return ""


class _HTMLToMarkdownConverter(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown converter tuned for WeChat `#js_content`."""

    _SKIP_TAGS = {"script", "style", "noscript", "iframe", "svg", "canvas"}
    _VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
    _BLOCK_TAGS = {
        "p",
        "section",
        "div",
        "article",
        "header",
        "footer",
        "aside",
        "figure",
        "figcaption",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip_depth = 0
        self._in_pre = 0
        self._in_code = 0
        self._blockquote_depth = 0
        self._list_stack: list[list[Any]] = []
        self._link_stack: list[tuple[str, list[str]]] = []
        self._in_table_row = False
        self._row_cells: list[list[str]] = []
        self._current_cell: list[str] | None = None
        self._table_row_index = 0

    def _emit(self, text: str) -> None:
        if not text:
            return
        if self._link_stack:
            self._link_stack[-1][1].append(text)
        elif self._current_cell is not None:
            self._current_cell.append(text)
        else:
            self.out.append(text)

    def _ensure_newline(self, count: int = 1) -> None:
        if self._link_stack or self._current_cell is not None:
            return
        tail = "".join(self.out[-6:])
        existing = len(tail) - len(tail.rstrip("\n"))
        if existing < count:
            self.out.append("\n" * (count - existing))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        style = attr_map.get("style", "").replace(" ", "").lower()
        is_hidden = "display:none" in style or (
            "visibility:hidden" in style and not (t == "img" and attr_map.get("data-src", "").strip())
        )
        if is_hidden:
            if t not in self._VOID_TAGS:
                self._skip_depth += 1
            return

        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(t[1])
            self._ensure_newline(2)
            self._emit("#" * level + " ")
        elif t == "br":
            if self._current_cell is not None:
                self._current_cell.append(" ")
            else:
                self._emit("\n")
        elif t == "hr":
            self._ensure_newline(2)
            self._emit("---\n\n")
        elif t == "pre":
            self._ensure_newline(2)
            self._emit("```\n")
            self._in_pre += 1
        elif t == "code":
            if self._in_pre == 0:
                self._emit("`")
            self._in_code += 1
        elif t in ("strong", "b"):
            if self._in_pre == 0:
                self._emit("**")
        elif t in ("em", "i"):
            if self._in_pre == 0:
                self._emit("*")
        elif t == "blockquote":
            self._ensure_newline(2)
            self._blockquote_depth += 1
            self._emit("> " * self._blockquote_depth)
        elif t in ("ul", "ol"):
            self._ensure_newline(1)
            self._list_stack.append([t, 0])
        elif t == "li":
            self._ensure_newline(1)
            indent = "  " * max(0, len(self._list_stack) - 1)
            if self._list_stack and self._list_stack[-1][0] == "ol":
                self._list_stack[-1][1] += 1
                bullet = f"{self._list_stack[-1][1]}. "
            else:
                bullet = "- "
            self._emit(indent + bullet)
        elif t == "a":
            href = attr_map.get("href", "").strip()
            self._link_stack.append((href, []))
        elif t == "img":
            img_url = _extract_img_url(attr_map)
            if img_url:
                if self._link_stack or self._current_cell is not None:
                    self._emit(f"![]({img_url})")
                else:
                    self._ensure_newline(2)
                    if self._blockquote_depth > 0:
                        self._emit("> " * self._blockquote_depth)
                    self._emit(f"![]({img_url})")
                    self._ensure_newline(2)
        elif t == "table":
            self._ensure_newline(2)
            self._table_row_index = 0
        elif t == "tr":
            self._in_table_row = True
            self._row_cells = []
        elif t in ("td", "th") and self._in_table_row:
            self._current_cell = []
        elif t in self._BLOCK_TAGS:
            self._ensure_newline(1)
            if self._blockquote_depth > 0 and not self._in_pre:
                tail = "".join(self.out[-2:])
                if tail.endswith("\n"):
                    self._emit("> " * self._blockquote_depth)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._VOID_TAGS:
            return
        if self._skip_depth > 0:
            if t in self._SKIP_TAGS or self._skip_depth > 0:
                self._skip_depth = max(0, self._skip_depth - 1)
            return

        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._ensure_newline(2)
        elif t == "pre":
            self._in_pre = max(0, self._in_pre - 1)
            self._ensure_newline(1)
            self._emit("```\n\n")
        elif t == "code":
            self._in_code = max(0, self._in_code - 1)
            if self._in_pre == 0:
                self._emit("`")
        elif t in ("strong", "b"):
            if self._in_pre == 0:
                self._emit("**")
        elif t in ("em", "i"):
            if self._in_pre == 0:
                self._emit("*")
        elif t == "blockquote":
            self._blockquote_depth = max(0, self._blockquote_depth - 1)
            self._ensure_newline(2)
        elif t in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
            self._ensure_newline(2)
        elif t == "li":
            self._ensure_newline(1)
        elif t == "a":
            if self._link_stack:
                href, parts = self._link_stack.pop()
                label = re.sub(r"\s+", " ", "".join(parts)).strip()
                if href.startswith(("http://", "https://")) and label:
                    self._emit(f"[{label}]({href})")
                elif label:
                    self._emit(label)
        elif t in ("td", "th") and self._current_cell is not None:
            cell_txt = re.sub(r"\s+", " ", "".join(self._current_cell)).strip().replace("|", "\\|")
            self._row_cells.append([cell_txt])
            self._current_cell = None
        elif t == "tr" and self._in_table_row:
            self._in_table_row = False
            cells = [c[0] for c in self._row_cells]
            if any(cells):
                self._ensure_newline(1)
                self._emit("| " + " | ".join(cells) + " |\n")
                if self._table_row_index == 0:
                    self._emit("| " + " | ".join(["---"] * len(cells)) + " |\n")
                self._table_row_index += 1
        elif t == "table":
            self._ensure_newline(2)
        elif t in ("p", "article", "figure"):
            self._ensure_newline(2)
        elif t in self._BLOCK_TAGS:
            self._ensure_newline(1)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        s = clean_text(data)
        if self._in_pre > 0:
            self._emit(s)
            return
        s = re.sub(r"[ \t\r\n]+", " ", s)
        if not s.strip():
            tail = "".join(self.out[-2:]) if not self._link_stack and self._current_cell is None else "x"
            if tail.endswith(("\n", " ", "")):
                return
            self._emit(" ")
            return
        self._emit(s)


def extract_div_by_id(raw_html: str, div_id: str) -> str:
    """Extract the inner HTML of `<div ... id="<div_id>" ...>...</div>` via balanced tag depth."""
    m = re.search(rf'<div\b[^>]*\bid=["\']{re.escape(div_id)}["\'][^>]*>', raw_html, re.IGNORECASE)
    if not m:
        return ""
    start = m.end()
    depth = 1
    for tag_m in _DIV_TAG_RE.finditer(raw_html, start):
        is_close = bool(tag_m.group(1))
        depth += -1 if is_close else 1
        if depth == 0:
            return raw_html[start : tag_m.start()]

    ends = [p for p in (raw_html.find(mk, start) for mk in _BODY_END_MARKERS) if p != -1]
    end = min(ends) if ends else raw_html.find("<script", start)
    return raw_html[start : (end if end != -1 else len(raw_html))]


def html_to_markdown(html_fragment: str) -> str:
    """Convert an HTML document or WeChat `#js_content` fragment to clean Markdown."""
    if not html_fragment or not html_fragment.strip():
        return ""
    inner = extract_div_by_id(html_fragment, "js_content")
    target = inner if inner else html_fragment

    conv = _HTMLToMarkdownConverter()
    conv.feed(target)
    conv.close()
    raw = "".join(conv.out)

    raw = re.sub(r"\*\*\s*\*\*", "", raw)
    raw = re.sub(
        r"(?<!\*)\*\*(?!\*)([^\n*]+?)(?<!\*)\*\*(?!\*)",
        lambda m: f"**{m.group(1).strip()}**" if m.group(1).strip() else "",
        raw,
    )

    lines: list[str] = []
    in_fence = False
    for ln in raw.splitlines():
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            lines.append(ln.rstrip())
            continue
        if in_fence:
            lines.append(ln.rstrip())
        else:
            lines.append(ln.strip())

    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _first_match(patterns: list[str], text: str) -> str:
    for pat in patterns:
        m = re.search(pat, text, re.S | re.IGNORECASE)
        if m:
            raw = re.sub(r"<[^>]+>", "", m.group(1))
            val = clean_text(raw).strip()
            if val:
                return val
    return ""


def parse_wechat_html(raw_html: str, url: str = "") -> dict[str, Any]:
    """Parse a full `mp.weixin.qq.com` article HTML page into metadata + clean Markdown."""
    text = raw_html or ""
    norm_url = clean_wechat_url(url)

    has_article_content = 'id="js_content"' in text or 'id="js_image_desc"' in text

    # 1. Detect anti-bot / CAPTCHA gate in final URL or HTML (never attempt to bypass)
    if (
        is_captcha_url(norm_url)
        or any(mk in text for mk in _WECHAT_CAPTCHA_MARKERS)
        or (not has_article_content and any(mk in text for mk in _WECHAT_CAPTCHA_TEXT_MARKERS))
    ):
        return {
            "ok": False,
            "captcha_blocked": True,
            "error_code": "challenge_blocked",
            "retryable": False,
            "url": norm_url,
            "error": "WeChat verification/CAPTCHA gate encountered; refusing to bypass.",
        }

    # 2. Detect migrated account page
    title_tag = _first_match([r"<title>(.*?)</title>"], text)
    if title_tag == "账号已迁移":
        m_mig = re.search(r"transferTargetLink\s*=\s*['\"](https?://[^'\"]+)['\"]", text)
        if m_mig and m_mig.group(1).strip():
            return {
                "ok": False,
                "captcha_blocked": False,
                "error_code": "account_migrated",
                "retryable": False,
                "migrated_to": clean_wechat_url(m_mig.group(1).strip()),
                "url": norm_url,
                "error": "Account migrated",
            }
        return {
            "ok": False,
            "captcha_blocked": False,
            "error_code": "not_found",
            "retryable": False,
            "url": norm_url,
            "error": "Official Account has migrated without providing a target article URL.",
        }

    # 3. Detect deleted or unavailable article
    if 'id="js_content"' not in text and 'id="js_image_desc"' not in text:
        for mk in _DELETED_MARKERS:
            if mk in text:
                return {
                    "ok": False,
                    "captcha_blocked": False,
                    "error_code": "not_found",
                    "retryable": False,
                    "url": norm_url,
                    "error": f"Article unavailable: {mk}",
                }

    title = _first_match(
        [
            r'id=["\']activity-name["\'][^>]*>(.*?)</h1>',
            r'property=["\']og:title["\']\s+content=["\']([^"\']+)["\']',
            r'content=["\']([^"\']+)["\']\s+property=["\']og:title["\']',
            r'var\s+msg_title\s*=\s*["\']([^"\']+)["\']',
            r"<title>(.*?)</title>",
        ],
        text,
    )

    account = _first_match(
        [
            r'id=["\']js_name["\'][^>]*>(.*?)</a>',
            r'class=["\']profile_nickname["\'][^>]*>(.*?)</strong>',
            r'var\s+nickname\s*=\s*htmlDecode\(["\']([^"\']+)["\']\)',
            r'nick_name\s*:\s*["\']([^"\']+)["\']',
            r'd\.nick_name\s*=\s*["\']([^"\']+)["\']',
        ],
        text,
    )

    raw_ts = _first_match(
        [
            r'var\s+ct\s*=\s*["\'](\d{9,13})["\']',
            r'ori_create_time\s*:\s*["\'](\d{9,13})["\']',
            r"create_time\s*:\s*JsDecode\(['\"](\d{9,13})['\"]\)",
            r'var\s+publish_time\s*=\s*["\']([0-9\-年月日]+)["\']',
        ],
        text,
    )
    date_str = format_cn_date(raw_ts)

    js_content = extract_div_by_id(text, "js_content")
    if js_content:
        body = html_to_markdown(js_content)
    else:
        img_desc = extract_div_by_id(text, "js_image_desc")
        if img_desc:
            body = html_to_markdown(img_desc)
        else:
            og_desc = _first_match(
                [r'property=["\']og:description["\']\s+content=["\']([^"\']+)["\']'],
                text,
            )
            body = og_desc

    if not title and not body:
        return {
            "ok": False,
            "captcha_blocked": False,
            "error_code": "content_unavailable",
            "retryable": False,
            "url": norm_url,
            "error": "Could not extract WeChat article title or body (URL may be expired or require WeChat client).",
        }

    return {
        "ok": True,
        "captcha_blocked": False,
        "title": title or "Untitled",
        "account": account or "UnknownAccount",
        "date": date_str or datetime.now(tz=CN_TZ).strftime("%Y-%m-%d"),
        "url": norm_url,
        "body": body,
    }


def render_markdown_doc(
    *,
    title: str,
    account: str,
    date: str,
    url: str,
    body: str,
    fetched_at: str | None = None,
) -> str:
    """Render an article as Markdown with clean YAML frontmatter."""
    ts = fetched_at or datetime.now(tz=CN_TZ).isoformat(timespec="seconds")
    fm_lines = [
        "---",
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"account: {json.dumps(account, ensure_ascii=False)}",
        f"date: {json.dumps(date, ensure_ascii=False)}",
        f"url: {json.dumps(clean_wechat_url(url), ensure_ascii=False)}",
        f"fetched_at: {json.dumps(ts, ensure_ascii=False)}",
        "---",
        "",
        f"# {title}",
        "",
        body.strip(),
        "",
    ]
    return "\n".join(fm_lines)


def _unquote_yaml_scalar(val: str) -> str:
    v = val.strip()
    if not v:
        return ""
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        if v.startswith('"'):
            try:
                return str(json.loads(v))
            except json.JSONDecodeError:
                return v[1:-1]
        return v[1:-1]
    return v


def parse_markdown_file(path: Path, content_root: Path | None = None) -> dict[str, str]:
    """Parse YAML-frontmatter Markdown or legacy blockquote-header Markdown."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    title = ""
    account = ""
    date = ""
    url = ""
    body = raw

    # Case 1: YAML frontmatter (`---\n...\n---`)
    if raw.startswith("---\n") or raw.startswith("---\r\n"):
        end_m = re.search(r"\r?\n---\r?\n", raw[3:])
        if end_m:
            fm_block = raw[4 : 3 + end_m.start()]
            body = raw[3 + end_m.end() :].strip()
            for line in fm_block.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                key = k.strip().lower()
                val = _unquote_yaml_scalar(v)
                if key == "title":
                    title = val
                elif key == "account":
                    account = val
                elif key == "date":
                    date = format_cn_date(val) or val
                elif key == "url":
                    url = clean_wechat_url(val)
            body = re.sub(r"^#\s+[^\n]+\n+", "", body, count=1).strip()

    # Case 2: Legacy blockquote header (`# Title` + `> 来源:` / `> 链接:` / `> 发布:` + `---`)
    else:
        lines = raw.splitlines()
        if lines and lines[0].startswith("# "):
            title = lines[0][2:].strip()
        for ln in lines[:12]:
            s = ln.strip()
            if s.startswith("> 来源:"):
                account = s.split(":", 1)[1].strip()
            elif s.startswith("> 链接:"):
                url = clean_wechat_url(s.split(":", 1)[1].strip())
            elif s.startswith("> 发布:"):
                date = format_cn_date(s.split(":", 1)[1].strip())
        sep_m = re.search(r"\n---\s*\n", raw)
        if sep_m:
            body = raw[sep_m.end() :].strip()

    if not account and content_root is not None:
        try:
            rel = path.resolve().relative_to(content_root.resolve())
            if len(rel.parts) >= 2:
                account = rel.parts[0]
        except ValueError:
            pass
    if not account and path.parent.name and path.parent.name != "content":
        account = path.parent.name

    stem = path.stem
    m_fn = re.match(r"^(\d{4}-\d{2}-\d{2})-(.+)$", stem)
    if m_fn:
        if not date:
            date = m_fn.group(1)
        if not title:
            title = m_fn.group(2).strip()
    elif not title:
        title = stem

    return {
        "title": title or "Untitled",
        "account": account or "UnknownAccount",
        "date": date,
        "url": url,
        "body": body.strip(),
        "file_path": str(path.resolve()),
    }
