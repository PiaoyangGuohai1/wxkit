"""Local WeChat Official Account archive & WAL-backed CJK SQLite FTS5 search engine (stdlib only)."""

from __future__ import annotations

import re
import sqlite3
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

from .config import WxkitConfig, load_config
from .http_client import HttpSession, get_shared_session
from .parser import (
    CN_TZ,
    canonical_wechat_id,
    clean_text,
    clean_wechat_url,
    format_cn_date,
    html_to_markdown,
    parse_markdown_file,
    parse_wechat_html,
    render_markdown_doc,
    safe_filename,
)

_CJK_CHAR_RE = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ceaf])")
_QUERY_TOKEN_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ceaf]+|[A-Za-z0-9_]+"
)
_FTS_RESERVED = {"and", "or", "not", "near"}


def segment_cjk(text: str) -> str:
    """Space-separate every CJK character so FTS5 `unicode61` supports exact CJK phrase substrings."""
    if not text:
        return ""
    spaced = _CJK_CHAR_RE.sub(r" \1 ", text.lower())
    return re.sub(r"\s+", " ", spaced).strip()


def build_fts_query(raw_terms: str) -> tuple[str, list[str]]:
    """Compile user search terms into a safe SQLite FTS5 query + highlight terms list.

    - Contiguous CJK runs become exact positional phrase queries (`存储芯片` -> `"存 储 芯 片"`),
      supporting 1-char, 2-char, and multi-char Chinese substring queries accurately.
    - ASCII/alphanumeric runs become prefix tokens (`DDR5` -> `"ddr5"*`).
    - Standalone `OR` / `|` joins groups with FTS5 `OR`; space-separated terms use `AND`.
    """
    text = clean_text(raw_terms or "").strip()
    if not text:
        return "", []

    or_parts = re.split(r"\s+(?:OR|\|)\s+", text, flags=re.IGNORECASE)
    compiled_groups: list[str] = []
    highlights: list[str] = []

    for part in or_parts:
        tokens = _QUERY_TOKEN_RE.findall(part)
        sub_exprs: list[str] = []
        for tok in tokens:
            if tok.lower() == "or":
                continue
            highlights.append(tok)
            if _CJK_CHAR_RE.search(tok):
                chars = " ".join(list(tok))
                sub_exprs.append(f'"{chars}"')
            else:
                low = tok.lower()
                if low in _FTS_RESERVED:
                    sub_exprs.append(f'"{low}"')
                else:
                    sub_exprs.append(f'"{low}"*')
        if sub_exprs:
            compiled_groups.append(" ".join(sub_exprs))

    if not compiled_groups:
        return "", []
    if len(compiled_groups) == 1:
        return compiled_groups[0], highlights
    return " OR ".join(f"({g})" for g in compiled_groups), highlights


def make_snippet(body: str, title: str, terms: list[str], width: int = 180) -> str:
    """Extract a concise readable snippet centered around the first matched term."""
    clean_body = re.sub(r"\s+", " ", body or "").strip()
    if not clean_body:
        return title
    best_pos = -1
    lower_body = clean_body.lower()
    for term in terms:
        idx = lower_body.find(term.lower())
        if idx != -1 and (best_pos == -1 or idx < best_pos):
            best_pos = idx
    if best_pos == -1:
        return clean_body[:width] + ("…" if len(clean_body) > width else "")
    half = width // 2
    start = max(0, best_pos - half)
    end = min(len(clean_body), start + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean_body) else ""
    return f"{prefix}{clean_body[start:end]}{suffix}"


