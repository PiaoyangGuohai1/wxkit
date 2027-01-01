"""Fetch a `mp.weixin.qq.com` article and convert to clean Markdown (stdlib only)."""

from __future__ import annotations

import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .config import WxkitConfig, load_config
from .http_client import IPHONE_SAFARI_UA, HttpSession, get_shared_session, is_captcha_url
from .parser import (
    article_asset_slug,
    clean_wechat_url,
    extract_markdown_image_urls,
    parse_wechat_html,
    render_markdown_doc,
    rewrite_markdown_image_urls,
    safe_filename,
)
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


def _make_image_getter(
    session: HttpSession,
    *,
    connect_timeout: float,
    read_timeout: float,
) -> Callable[[str, int], tuple[str, bytes]]:
    def _get_img(url: str, timeout: int = 15) -> tuple[str, bytes]:
        effective_read = min(float(timeout), read_timeout) if timeout > 0 else read_timeout
        return session.get_bytes(
            url,
            headers={
                "User-Agent": IPHONE_SAFARI_UA,
                "Referer": "https://mp.weixin.qq.com/",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
            connect_timeout=connect_timeout,
            read_timeout=effective_read,
        )

    return _get_img


def _detect_image_ext(data: bytes, url: str = "") -> str:
    """Detect image file extension from magic bytes, `wx_fmt` query param, or URL path."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in {b"heic", b"heix", b"mif1", b"msf1"}:
            return ".heic"
        if brand in {b"avif", b"avis"}:
            return ".avif"
    head = data[:256].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return ".svg"

    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query)
    wx_fmt = (qs.get("wx_fmt") or [""])[0].strip().lower()
    fmt_map = {
        "png": ".png",
        "jpeg": ".jpg",
        "jpg": ".jpg",
        "gif": ".gif",
        "webp": ".webp",
        "svg": ".svg",
        "heic": ".heic",
        "avif": ".avif",
    }
    if wx_fmt in fmt_map:
        return fmt_map[wx_fmt]

    suffix = Path(parsed.path).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".heic", ".avif"}:
        return ".jpg" if suffix == ".jpeg" else suffix
    return ".jpg"


def _download_article_images(
    image_urls: list[str],
    asset_dir: Path,
    *,
    asset_slug: str,
    timeout: int,
    img_getter: Callable[[str, int], tuple[str, bytes] | bytes],
) -> tuple[dict[str, str], list[str]]:
    """Download `image_urls` into `asset_dir/img_XX.<ext>` and return `(url_rewrite_map, saved_paths)`."""
    if not image_urls:
        return {}, []

    pad = max(2, len(str(len(image_urls))))
    url_map: dict[str, str] = {}
    saved_paths: list[str] = []

    for idx, img_url in enumerate(image_urls, start=1):
        try:
            fetched = img_getter(img_url, timeout)
        except (urllib.error.URLError, TimeoutError, OSError):
            continue

        if isinstance(fetched, tuple):
            final_u, raw_bytes = fetched
        else:
            final_u, raw_bytes = img_url, fetched

        if not raw_bytes or is_captcha_url(final_u):
            continue

        ext = _detect_image_ext(raw_bytes, url=final_u or img_url)
        asset_dir.mkdir(parents=True, exist_ok=True)
        fname = f"img_{idx:0{pad}d}{ext}"
        out_path = asset_dir / fname
        tmp_path = asset_dir / f".{fname}.tmp"
        tmp_path.write_bytes(raw_bytes)
        tmp_path.replace(out_path)

        url_map[img_url] = f"./_assets/{asset_slug}/{fname}"
        saved_paths.append(str(out_path))

    return url_map, saved_paths


def _classify_http_error(exc: Exception) -> tuple[str, bool]:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 429:
            return "rate_limited", False
        if exc.code == 403:
            return "challenge_blocked", False
        if exc.code in {404, 410}:
            return "not_found", False
        return "http_error", exc.code >= 500
    if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
        return "timeout", True
    return "network_error", True


def fetch_article(
    url: str,
    *,
    save: bool = False,
    download_images: bool = False,
    store: ArchiveStore | None = None,
    config: WxkitConfig | None = None,
    session: HttpSession | None = None,
    http_getter: Callable[[str, int], tuple[str, str]] | None = None,
    image_getter: Callable[[str, int], tuple[str, bytes] | bytes] | None = None,
) -> dict[str, Any]:
    """Fetch a `mp.weixin.qq.com` article URL into clean YAML-frontmatter Markdown."""
    norm_url = clean_wechat_url(url)
    parsed_u = urllib.parse.urlsplit(norm_url)
    if not norm_url or "mp.weixin.qq.com" not in parsed_u.netloc.lower():
        return {
            "ok": False,
            "error_code": "invalid_url",
            "retryable": False,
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
        err_code, retryable = _classify_http_error(exc)
        return {
            "ok": False,
            "error_code": err_code,
            "retryable": retryable,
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
            err_code, retryable = _classify_http_error(exc)
            return {
                "ok": False,
                "error_code": err_code,
                "retryable": retryable,
                "url": mig_url,
                "error": f"Migrated article fetch failed: {exc}",
            }

    if not parsed.get("ok"):
        return parsed

    body = str(parsed["body"])
    downloaded_images: list[str] = []
    archive: ArchiveStore | None = None

    if save:
        archive = store or ArchiveStore(config=cfg)
        if download_images:
            img_urls = extract_markdown_image_urls(body)
            if img_urls:
                acc_name = parsed["account"] or "UnknownAccount"
                collection_dir = archive.content_dir / safe_filename(acc_name, max_len=40)
                asset_slug = article_asset_slug(
                    parsed["url"],
                    date=parsed["date"],
                    title=parsed["title"],
                )
                asset_dir = collection_dir / "_assets" / asset_slug
                img_getter = image_getter or _make_image_getter(
                    http,
                    connect_timeout=cfg.connect_timeout,
                    read_timeout=cfg.read_timeout,
                )
                url_map, downloaded_images = _download_article_images(
                    img_urls,
                    asset_dir,
                    asset_slug=asset_slug,
                    timeout=int(cfg.read_timeout),
                    img_getter=img_getter,
                )
                if url_map:
                    body = rewrite_markdown_image_urls(body, url_map)

    markdown = render_markdown_doc(
        title=parsed["title"],
        account=parsed["account"],
        date=parsed["date"],
        url=parsed["url"],
        body=body,
    )

    result: dict[str, Any] = {
        "ok": True,
        "captcha_blocked": False,
        "title": parsed["title"],
        "account": parsed["account"],
        "date": parsed["date"],
        "url": parsed["url"],
        "body": body,
        "markdown": markdown,
        "saved_path": None,
        "downloaded_images": downloaded_images,
    }

    if download_images and not save:
        result["images_note"] = "download_images requires save=True; kept remote image URLs."

    if save and archive is not None:
        saved_path = archive.save_article_markdown(
            title=parsed["title"],
            account=parsed["account"],
            date=parsed["date"],
            url=parsed["url"],
            body=body,
        )
        result["saved_path"] = str(saved_path)

    return result
