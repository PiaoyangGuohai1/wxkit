#!/usr/bin/env python3
"""Lightweight CLI bridge between WechRss (WeRead mobile protocol) and wxkit archive.

- Zero 24/7 web server or Chromium dependency; runs on-demand.
- Stores 0600 credentials & SQLite state under ~/.local/share/wechrss/ (outside Workspace/git).
- Auto-rotates RefreshToken via WechRss SyncService, archives full Markdown via `wxkit fetch --save`,
  and provides `--precheck` exit codes (0 = wake Orca bot to push WeChat brief/alert, 1 = nothing new).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import qrcode
import requests

from ._wechrss.service import AppDB, CredentialStore, Source, SyncService
from ._wechrss.wechat_mp_fetcher import (
    Article,
    AuthExpiredError,
    FetcherError,
    RiskControlError,
    save_article,
)
from ._wechrss.weread_auth import (
    QRExpiredError,
    QRDeclinedError,
    VERSION_HEADERS,
    WeReadAuthClient,
    WeReadAuthError,
)
from .config import load_config

CN_TZ = timezone(timedelta(hours=8))
DEFAULT_STATE_DIR = Path.home() / ".local" / "share" / "wechrss"
DEFAULT_WXKIT_BIN = Path(os.environ.get("WXKIT_BIN", str(Path.home() / ".local/bin/wxkit"))).expanduser()
DEFAULT_WXCLAW_BIN = Path(os.environ.get("WXCLAW_BIN", str(Path.home() / ".local/bin/wxclaw"))).expanduser()
WEB_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_SUBSCRIPTIONS = [
    {
        "book_id": "MP_WXS_3001837671",
        "name": "BiotechNews",
        "category": "bio",
        "article_url": "https://mp.weixin.qq.com/s/sLnZwlHOf-cgzavptgtfTQ",
        "title_regex": "",
    },
    {
        "book_id": "MP_WXS_3867708412",
        "name": "Omics Pro",
        "category": "bio",
        "article_url": "https://mp.weixin.qq.com/s/UxdIuGra_EpZt_Bl5CJNnA",
        "title_regex": "",
    },
    {
        "book_id": "MP_WXS_3908620408",
        "name": "BioTender",
        "category": "bio",
        "article_url": "https://mp.weixin.qq.com/s/GuL2Cta_952EVhcojwKWJA",
        "title_regex": "",
    },
    {
        "book_id": "MP_WXS_2398114060",
        "name": "智猩猩AI",
        "category": "ai",
        "article_url": "https://mp.weixin.qq.com/s/o5oNrNeW8ZKgKpqDMZ6Glg",
        "title_regex": "",
    },
]


def make_direct_session() -> requests.Session:
    """Bypass HTTP_PROXY for domestic weread.qq.com / mp.weixin.qq.com endpoints."""
    sess = requests.Session()
    sess.trust_env = False
    return sess


def ensure_state_dir(state_dir: Path) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass
    return state_dir


def load_json_file(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def ensure_subscriptions(db: AppDB, state_dir: Path) -> dict[str, dict[str, str]]:
    """Ensure default subscriptions exist in AppDB and return {book_id: meta_dict}."""
    subs_path = state_dir / "subscriptions.json"
    subs = load_json_file(subs_path, None)
    changed = False
    if not isinstance(subs, list) or not subs:
        subs = list(DEFAULT_SUBSCRIPTIONS)
        changed = True
    else:
        known = {str(x.get("book_id") or "").strip(): x for x in subs if isinstance(x, dict)}
        # Migrate initial single-account seed to full 4-account setup
        if set(known.keys()) == {"MP_WXS_3001837671"} and known["MP_WXS_3001837671"].get("title_regex") == "虚拟细胞":
            subs = list(DEFAULT_SUBSCRIPTIONS)
            changed = True
        else:
            for d in DEFAULT_SUBSCRIPTIONS:
                if d["book_id"] not in known:
                    subs.append(dict(d))
                    changed = True
    if changed:
        save_json_file(subs_path, subs)

    existing = {s.book_id: s for s in db.list_sources()}
    now = int(time.time())
    meta: dict[str, dict[str, str]] = {}
    for item in subs:
        if not isinstance(item, dict):
            continue
        book_id = str(item.get("book_id") or "").strip()
        name = str(item.get("name") or book_id).strip()
        category = str(item.get("category") or "bio").strip()
        article_url = str(item.get("article_url") or "").strip()
        title_regex = str(item.get("title_regex") or "").strip()
        if not book_id:
            continue
        meta[book_id] = {"name": name, "category": category, "title_regex": title_regex}
        if book_id not in existing:
            with db.connect() as conn:
                conn.execute(
                    """INSERT INTO sources(
                        book_id, name, article_url, enabled, fetch_content,
                        sync_interval_minutes, rss_limit, created_at, updated_at
                    ) VALUES(?, ?, ?, 1, 0, 720, 30, ?, ?)""",
                    (book_id, name, article_url, now, now),
                )
                conn.commit()
    return meta


def write_qr_png(confirm_url: str, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    qr = qrcode.QRCode(version=None, box_size=12, border=4)
    qr.add_data(confirm_url)
    qr.make(fit=True)
    # Always convert from 1-bit monochrome ('1') to 24-bit RGB so WeChat iLink image_item never drops it.
    rgb_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    if out_path.suffix.lower() in {".jpg", ".jpeg"}:
        rgb_img.save(out_path, format="JPEG", quality=95, subsampling=0)
    else:
        rgb_img.save(out_path, format="PNG")
    return out_path


def find_existing_markdown(content_dir: Path, account: str, title: str, url: str) -> str | None:
    """Check if an article is already saved under content/<account>/ by title suffix or frontmatter url."""
    acc_dir = content_dir / account
    if not acc_dir.is_dir():
        return None
    clean_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip(" ._")
    for md in acc_dir.glob("*.md"):
        if clean_title and clean_title in md.stem:
            return str(md)
        if url:
            try:
                head = md.read_text(encoding="utf-8", errors="ignore")[:600]
                if url in head:
                    return str(md)
            except OSError:
                continue
    return None


def default_wxkit_fetcher(url: str, wxkit_bin: Path = DEFAULT_WXKIT_BIN) -> dict[str, Any]:
    env = dict(os.environ)
    no_proxy = env.get("NO_PROXY") or env.get("no_proxy") or ""
    extra = "mp.weixin.qq.com,weixin.qq.com,qq.com"
    merged_np = ",".join([p for p in [no_proxy, extra] if p])
    env["NO_PROXY"] = merged_np
    env["no_proxy"] = merged_np
    proc = subprocess.run(
        [str(wxkit_bin), "fetch", url, "--save", "--json"],
        capture_output=True,
        text=True,
        timeout=45,
        env=env,
        check=False,
    )
    try:
        payload = json.loads(proc.stdout)
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass
    return {
        "ok": False,
        "error": (proc.stderr or proc.stdout or f"wxkit exited {proc.returncode}").strip()[:300],
    }


def fetch_weread_article_html(
    sess: requests.Session,
    creds: CredentialStore,
    auth_client: WeReadAuthClient,
    review_id: str,
) -> str:
    """Fetch full WeChat article HTML via authenticated WeRead reader endpoint /web/mp/content."""
    rec = creds.get_record()
    for attempt in range(2):
        cookies = f"wr_vid={rec.vid}; wr_skey={rec.skey}"
        resp = sess.get(
            "https://weread.qq.com/web/mp/content",
            params={"reviewId": review_id},
            headers={"User-Agent": WEB_UA, "Cookie": cookies},
            timeout=25,
        )
        if resp.status_code in {401, 403}:
            if attempt == 0 and rec.can_refresh:
                rec = _refresh_once(creds, auth_client)
                continue
            raise AuthExpiredError(f"web/mp/content 登录已过期 ({resp.status_code})")
        if resp.status_code == 429:
            raise RiskControlError("web/mp/content 请求过于频繁 (429)")
        if resp.ok and ("js_content" in resp.text or "rich_media_content" in resp.text):
            return resp.text
        return ""
    return ""


def save_via_wxkit_html(url: str, html_text: str) -> dict[str, Any]:
    """Save pre-fetched authenticated WeRead HTML into the configured wxkit archive."""
    from .fetch import fetch_article

    return fetch_article(url, save=True, http_getter=lambda _u, _t: (url, html_text))


def _refresh_once(creds: CredentialStore, auth_client: WeReadAuthClient):
    rec = creds.get_record()
    if not rec.can_refresh:
        raise AuthExpiredError("微信读书凭证缺少 refreshToken，需重新扫码登录")
    try:
        refreshed = auth_client.refresh(rec)
    except WeReadAuthError as exc:
        raise AuthExpiredError(str(exc)) from exc
    creds.save_record(refreshed)
    return refreshed


def fetch_latest_cover_entry(
    sess: requests.Session,
    creds: CredentialStore,
    auth_client: WeReadAuthClient,
    book_id: str,
) -> dict[str, str]:
    """Query weread.qq.com/api/mp/cover (2026 live endpoint) with automatic 1-shot RefreshToken rotation."""
    rec = creds.get_record()
    if not rec.skey and rec.can_refresh:
        rec = _refresh_once(creds, auth_client)

    for attempt in range(2):
        cookies = f"wr_vid={rec.vid}; wr_skey={rec.skey}"
        resp = sess.get(
            "https://weread.qq.com/api/mp/cover",
            params={"bookId": book_id},
            headers={"User-Agent": WEB_UA, "Cookie": cookies, "Accept": "application/json"},
            timeout=15,
        )
        data: dict[str, Any] = {}
        try:
            cand = resp.json()
            if isinstance(cand, dict):
                data = cand
        except ValueError:
            data = {}

        errcode = int(data.get("errcode") or data.get("errCode") or 0)
        if resp.status_code in {401, 403} or errcode == -2012:
            if attempt == 0 and rec.can_refresh:
                rec = _refresh_once(creds, auth_client)
                continue
            raise AuthExpiredError(f"微信读书登录已过期 ({resp.status_code}/{errcode})")
        if resp.status_code == 429 or errcode in {-2041, -2010}:
            raise RiskControlError(f"微信读书频控 ({resp.status_code}/{errcode})")
        if not resp.ok:
            raise FetcherError(f"cover 接口异常 HTTP {resp.status_code}")

        review_id = str(data.get("reviewId") or "").strip()
        title = str(data.get("title") or "").strip()
        account_name = str(data.get("name") or "").strip()
        if not review_id or not title:
            return {}
        return {"review_id": review_id, "title": title, "account": account_name}
    return {}


def resolve_review_detail(
    sess: requests.Session,
    creds: CredentialStore,
    auth_client: WeReadAuthClient,
    review_id: str,
    book_id: str,
) -> tuple[str, int]:
    """Resolve exact permanent mpInfo.doc_url and publish timestamp via /review/single."""
    rec = creds.get_record()
    for attempt in range(2):
        hdrs = dict(VERSION_HEADERS)
        hdrs.update({"accessToken": rec.accessToken, "vid": str(rec.vid)})
        resp = sess.get(
            "https://i.weread.qq.com/review/single",
            params={
                "reviewId": review_id,
                "commentsCount": 1,
                "commentsDirection": 0,
                "likesCount": 1,
                "likesDirection": 0,
                "synckey": 0,
            },
            headers=hdrs,
            timeout=15,
        )
        data: dict[str, Any] = {}
        try:
            cand = resp.json()
            if isinstance(cand, dict):
                data = cand
        except ValueError:
            data = {}
        errcode = int(data.get("errcode") or data.get("errCode") or 0)
        if resp.status_code in {401, 403} or errcode == -2012:
            if attempt == 0 and rec.can_refresh:
                rec = _refresh_once(creds, auth_client)
                continue
            raise AuthExpiredError(f"review/single 登录已过期 ({resp.status_code}/{errcode})")
        if resp.status_code == 429 or errcode in {-2041, -2010}:
            raise RiskControlError(f"review/single 频控 ({resp.status_code}/{errcode})")

        rev = data.get("review") if isinstance(data.get("review"), dict) else data
        mp_info = rev.get("mpInfo") if isinstance(rev.get("mpInfo"), dict) else {}
        doc_url = str(mp_info.get("doc_url") or mp_info.get("docUrl") or mp_info.get("url") or "").strip()
        pub_ts = int(mp_info.get("time") or rev.get("createTime") or 0)
        if not doc_url and review_id.startswith(f"{book_id}_"):
            # Fallback: map WeRead tilde '~' back to WeChat shortlink underscore '_'
            short_tok = review_id[len(book_id) + 1 :].replace("~", "_")
            if short_tok:
                doc_url = f"https://mp.weixin.qq.com/s/{short_tok}"
        return doc_url, pub_ts
    return "", 0


def run_pull(
    *,
    state_dir: Path = DEFAULT_STATE_DIR,
    content_dir: Path | None = None,
    hours: int = 72,
    max_fetch_per_run: int = 4,
    auth_client: WeReadAuthClient | None = None,
    wxkit_fetcher: Callable[[str], dict[str, Any]] = default_wxkit_fetcher,
    cover_fetcher: Callable[[str], dict[str, str]] | None = None,
    detail_resolver: Callable[[str, str], tuple[str, int]] | None = None,
) -> dict[str, Any]:
    if content_dir is None:
        content_dir = load_config().content_dir
    else:
        content_dir = Path(content_dir)
    ensure_state_dir(state_dir)
    db = AppDB(state_dir / "wechat_mp.db")
    creds = CredentialStore(state_dir / "credentials.json")
    sub_meta = ensure_subscriptions(db, state_dir)

    pending_path = state_dir / "pending_brief.json"
    synced_map_path = state_dir / "synced_wxkit.json"
    synced_map: dict[str, str] = load_json_file(synced_map_path, {})
    pending: dict[str, Any] = load_json_file(
        pending_path,
        {"articles": [], "issue": "", "last_alerted_at": 0},
    )

    if not creds.status()["configured"]:
        summary = {
            "ok": False,
            "status": "no_credentials",
            "message": "尚未扫码绑定微信读书账号",
            "saved_new": 0,
            "saved_files": [],
            "pending_articles": len(pending.get("articles") or []),
            "should_wake": False,
        }
        save_json_file(state_dir / "last_pull.json", summary)
        return summary

    direct_sess = make_direct_session()
    active_auth = auth_client or WeReadAuthClient(timeout=25.0, session=direct_sess)
    get_cover = cover_fetcher or (lambda bid: fetch_latest_cover_entry(direct_sess, creds, active_auth, bid))
    get_detail = detail_resolver or (
        lambda rid, bid: resolve_review_detail(direct_sess, creds, active_auth, rid, bid)
    )

    cutoff_ts = int(time.time()) - max(1, int(hours)) * 3600
    saved_files: list[dict[str, str]] = []
    matched_recent: list[dict[str, Any]] = []
    overall_status = "ok"
    overall_msg = ""
    fetched_total = 0

    sources = [s for s in db.list_sources() if s.enabled]
    for idx, src in enumerate(sources):
        if idx > 0 and cover_fetcher is None:
            time.sleep(1.2)
        meta = sub_meta.get(src.book_id, {})
        pattern = meta.get("title_regex", "")
        category = meta.get("category", "bio")
        now_s = int(time.time())
        try:
            cov = get_cover(src.book_id)
        except AuthExpiredError as exc:
            overall_status = "auth_expired"
            overall_msg = str(exc)
            with db.connect() as conn:
                conn.execute(
                    "UPDATE sources SET last_status='auth_expired', last_error=?, last_sync_at=? WHERE id=?",
                    (overall_msg, now_s, src.id),
                )
                conn.commit()
            break
        except RiskControlError as exc:
            overall_status = "risk_control"
            overall_msg = str(exc)
            with db.connect() as conn:
                conn.execute(
                    "UPDATE sources SET last_status='risk_control', last_error=?, last_sync_at=? WHERE id=?",
                    (overall_msg, now_s, src.id),
                )
                conn.commit()
            break
        except Exception as exc:
            overall_status = "error"
            overall_msg = f"{src.name}: {exc}"
            with db.connect() as conn:
                conn.execute(
                    "UPDATE sources SET last_status='error', last_error=?, last_sync_at=? WHERE id=?",
                    (overall_msg, now_s, src.id),
                )
                conn.commit()
            continue

        with db.connect() as conn:
            conn.execute(
                "UPDATE sources SET last_status='ok', last_error='', last_sync_at=?, last_success_at=? WHERE id=?",
                (now_s, now_s, src.id),
            )
            conn.commit()

        if not cov:
            continue
        review_id = cov["review_id"]
        title = cov["title"]
        if pattern and not re.search(pattern, title, re.IGNORECASE):
            continue

        if review_id in synced_map and Path(synced_map[review_id]).is_file():
            matched_recent.append(
                {
                    "review_id": review_id,
                    "title": title,
                    "account": src.name,
                    "category": category,
                    "saved_path": synced_map[review_id],
                }
            )
            continue

        existing_md = find_existing_markdown(content_dir, src.name, title, "")
        if existing_md:
            synced_map[review_id] = existing_md
            matched_recent.append(
                {
                    "review_id": review_id,
                    "title": title,
                    "account": src.name,
                    "category": category,
                    "saved_path": existing_md,
                }
            )
            continue

        if fetched_total >= max_fetch_per_run:
            continue

        if detail_resolver is None:
            time.sleep(1.2)
        try:
            url, pub_ts = get_detail(review_id, src.book_id)
        except AuthExpiredError as exc:
            overall_status = "auth_expired"
            overall_msg = str(exc)
            break
        except RiskControlError as exc:
            overall_status = "risk_control"
            overall_msg = str(exc)
            break
        except Exception as exc:
            overall_msg = f"解析文章链接失败 ({title}): {exc}"
            continue

        if pub_ts and pub_ts < cutoff_ts:
            continue
        if not url:
            continue

        pub_date = (
            datetime.fromtimestamp(pub_ts, tz=CN_TZ).strftime("%Y-%m-%d")
            if pub_ts
            else datetime.now(tz=CN_TZ).strftime("%Y-%m-%d")
        )
        with db.connect() as conn:
            save_article(
                conn,
                Article(
                    review_id=review_id,
                    book_id=src.book_id,
                    title=title,
                    url=url,
                    publish_at=pub_ts,
                    author=src.name,
                ),
            )
            conn.commit()

        existing_by_url = find_existing_markdown(content_dir, src.name, title, url)
        if existing_by_url:
            synced_map[review_id] = existing_by_url
            matched_recent.append(
                {
                    "review_id": review_id,
                    "title": title,
                    "date": pub_date,
                    "account": src.name,
                    "category": category,
                    "saved_path": existing_by_url,
                }
            )
            continue

        wx_res: dict[str, Any] = {"ok": False}
        if wxkit_fetcher is default_wxkit_fetcher and detail_resolver is None:
            try:
                time.sleep(1.0)
                wr_html = fetch_weread_article_html(direct_sess, creds, active_auth, review_id)
                if wr_html:
                    wx_res = save_via_wxkit_html(url, wr_html)
            except (AuthExpiredError, RiskControlError) as exc:
                overall_status = "auth_expired" if isinstance(exc, AuthExpiredError) else "risk_control"
                overall_msg = str(exc)
                break
            except Exception:
                wx_res = {"ok": False}

        if not wx_res.get("ok"):
            wx_res = wxkit_fetcher(url)
        fetched_total += 1
        saved_path = str(wx_res.get("saved_path") or wx_res.get("path") or "")
        if not saved_path:
            saved_path = find_existing_markdown(content_dir, src.name, title, url) or ""
        if wx_res.get("ok") and saved_path:
            synced_map[review_id] = saved_path
            rec = {
                "review_id": review_id,
                "account": src.name,
                "category": category,
                "title": title,
                "date": pub_date,
                "url": url,
                "saved_path": saved_path,
            }
            saved_files.append(rec)
            matched_recent.append(rec)
            known_ids = {a.get("review_id") for a in (pending.get("articles") or [])}
            if review_id not in known_ids:
                pending.setdefault("articles", []).append(rec)

    save_json_file(synced_map_path, synced_map)

    now_ts = int(time.time())
    should_wake = False
    if overall_status in {"auth_expired", "risk_control"}:
        pending["issue"] = f"{overall_status}: {overall_msg}".strip(": ")
        last_alert = int(pending.get("last_alerted_at") or 0)
        if now_ts - last_alert >= 20 * 3600:
            should_wake = True
    else:
        pending["issue"] = ""

    if pending.get("articles"):
        should_wake = True

    save_json_file(pending_path, pending)
    summary = {
        "ok": overall_status == "ok",
        "status": overall_status,
        "message": overall_msg,
        "matched_recent": matched_recent,
        "saved_new": len(saved_files),
        "saved_files": saved_files,
        "pending_articles": pending.get("articles") or [],
        "pending_issue": pending.get("issue") or "",
        "should_wake": should_wake,
        "checked_at": datetime.now(tz=CN_TZ).isoformat(timespec="seconds"),
    }
    save_json_file(state_dir / "last_pull.json", summary)
    return summary


def send_wxclaw_notice(
    title: str,
    text: str,
    wxclaw_bin: Path = DEFAULT_WXCLAW_BIN,
    wxclaw_bot: str | None = None,
) -> None:
    bot = (wxclaw_bot or load_config().wxclaw_bot).strip()
    if not bot or not wxclaw_bin.is_file():
        return
    subprocess.run(
        [str(wxclaw_bin), "send", "--from-bot", bot, "--task-title", title, "--text-stdin"],
        input=text,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )


def poll_and_persist_qr(
    uuid: str,
    *,
    state_dir: Path,
    wait_seconds: int,
    notify_wxclaw: bool,
    auth_client: WeReadAuthClient | None = None,
) -> int:
    client = auth_client or WeReadAuthClient(timeout=25.0, session=make_direct_session())
    creds_store = CredentialStore(state_dir / "credentials.json")
    login_state_path = state_dir / "login_state.json"
    deadline = time.time() + max(30, int(wait_seconds))
    last: int | None = None

    try:
        while time.time() < deadline:
            try:
                poll = client.poll_qr_once(uuid, last=last, timeout=20.0)
            except requests.Timeout:
                continue
            last = poll.errcode
            if poll.status == "waiting":
                continue
            if poll.status == "scanned":
                save_json_file(login_state_path, {"status": "scanned", "updated_at": int(time.time())})
                continue
            if poll.status == "confirmed":
                credentials = client.exchange_qr(poll.wx_code)
                init = client.initialize_feature(credentials)
                if init.guest_token:
                    credentials.guestToken = init.guest_token
                if init.sync_key:
                    credentials.syncKey = init.sync_key
                creds_store.save_record(credentials)
                save_json_file(
                    login_state_path,
                    {
                        "status": "success",
                        "account": credentials.name or credentials.vid,
                        "updated_at": int(time.time()),
                    },
                )
                pull_res = run_pull(state_dir=state_dir, hours=72, auth_client=client)
                # Initial historical catch-up on login doesn't need to re-wake the scheduled brief
                pending = load_json_file(state_dir / "pending_brief.json", {})
                pending["articles"] = []
                pending["issue"] = ""
                save_json_file(state_dir / "pending_brief.json", pending)

                if notify_wxclaw:
                    matched_n = len(pull_res.get("matched_recent") or [])
                    new_files = pull_res.get("saved_files") or []
                    lines = [
                        f"微信读书扫码绑定成功（账号：{credentials.name or credentials.vid}，已启用 RefreshToken 自动续期）。",
                        f"刚实测同步 4 个订阅公众号完成：识别近期文章 {matched_n} 篇，本次新归档入库 {len(new_files)} 篇全文。",
                    ]
                    for item in new_files:
                        lines.append(f"- 已归档：[{item['account']}] {item['title']}")
                    lines.append("每日早上 10:00 自动追更并推送多号交叉热点简报（无更新不打扰）。")
                    send_wxclaw_notice("WechRss绑定成功", "\n".join(lines))
                return 0
        save_json_file(login_state_path, {"status": "expired", "updated_at": int(time.time())})
        return 2
    except (QRExpiredError, QRDeclinedError) as exc:
        save_json_file(login_state_path, {"status": "expired", "message": str(exc), "updated_at": int(time.time())})
        return 2
    except Exception as exc:
        save_json_file(login_state_path, {"status": "error", "message": str(exc), "updated_at": int(time.time())})
        return 1


def cmd_login(args: argparse.Namespace) -> int:
    state_dir = ensure_state_dir(Path(args.state_dir).expanduser())
    db = AppDB(state_dir / "wechat_mp.db")
    ensure_subscriptions(db, state_dir)

    if args.poll_uuid:
        return poll_and_persist_qr(
            args.poll_uuid,
            state_dir=state_dir,
            wait_seconds=args.wait_seconds,
            notify_wxclaw=args.notify_wxclaw,
        )

    client = WeReadAuthClient(timeout=25.0, session=make_direct_session())
    qr_req = client.request_qr()
    qr_out = Path(args.qr_out).expanduser().resolve()
    write_qr_png(qr_req.confirm_url, qr_out)
    save_json_file(
        state_dir / "login_state.json",
        {
            "status": "waiting",
            "uuid": qr_req.uuid,
            "confirm_url": qr_req.confirm_url,
            "qr_path": str(qr_out),
            "expires_at": int(time.time()) + int(args.wait_seconds),
        },
    )

    if args.detach:
        cmd = [
            sys.executable,
            "-m",
            "wxkit.wechrss",
            "--state-dir",
            str(state_dir),
            "login",
            "--poll-uuid",
            qr_req.uuid,
            "--wait-seconds",
            str(args.wait_seconds),
        ]
        if args.notify_wxclaw:
            cmd.append("--notify-wxclaw")
        log_f = (state_dir / "login_poller.log").open("a", encoding="utf-8")
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            start_new_session=True,
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "waiting_detached",
                    "qr_path": str(qr_out),
                    "confirm_url": qr_req.confirm_url,
                    "expires_in_seconds": args.wait_seconds,
                },
                ensure_ascii=False,
            )
        )
        return 0

    return poll_and_persist_qr(
        qr_req.uuid,
        state_dir=state_dir,
        wait_seconds=args.wait_seconds,
        notify_wxclaw=args.notify_wxclaw,
        auth_client=client,
    )


def cmd_pull(args: argparse.Namespace) -> int:
    state_dir = ensure_state_dir(Path(args.state_dir).expanduser())
    res = run_pull(state_dir=state_dir, hours=args.hours)
    if args.json or not args.precheck:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.precheck:
        return 0 if res.get("should_wake") else 1
    return 0 if res.get("ok") else 1


def cmd_mark_briefed(args: argparse.Namespace) -> int:
    state_dir = ensure_state_dir(Path(args.state_dir).expanduser())
    pending_path = state_dir / "pending_brief.json"
    pending = load_json_file(pending_path, {"articles": [], "issue": "", "last_alerted_at": 0})
    pending["articles"] = []
    if pending.get("issue"):
        pending["last_alerted_at"] = int(time.time())
    save_json_file(pending_path, pending)
    print(json.dumps({"ok": True, "cleared": True}, ensure_ascii=False))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = ensure_state_dir(Path(args.state_dir).expanduser())
    db = AppDB(state_dir / "wechat_mp.db")
    creds = CredentialStore(state_dir / "credentials.json")
    sub_meta = ensure_subscriptions(db, state_dir)
    sources = [
        {
            "book_id": s.book_id,
            "name": s.name,
            "category": sub_meta.get(s.book_id, {}).get("category", "bio"),
            "enabled": s.enabled,
            "title_regex": sub_meta.get(s.book_id, {}).get("title_regex", ""),
            "last_status": s.last_status,
            "last_sync_at": s.last_sync_at,
            "article_count": s.article_count,
        }
        for s in db.list_sources()
    ]
    payload = {
        "credentials": creds.status(),
        "login_state": load_json_file(state_dir / "login_state.json", {}),
        "subscriptions": sources,
        "pending_brief": load_json_file(state_dir / "pending_brief.json", {}),
        "last_pull": load_json_file(state_dir / "last_pull.json", {}),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="WechRss -> wxkit lightweight on-demand sync & QR login")
    p.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    sub = p.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="Generate WeRead QR code and persist session on confirm")
    p_login.add_argument("--qr-out", default="/tmp/wechrss-login-qr.png")
    p_login.add_argument("--wait-seconds", type=int, default=300)
    p_login.add_argument("--detach", action="store_true")
    p_login.add_argument("--notify-wxclaw", action="store_true")
    p_login.add_argument("--poll-uuid", default="", help=argparse.SUPPRESS)
    p_login.set_defaults(func=cmd_login)

    p_pull = sub.add_parser("pull", help="Pull subscribed accounts and archive new matches via wxkit")
    p_pull.add_argument("--hours", type=int, default=72)
    p_pull.add_argument("--precheck", action="store_true", help="Exit 0 iff Orca bot should wake for brief/alert")
    p_pull.add_argument("--json", action="store_true")
    p_pull.set_defaults(func=cmd_pull)

    p_mark = sub.add_parser("mark-briefed", help="Clear pending brief queue after pushing WeChat summary")
    p_mark.set_defaults(func=cmd_mark_briefed)

    p_status = sub.add_parser("status", help="Show masked credential & subscription status")
    p_status.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