class ArchiveStore:
    """Manages `content/`, optional read-only `wewe-rss.db`, and WAL-backed FTS5 `wxkit_fts.db`."""

    def __init__(
        self,
        root: Path | str | None = None,
        *,
        config: WxkitConfig | None = None,
        db_path: Path | str | None = None,
    ) -> None:
        if config is not None:
            self.config = config
        elif root is not None or db_path is not None:
            self.config = load_config(archive_dir=root, db_path=db_path)
        else:
            self.config = load_config()

        self.root = self.config.archive_dir
        self.content_dir = self.config.content_dir
        self.wewe_db_path = self.config.wewe_rss_db_path
        self.fts_db_path = self.config.db_path

    def _connect_fts(self) -> sqlite3.Connection:
        self.fts_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.fts_db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS articles (
                doc_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                account TEXT NOT NULL,
                date TEXT NOT NULL,
                url TEXT NOT NULL,
                body TEXT NOT NULL,
                file_path TEXT NOT NULL,
                origin TEXT NOT NULL,
                has_fulltext INTEGER NOT NULL DEFAULT 0,
                file_mtime_ns INTEGER NOT NULL DEFAULT 0,
                file_size INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_articles_account_date ON articles(account, date DESC);
            CREATE INDEX IF NOT EXISTS idx_articles_date ON articles(date DESC);
            CREATE INDEX IF NOT EXISTS idx_articles_file_path ON articles(file_path) WHERE file_path != '';

            CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
                doc_id UNINDEXED,
                title_seg,
                account_seg,
                body_seg,
                tokenize='unicode61'
            );

            CREATE TABLE IF NOT EXISTS accounts (
                account TEXT PRIMARY KEY,
                mp_id TEXT NOT NULL DEFAULT '',
                intro TEXT NOT NULL DEFAULT '',
                followed INTEGER NOT NULL DEFAULT 0,
                status INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # Lightweight forward-migration if opening a pre-existing DB without mtime/size columns
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(articles)").fetchall()}
        if "file_mtime_ns" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN file_mtime_ns INTEGER NOT NULL DEFAULT 0")
        if "file_size" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN file_size INTEGER NOT NULL DEFAULT 0")

    def init_storage(self) -> dict[str, Any]:
        """Ensure `content/` and WAL-enabled `wxkit_fts.db` exist and index any existing files."""
        self.content_dir.mkdir(parents=True, exist_ok=True)
        return self.rebuild_index(full=False)

    def _read_wewe_rss_readonly(self) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """Read `feeds` and `articles` from `wewe-rss.db` strictly in read-only mode (`?mode=ro`)."""
        if not self.wewe_db_path.is_file():
            return {}, []

        ro_uri = self.wewe_db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            feeds_by_id: dict[str, dict[str, Any]] = {}
            if "feeds" in tables:
                for r in conn.execute("SELECT id, mp_name, mp_intro, status FROM feeds").fetchall():
                    mp_id = str(r["id"] or "").strip()
                    mp_name = clean_text(str(r["mp_name"] or "")).strip() or mp_id
                    feeds_by_id[mp_id] = {
                        "mp_id": mp_id,
                        "account": mp_name,
                        "intro": clean_text(str(r["mp_intro"] or "")).strip(),
                        "followed": 1,
                        "status": int(r["status"]) if r["status"] is not None else 1,
                    }

            articles: list[dict[str, Any]] = []
            if "articles" in tables:
                for r in conn.execute(
                    "SELECT id, mp_id, title, publish_time FROM articles ORDER BY publish_time DESC"
                ).fetchall():
                    art_id = str(r["id"] or "").strip()
                    mp_id = str(r["mp_id"] or "").strip()
                    acc_info = feeds_by_id.get(mp_id)
                    account = acc_info["account"] if acc_info else (mp_id or "UnknownAccount")
                    title = clean_text(str(r["title"] or "")).strip() or "Untitled"
                    date_str = format_cn_date(r["publish_time"])
                    url = (
                        clean_wechat_url(art_id)
                        if art_id.startswith(("http://", "https://"))
                        else f"https://mp.weixin.qq.com/s/{art_id}"
                    )
                    articles.append(
                        {
                            "title": title,
                            "account": account,
                            "date": date_str,
                            "url": url,
                            "body": "",
                            "file_path": "",
                            "origin": "wewe_db",
                            "has_fulltext": 0,
                            "file_mtime_ns": 0,
                            "file_size": 0,
                        }
                    )
            return feeds_by_id, articles
        finally:
            conn.close()

    def _scan_markdown_disk(self) -> dict[str, tuple[Path, int, int]]:
        """Return `{resolved_file_path: (path, st_mtime_ns, st_size)}` for all Markdown files."""
        disk_md: dict[str, tuple[Path, int, int]] = {}
        if not self.content_dir.is_dir():
            return disk_md
        for md_path in sorted(self.content_dir.rglob("*.md")):
            rel_parts = md_path.relative_to(self.content_dir).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            try:
                resolved = md_path.resolve()
                st = resolved.stat()
            except OSError:
                continue
            disk_md[str(resolved)] = (resolved, st.st_mtime_ns, st.st_size)
        return disk_md

    def _compute_doc_id(self, url: str, md_path: Path) -> str:
        root_resolved = self.root.resolve()
        rel_or_abs = (
            md_path.relative_to(root_resolved)
            if md_path.is_relative_to(root_resolved)
            else md_path
        )
        return canonical_wechat_id(url, fallback_key=f"md:{rel_or_abs}")

    def rebuild_index(self, *, full: bool = False) -> dict[str, Any]:
        """Synchronize `wxkit_fts.db` from `content/**/*.md` and optional read-only `wewe-rss.db`.

        When `full=False` (default), unchanged Markdown files are skipped by `(mtime_ns, size)` check.
        """
        disk_md = self._scan_markdown_disk()
        md_count = len(disk_md)

        wewe_exists = self.wewe_db_path.is_file()
        wewe_mtime_ns = 0
        wewe_size = 0
        if wewe_exists:
            try:
                wst = self.wewe_db_path.stat()
                wewe_mtime_ns = wst.st_mtime_ns
                wewe_size = wst.st_size
            except OSError:
                wewe_exists = False

        conn = self._connect_fts()
        try:
            self._ensure_schema(conn)

            meta_map = {
                r["key"]: r["value"]
                for r in conn.execute("SELECT key, value FROM meta").fetchall()
            }
            existing_md_rows = conn.execute(
                """
                SELECT doc_id, file_path, file_mtime_ns, file_size, account, date, title, url, origin
                FROM articles
                WHERE file_path != ''
                """
            ).fetchall()
            existing_by_path = {str(r["file_path"]): r for r in existing_md_rows}

            if full:
                changed_paths = list(disk_md.keys())
                unchanged_paths: set[str] = set()
                removed_paths = set(existing_by_path.keys()) - set(disk_md.keys())
            else:
                unchanged_paths = {
                    fp
                    for fp, (_p, mt, sz) in disk_md.items()
                    if fp in existing_by_path
                    and int(existing_by_path[fp]["file_mtime_ns"]) == mt
                    and int(existing_by_path[fp]["file_size"]) == sz
                }
                changed_paths = [fp for fp in disk_md if fp not in unchanged_paths]
                removed_paths = set(existing_by_path.keys()) - set(disk_md.keys())

            prev_wewe_mtime = int(meta_map.get("wewe_db_mtime_ns") or 0)
            prev_wewe_size = int(meta_map.get("wewe_db_size") or 0)
            wewe_changed = (
                full
                or (wewe_mtime_ns != prev_wewe_mtime)
                or (wewe_size != prev_wewe_size)
                or bool(changed_paths)
                or bool(removed_paths)
            )

            # Fast no-op return if nothing changed since last index
            if not full and not changed_paths and not removed_paths and not wewe_changed and "indexed_at" in meta_map:
                counts_row = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_indexed,
                        SUM(CASE WHEN origin = 'markdown+wewe_db' THEN 1 ELSE 0 END) AS merged_cnt,
                        SUM(CASE WHEN origin = 'wewe_db' THEN 1 ELSE 0 END) AS db_only_cnt
                    FROM articles
                    """
                ).fetchone()
                acc_cnt = int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
                merged_cnt = int(counts_row["merged_cnt"] or 0)
                db_only_cnt = int(counts_row["db_only_cnt"] or 0)
                return {
                    "ok": True,
                    "fts_db": str(self.fts_db_path),
                    "incremental": True,
                    "markdown_files": md_count,
                    "updated_files": 0,
                    "skipped_unchanged": len(unchanged_paths),
                    "removed_files": 0,
                    "wewe_db_records": int(meta_map.get("wewe_db_records") or (merged_cnt + db_only_cnt)),
                    "merged_with_markdown": merged_cnt,
                    "wewe_db_only": db_only_cnt,
                    "total_indexed": int(counts_row["total_indexed"] or 0),
                    "accounts_count": acc_cnt,
                }

            # Parse only new/modified Markdown files before entering write transaction
            claimed_doc_ids: dict[str, str] = {
                str(r["doc_id"]): str(r["file_path"])
                for r in existing_md_rows
                if str(r["file_path"]) in unchanged_paths
            }
            parsed_updates: list[dict[str, Any]] = []
            for fp in changed_paths:
                md_path, mt, sz = disk_md[fp]
                parsed = parse_markdown_file(md_path, content_root=self.content_dir)
                base_id = self._compute_doc_id(parsed["url"], md_path)
                doc_id = base_id
                if doc_id in claimed_doc_ids and claimed_doc_ids[doc_id] != fp:
                    root_resolved = self.root.resolve()
                    rel_or_abs = (
                        md_path.relative_to(root_resolved)
                        if md_path.is_relative_to(root_resolved)
                        else md_path
                    )
                    doc_id = f"{base_id}#md:{rel_or_abs}"
                claimed_doc_ids[doc_id] = fp
                parsed_updates.append(
                    {
                        "doc_id": doc_id,
                        "title": parsed["title"],
                        "account": parsed["account"],
                        "date": parsed["date"],
                        "url": parsed["url"],
                        "body": parsed["body"],
                        "file_path": fp,
                        "origin": "markdown",
                        "has_fulltext": 1,
                        "file_mtime_ns": mt,
                        "file_size": sz,
                    }
                )

            feeds_by_id: dict[str, dict[str, Any]] = {}
            db_articles: list[dict[str, Any]] = []
            if wewe_exists:
                feeds_by_id, db_articles = self._read_wewe_rss_readonly()

            with conn:
                if full:
                    conn.execute("DELETE FROM articles")
                    conn.execute("DELETE FROM articles_fts")
                else:
                    for fp in removed_paths:
                        old_id = str(existing_by_path[fp]["doc_id"])
                        conn.execute("DELETE FROM articles WHERE doc_id = ?", (old_id,))
                        conn.execute("DELETE FROM articles_fts WHERE doc_id = ?", (old_id,))

                    for rec in parsed_updates:
                        prior_rows = conn.execute(
                            """
                            SELECT doc_id FROM articles
                            WHERE file_path = ?
                               OR (file_path = '' AND (doc_id = ? OR (account = ? AND date = ? AND title = ?)))
                            """,
                            (rec["file_path"], rec["doc_id"], rec["account"], rec["date"], rec["title"]),
                        ).fetchall()
                        for pr in prior_rows:
                            pid = str(pr["doc_id"])
                            conn.execute("DELETE FROM articles WHERE doc_id = ?", (pid,))
                            conn.execute("DELETE FROM articles_fts WHERE doc_id = ?", (pid,))

                if parsed_updates:
                    upd_list = parsed_updates
                    conn.executemany(
                        """
                        INSERT INTO articles(
                            doc_id, title, account, date, url, body, file_path,
                            origin, has_fulltext, file_mtime_ns, file_size
                        ) VALUES (
                            :doc_id, :title, :account, :date, :url, :body, :file_path,
                            :origin, :has_fulltext, :file_mtime_ns, :file_size
                        )
                        """,
                        upd_list,
                    )
                    conn.executemany(
                        "INSERT INTO articles_fts(doc_id, title_seg, account_seg, body_seg) VALUES (?, ?, ?, ?)",
                        [
                            (
                                r["doc_id"],
                                segment_cjk(r["title"]),
                                segment_cjk(r["account"]),
                                segment_cjk(r["body"]),
                            )
                            for r in upd_list
                        ],
                    )

                # Reconcile read-only WeWe-RSS metadata rows cleanly
                old_wewe_ids = [
                    str(r["doc_id"])
                    for r in conn.execute("SELECT doc_id FROM articles WHERE origin = 'wewe_db'").fetchall()
                ]
                if old_wewe_ids:
                    conn.executemany("DELETE FROM articles WHERE doc_id = ?", [(i,) for i in old_wewe_ids])
                    conn.executemany("DELETE FROM articles_fts WHERE doc_id = ?", [(i,) for i in old_wewe_ids])
                conn.execute("UPDATE articles SET origin = 'markdown' WHERE origin = 'markdown+wewe_db'")

                db_merged = 0
                db_only = 0
                if db_articles:
                    cur_md = conn.execute(
                        "SELECT doc_id, account, date, title, url FROM articles WHERE has_fulltext = 1"
                    ).fetchall()
                    md_by_id = {str(r["doc_id"]): r for r in cur_md}
                    md_by_tuple = {
                        (str(r["account"]), str(r["date"]), str(r["title"])): str(r["doc_id"])
                        for r in cur_md
                    }

                    new_db_rows: dict[str, dict[str, Any]] = {}
                    for item in db_articles:
                        did = canonical_wechat_id(
                            item["url"],
                            fallback_key=f"db:{item['account']}:{item['date']}:{item['title']}",
                        )
                        tkey = (item["account"], item["date"], item["title"])
                        match_id = did if did in md_by_id else md_by_tuple.get(tkey)
                        if match_id:
                            existing_r = md_by_id[match_id]
                            new_url = existing_r["url"] or item["url"]
                            new_date = existing_r["date"] or item["date"]
                            conn.execute(
                                "UPDATE articles SET origin = 'markdown+wewe_db', url = ?, date = ? WHERE doc_id = ?",
                                (new_url, new_date, match_id),
                            )
                            db_merged += 1
                        elif did not in new_db_rows:
                            row_copy = dict(item)
                            row_copy["doc_id"] = did
                            new_db_rows[did] = row_copy
                            db_only += 1

                    if new_db_rows:
                        db_list = list(new_db_rows.values())
                        conn.executemany(
                            """
                            INSERT INTO articles(
                                doc_id, title, account, date, url, body, file_path,
                                origin, has_fulltext, file_mtime_ns, file_size
                            ) VALUES (
                                :doc_id, :title, :account, :date, :url, :body, :file_path,
                                :origin, :has_fulltext, :file_mtime_ns, :file_size
                            )
                            """,
                            db_list,
                        )
                        conn.executemany(
                            "INSERT INTO articles_fts(doc_id, title_seg, account_seg, body_seg) VALUES (?, ?, ?, ?)",
                            [
                                (
                                    r["doc_id"],
                                    segment_cjk(r["title"]),
                                    segment_cjk(r["account"]),
                                    "",
                                )
                                for r in db_list
                            ],
                        )

                # Rebuild `accounts` catalog from followed feeds + indexed articles
                accounts_map: dict[str, dict[str, Any]] = {}
                for f_info in feeds_by_id.values():
                    accounts_map[f_info["account"]] = dict(f_info)

                for ar in conn.execute("SELECT account, origin FROM articles").fetchall():
                    acc_name = str(ar["account"])
                    followed_flag = 1 if "wewe_db" in str(ar["origin"]) else 0
                    if acc_name not in accounts_map:
                        accounts_map[acc_name] = {
                            "account": acc_name,
                            "mp_id": "",
                            "intro": "",
                            "followed": followed_flag,
                            "status": 1,
                        }
                    elif followed_flag:
                        accounts_map[acc_name]["followed"] = 1

                conn.execute("DELETE FROM accounts")
                if accounts_map:
                    conn.executemany(
                        """
                        INSERT INTO accounts(account, mp_id, intro, followed, status)
                        VALUES (:account, :mp_id, :intro, :followed, :status)
                        """,
                        list(accounts_map.values()),
                    )

                total_indexed = int(conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])
                indexed_at = datetime.now(tz=CN_TZ).isoformat(timespec="seconds")
                conn.executemany(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    [
                        ("indexed_at", indexed_at),
                        ("markdown_files", str(md_count)),
                        ("wewe_db_records", str(len(db_articles))),
                        ("wewe_db_mtime_ns", str(wewe_mtime_ns)),
                        ("wewe_db_size", str(wewe_size)),
                        ("total_indexed", str(total_indexed)),
                    ],
                )

            return {
                "ok": True,
                "fts_db": str(self.fts_db_path),
                "incremental": not full,
                "markdown_files": md_count,
                "updated_files": len(parsed_updates),
                "skipped_unchanged": len(unchanged_paths),
                "removed_files": len(removed_paths),
                "wewe_db_records": len(db_articles),
                "merged_with_markdown": db_merged,
                "wewe_db_only": db_only,
                "total_indexed": total_indexed,
                "accounts_count": len(accounts_map),
            }
        finally:
            conn.close()

    def ensure_indexed(self) -> None:
        if not self.fts_db_path.is_file():
            self.rebuild_index(full=False)

    def upsert_markdown_file(self, md_path: Path) -> str:
        """Atomically insert or update a single Markdown file in `wxkit_fts.db` in O(1) without scanning `content/`."""
        resolved_md = md_path.resolve()
        st = resolved_md.stat()
        parsed = parse_markdown_file(resolved_md, content_root=self.content_dir)
        doc_id = self._compute_doc_id(parsed["url"], resolved_md)

        conn = self._connect_fts()
        try:
            self._ensure_schema(conn)
            with conn:
                prior_rows = conn.execute(
                    """
                    SELECT doc_id, origin FROM articles
                    WHERE doc_id = ? OR file_path = ? OR (account = ? AND date = ? AND title = ?)
                    """,
                    (doc_id, str(resolved_md), parsed["account"], parsed["date"], parsed["title"]),
                ).fetchall()

                origin = "markdown"
                for pr in prior_rows:
                    old_id = str(pr["doc_id"])
                    if "wewe_db" in str(pr["origin"]):
                        origin = "markdown+wewe_db"
                    conn.execute("DELETE FROM articles WHERE doc_id = ?", (old_id,))
                    conn.execute("DELETE FROM articles_fts WHERE doc_id = ?", (old_id,))

                conn.execute(
                    """
                    INSERT INTO articles(
                        doc_id, title, account, date, url, body, file_path,
                        origin, has_fulltext, file_mtime_ns, file_size
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        doc_id,
                        parsed["title"],
                        parsed["account"],
                        parsed["date"],
                        parsed["url"],
                        parsed["body"],
                        str(resolved_md),
                        origin,
                        st.st_mtime_ns,
                        st.st_size,
                    ),
                )
                conn.execute(
                    "INSERT INTO articles_fts(doc_id, title_seg, account_seg, body_seg) VALUES (?, ?, ?, ?)",
                    (
                        doc_id,
                        segment_cjk(parsed["title"]),
                        segment_cjk(parsed["account"]),
                        segment_cjk(parsed["body"]),
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO accounts(account, mp_id, intro, followed, status)
                    VALUES (?, '', '', 0, 1)
                    ON CONFLICT(account) DO NOTHING
                    """,
                    (parsed["account"],),
                )
                now_iso = datetime.now(tz=CN_TZ).isoformat(timespec="seconds")
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('updated_at', ?)",
                    (now_iso,),
                )
        finally:
            conn.close()
        return doc_id

    def save_article_markdown(
        self,
        *,
        title: str,
        account: str,
        date: str,
        url: str,
        body: str,
        overwrite: bool = True,
    ) -> Path:
        """Save article Markdown under `content/<account>/<YYYY-MM-DD>-<safe-title>.md` and atomically upsert FTS5."""
        acc_name = account or "UnknownAccount"
        acc_dir = self.content_dir / safe_filename(acc_name, max_len=40)
        acc_dir.mkdir(parents=True, exist_ok=True)
        date_prefix = format_cn_date(date) or datetime.now(tz=CN_TZ).strftime("%Y-%m-%d")
        out_path = acc_dir / f"{date_prefix}-{safe_filename(title, max_len=80)}.md"
        if overwrite or not out_path.exists():
            md_text = render_markdown_doc(
                title=title,
                account=acc_name,
                date=date_prefix,
                url=url,
                body=body,
            )
            out_path.write_text(md_text, encoding="utf-8")
        self.upsert_markdown_file(out_path)
        return out_path

    def query(
        self,
        terms: str,
        *,
        account: str = "",
        since: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """Run CJK-aware FTS5 search over local archive."""
        self.ensure_indexed()
        fts_expr, highlights = build_fts_query(terms)
        if not fts_expr:
            return {
                "ok": False,
                "terms": terms,
                "count": 0,
                "results": [],
                "error": "Query terms must contain at least one searchable character.",
            }

        cap = max(1, min(200, int(limit)))
        sql = """
            SELECT
                a.doc_id,
                a.title,
                a.account,
                a.date,
                a.url,
                a.body,
                a.file_path,
                a.origin,
                a.has_fulltext,
                bm25(articles_fts, 10.0, 5.0, 1.0) AS score
            FROM articles_fts
            JOIN articles a ON a.doc_id = articles_fts.doc_id
            WHERE articles_fts MATCH ?
        """
        params: list[Any] = [fts_expr]
        if account and account.strip():
            sql += " AND a.account = ?"
            params.append(account.strip())
        if since and since.strip():
            since_norm = format_cn_date(since.strip()) or since.strip()
            sql += " AND a.date >= ?"
            params.append(since_norm)

        sql += " ORDER BY score ASC, a.date DESC LIMIT ?"
        params.append(cap)

        conn = self._connect_fts()
        try:
            self._ensure_schema(conn)
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()

        results: list[dict[str, Any]] = [
            {
                "title": r["title"],
                "account": r["account"],
                "date": r["date"],
                "url": r["url"],
                "snippet": make_snippet(r["body"], r["title"], highlights),
                "file_path": r["file_path"],
                "origin": r["origin"],
                "has_fulltext": bool(r["has_fulltext"]),
            }
            for r in rows
        ]

        return {
            "ok": True,
            "terms": terms,
            "fts_query": fts_expr,
            "account_filter": account or None,
            "since_filter": since or None,
            "count": len(results),
            "results": results,
        }

    def list_accounts(self) -> dict[str, Any]:
        """List followed and archived accounts with article counts and date ranges."""
        self.ensure_indexed()
        conn = self._connect_fts()
        try:
            self._ensure_schema(conn)
            rows = conn.execute(
                """
                SELECT
                    ac.account,
                    ac.mp_id,
                    ac.intro,
                    ac.followed,
                    ac.status,
                    COUNT(ar.doc_id) AS total_articles,
                    SUM(CASE WHEN ar.has_fulltext = 1 THEN 1 ELSE 0 END) AS markdown_count,
                    SUM(CASE WHEN ar.has_fulltext = 0 THEN 1 ELSE 0 END) AS db_only_count,
                    MAX(NULLIF(ar.date, '')) AS latest_date
                FROM accounts ac
                LEFT JOIN articles ar ON ar.account = ac.account
                GROUP BY ac.account, ac.mp_id, ac.intro, ac.followed, ac.status
                ORDER BY ac.followed DESC, total_articles DESC, ac.account ASC
                """
            ).fetchall()
        finally:
            conn.close()

        accounts = [
            {
                "account": r["account"],
                "mp_id": r["mp_id"],
                "followed": bool(r["followed"]),
                "markdown_count": int(r["markdown_count"] or 0),
                "db_only_count": int(r["db_only_count"] or 0),
                "total_articles": int(r["total_articles"] or 0),
                "latest_date": r["latest_date"] or "",
                "intro": r["intro"],
            }
            for r in rows
        ]
        return {
            "ok": True,
            "count": len(accounts),
            "total_articles": sum(a["total_articles"] for a in accounts),
            "total_markdown": sum(a["markdown_count"] for a in accounts),
            "accounts": accounts,
        }

    def inspect_fts_health(self) -> dict[str, Any]:
        """Return non-destructive SQLite WAL + FTS5 health and index statistics for `wxkit doctor`."""
        mem = sqlite3.connect(":memory:")
        try:
            mem.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x, tokenize='unicode61')")
            fts5_available = True
        except sqlite3.OperationalError:
            fts5_available = False
        finally:
            mem.close()

        db_exists = self.fts_db_path.is_file()
        stats: dict[str, Any] = {
            "fts5_available": fts5_available,
            "db_path": str(self.fts_db_path),
            "db_exists": db_exists,
            "journal_mode": None,
            "total_articles": 0,
            "markdown_articles": 0,
            "accounts_count": 0,
        }
        if not db_exists or not fts5_available:
            return stats

        conn = self._connect_fts()
        try:
            self._ensure_schema(conn)
            jmode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_cnt,
                    SUM(CASE WHEN has_fulltext = 1 THEN 1 ELSE 0 END) AS md_cnt
                FROM articles
                """
            ).fetchone()
            acc_cnt = int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
            stats.update(
                {
                    "journal_mode": jmode,
                    "total_articles": int(row["total_cnt"] or 0),
                    "markdown_articles": int(row["md_cnt"] or 0),
                    "accounts_count": acc_cnt,
                }
            )
        finally:
            conn.close()
        return stats

    def sync_wewe_rss(
        self,
        *,
        feed_url: str | None = None,
        auth_code: str | None = None,
        hours: int = 168,
        session: HttpSession | None = None,
        http_getter: Callable[[str, dict[str, str], int], bytes] | None = None,
    ) -> dict[str, Any]:
        """Pull recent articles from local WeWe-RSS Atom/RSS feed into `content/` and incrementally refresh FTS5."""
        resolved_feed_url = (feed_url if feed_url is not None and feed_url.strip() else self.config.wewe_rss_url)
        resolved_auth = auth_code if auth_code is not None else self.config.wewe_rss_auth_code

        http = session or get_shared_session(
            connect_timeout=self.config.connect_timeout,
            read_timeout=self.config.read_timeout,
        )

        def _default_get(url: str, headers: dict[str, str], timeout: int) -> bytes:
            _final_u, body_bytes = http.get_bytes(
                url,
                headers=headers,
                connect_timeout=self.config.connect_timeout,
                read_timeout=float(timeout),
            )
            return body_bytes

        getter = http_getter or _default_get
        parsed_u = urllib.parse.urlsplit(resolved_feed_url)
        qs = dict(urllib.parse.parse_qsl(parsed_u.query, keep_blank_values=True))
        qs.setdefault("mode", "fulltext")
        qs.setdefault("limit", "100")
        if resolved_auth and "code" not in qs:
            qs["code"] = resolved_auth
        full_url = urllib.parse.urlunsplit(
            (parsed_u.scheme, parsed_u.netloc, parsed_u.path, urllib.parse.urlencode(qs), "")
        )

        headers = {"Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml"}
        if resolved_auth:
            headers["Authorization"] = resolved_auth

        try:
            xml_bytes = getter(full_url, headers, 30)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return {
                "ok": False,
                "reachable": False,
                "feed_url": resolved_feed_url,
                "error": (
                    f"Local WeWe-RSS is not reachable at {resolved_feed_url} ({exc}). "
                    "Start local WeWe-RSS when you need subscription sync, or use `wxkit search` / `wxkit fetch <url> --save`."
                ),
            }

        try:
            entries = _parse_feed_xml(xml_bytes)
        except ET.ParseError as exc:
            return {
                "ok": False,
                "reachable": True,
                "feed_url": resolved_feed_url,
                "error": f"Invalid Atom/RSS XML returned from {resolved_feed_url}: {exc}",
            }

        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))
        saved_files: list[str] = []
        skipped_existing = 0
        skipped_old = 0

        for entry in entries:
            pub_dt = entry["published_dt"]
            if pub_dt is not None and pub_dt < cutoff:
                skipped_old += 1
                continue

            raw_html = entry["html"]
            url = clean_wechat_url(entry["url"])
            account = entry["account"]
            title = entry["title"]
            date_str = (
                pub_dt.astimezone(CN_TZ).strftime("%Y-%m-%d")
                if pub_dt is not None
                else datetime.now(tz=CN_TZ).strftime("%Y-%m-%d")
            )

            parsed_wx = parse_wechat_html(raw_html, url=url) if raw_html else {"ok": False}
            if parsed_wx.get("ok"):
                title = title or str(parsed_wx["title"])
                account = account or str(parsed_wx["account"])
                if not pub_dt and parsed_wx.get("date"):
                    date_str = str(parsed_wx["date"])
                body = str(parsed_wx["body"])
            else:
                body = html_to_markdown(raw_html)

            account = account or "UnknownAccount"
            title = title or "Untitled"
            acc_dir = self.content_dir / safe_filename(account, max_len=40)
            target_path = acc_dir / f"{date_str}-{safe_filename(title, max_len=80)}.md"
            if target_path.exists():
                skipped_existing += 1
                continue

            acc_dir.mkdir(parents=True, exist_ok=True)
            doc_md = render_markdown_doc(
                title=title,
                account=account,
                date=date_str,
                url=url,
                body=body,
            )
            target_path.write_text(doc_md, encoding="utf-8")
            saved_files.append(str(target_path))

        index_stats = self.rebuild_index(full=False)
        return {
            "ok": True,
            "reachable": True,
            "feed_url": resolved_feed_url,
            "window_hours": hours,
            "feed_entries": len(entries),
            "saved_new": len(saved_files),
            "skipped_existing": skipped_existing,
            "skipped_outside_window": skipped_old,
            "saved_files": saved_files,
            "index": index_stats,
        }


def _parse_iso_or_rfc822(val: str) -> datetime | None:
    s = (val or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_feed_xml(xml_bytes: bytes) -> list[dict[str, Any]]:
    """Parse Atom 1.0 or RSS 2.0 XML into uniform entry dicts using stdlib ElementTree."""
    root = ET.fromstring(xml_bytes)
    rtag = _local_tag(root.tag)
    entries: list[dict[str, Any]] = []

    if rtag == "feed":
        feed_title = ""
        for child in root:
            if _local_tag(child.tag) == "title" and child.text:
                feed_title = clean_text(child.text).strip()
                break
        for child in root:
            if _local_tag(child.tag) != "entry":
                continue
            title = ""
            url = ""
            account = ""
            pub_raw = ""
            content_html = ""
            summary_html = ""
            for sub in child:
                st = _local_tag(sub.tag)
                if st == "title" and sub.text:
                    title = clean_text(sub.text).strip()
                elif st == "link":
                    href = (sub.attrib.get("href") or "").strip()
                    rel = (sub.attrib.get("rel") or "alternate").strip()
                    if href and (rel == "alternate" or not url):
                        url = href
                elif st == "id" and not url and sub.text and sub.text.strip().startswith("http"):
                    url = sub.text.strip()
                elif st == "author":
                    for a_sub in sub:
                        if _local_tag(a_sub.tag) == "name" and a_sub.text:
                            account = clean_text(a_sub.text).strip()
                elif st == "published" and sub.text:
                    pub_raw = sub.text.strip()
                elif st == "updated" and not pub_raw and sub.text:
                    pub_raw = sub.text.strip()
                elif st == "content" and sub.text:
                    content_html = sub.text
                elif st == "summary" and sub.text:
                    summary_html = sub.text

            if not account and feed_title and feed_title.lower() not in {"wewe-rss", "all"}:
                account = feed_title

            entries.append(
                {
                    "title": title,
                    "url": url,
                    "account": account,
                    "published_dt": _parse_iso_or_rfc822(pub_raw),
                    "html": content_html or summary_html,
                }
            )
        return entries

    channel = next((c for c in root if _local_tag(c.tag) == "channel"), root)
    chan_title = ""
    for c in channel:
        if _local_tag(c.tag) == "title" and c.text:
            chan_title = clean_text(c.text).strip()
            break
    for item in channel:
        if _local_tag(item.tag) != "item":
            continue
        title = ""
        url = ""
        account = ""
        pub_raw = ""
        content_html = ""
        desc_html = ""
        for sub in item:
            st = _local_tag(sub.tag)
            if st == "title" and sub.text:
                title = clean_text(sub.text).strip()
            elif st == "link" and sub.text:
                url = sub.text.strip()
            elif st in ("author", "creator") and sub.text:
                account = clean_text(sub.text).strip()
            elif st == "pubdate" and sub.text:
                pub_raw = sub.text.strip()
            elif st == "encoded" and sub.text:
                content_html = sub.text
            elif st == "description" and sub.text:
                desc_html = sub.text
        if not account and chan_title and chan_title.lower() not in {"wewe-rss", "all"}:
            account = chan_title
        entries.append(
            {
                "title": title,
                "url": url,
                "account": account,
                "published_dt": _parse_iso_or_rfc822(pub_raw),
                "html": content_html or desc_html,
            }
        )
    return entries
