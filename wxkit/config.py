"""Unified 4-layer configuration for wxkit (CLI args > env vars > config.toml > built-in defaults)."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

DEFAULT_WEWE_RSS_URL = "http://127.0.0.1:4000/feeds/all.atom"
DEFAULT_WEWE_RSS_AUTH_CODE = ""
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 15.0
DEFAULT_WXCLAW_BOT = ""


def default_config_dir() -> Path:
    return Path.home() / ".config" / "wxkit"


def default_config_path() -> Path:
    return default_config_dir() / "config.toml"


def default_archive_dir() -> Path:
    return Path.home() / ".local" / "share" / "wxkit"


def _expand_path(raw: str | Path) -> Path:
    return Path(os.path.expandvars(str(raw))).expanduser().resolve()


def _pick_str(*candidates: Any, default: str = "") -> str:
    for item in candidates:
        if item is not None:
            s = str(item).strip()
            if s != "":
                return s
    return default


def _pick_optional_str(*candidates: Any, default: str = "") -> str:
    """Pick first non-None candidate (preserving explicit empty string overrides)."""
    for item in candidates:
        if item is not None:
            return str(item).strip()
    return default


def _pick_float(*candidates: Any, default: float) -> float:
    for item in candidates:
        if item is None or str(item).strip() == "":
            continue
        try:
            val = float(item)
            if val > 0:
                return val
        except (TypeError, ValueError):
            continue
    return default


@dataclass(frozen=True)
class WxkitConfig:
    """Resolved runtime configuration across all 4 precedence layers."""

    config_path: Path
    config_exists: bool
    archive_dir: Path
    db_path: Path
    wewe_rss_db_path: Path
    wewe_rss_url: str = DEFAULT_WEWE_RSS_URL
    wewe_rss_auth_code: str = DEFAULT_WEWE_RSS_AUTH_CODE
    wxclaw_bot: str = DEFAULT_WXCLAW_BOT
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT
    read_timeout: float = DEFAULT_READ_TIMEOUT

    @property
    def content_dir(self) -> Path:
        return self.archive_dir / "content"

    def is_default_archive_dir(self) -> bool:
        return self.archive_dir.resolve() == default_archive_dir().resolve()

    def to_public_dict(self) -> dict[str, Any]:
        """Return non-secret configuration dictionary safe for CLI/doctor JSON output."""
        return {
            "config_path": str(self.config_path),
            "config_exists": self.config_exists,
            "archive_dir": str(self.archive_dir),
            "content_dir": str(self.content_dir),
            "db_path": str(self.db_path),
            "wewe_rss_db_path": str(self.wewe_rss_db_path),
            "wewe_rss_url": self.wewe_rss_url,
            "wewe_rss_auth_configured": bool(self.wewe_rss_auth_code),
            "wxclaw_bot_configured": bool(self.wxclaw_bot),
            "connect_timeout": self.connect_timeout,
            "read_timeout": self.read_timeout,
            "is_default_archive_dir": self.is_default_archive_dir(),
        }


def _read_toml_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    return data if isinstance(data, dict) else {}


def load_config(
    *,
    config_path: str | Path | None = None,
    archive_dir: str | Path | None = None,
    db_path: str | Path | None = None,
    wewe_rss_db_path: str | Path | None = None,
    wewe_rss_url: str | None = None,
    wewe_rss_auth_code: str | None = None,
    wxclaw_bot: str | None = None,
    connect_timeout: float | None = None,
    read_timeout: float | None = None,
    env: Mapping[str, str] | None = None,
) -> WxkitConfig:
    """Resolve configuration in 4-layer order:
    1. Explicit CLI / caller arguments
    2. Environment variables (`WXKIT_*`)
    3. User TOML file (`~/.config/wxkit/config.toml` or `WXKIT_CONFIG`)
    4. Built-in safe defaults (`~/.local/share/wxkit`, etc.)
    """
    environ = os.environ if env is None else env

    cfg_raw = _pick_str(
        config_path,
        environ.get("WXKIT_CONFIG"),
        default=str(default_config_path()),
    )
    resolved_cfg_path = _expand_path(cfg_raw)
    cfg_exists = resolved_cfg_path.is_file()
    toml_data = _read_toml_file(resolved_cfg_path) if cfg_exists else {}

    # Support both flat keys and optional `[archive]`, `[wewe_rss]`, `[http]` sections
    archive_tbl = toml_data.get("archive") if isinstance(toml_data.get("archive"), dict) else {}
    wewe_tbl = toml_data.get("wewe_rss") if isinstance(toml_data.get("wewe_rss"), dict) else {}
    wxclaw_tbl = toml_data.get("wxclaw") if isinstance(toml_data.get("wxclaw"), dict) else {}
    http_tbl = toml_data.get("http") if isinstance(toml_data.get("http"), dict) else {}

    raw_archive = _pick_str(
        archive_dir,
        environ.get("WXKIT_ARCHIVE_DIR"),
        toml_data.get("archive_dir"),
        archive_tbl.get("archive_dir"),
        archive_tbl.get("dir"),
        default=str(default_archive_dir()),
    )
    resolved_archive = _expand_path(raw_archive)

    raw_db = _pick_str(
        db_path,
        environ.get("WXKIT_DB_PATH"),
        toml_data.get("db_path"),
        archive_tbl.get("db_path"),
        default="",
    )
    resolved_db = _expand_path(raw_db) if raw_db else (resolved_archive / "data" / "wxkit_fts.db")

    raw_wewe_db = _pick_str(
        wewe_rss_db_path,
        environ.get("WXKIT_WEWE_RSS_DB_PATH"),
        toml_data.get("wewe_rss_db_path"),
        wewe_tbl.get("db_path"),
        default="",
    )
    resolved_wewe_db = (
        _expand_path(raw_wewe_db)
        if raw_wewe_db
        else (resolved_archive / "wewe-rss" / "data" / "wewe-rss.db")
    )

    resolved_wewe_url = _pick_str(
        wewe_rss_url,
        environ.get("WXKIT_WEWE_RSS_URL"),
        toml_data.get("wewe_rss_url"),
        wewe_tbl.get("url"),
        wewe_tbl.get("feed_url"),
        default=DEFAULT_WEWE_RSS_URL,
    )

    env_auth = environ.get("WXKIT_WEWE_RSS_AUTH_CODE")
    toml_auth = (
        toml_data.get("wewe_rss_auth_code")
        if "wewe_rss_auth_code" in toml_data
        else wewe_tbl.get("auth_code")
    )
    resolved_auth = _pick_optional_str(
        wewe_rss_auth_code,
        env_auth,
        toml_auth,
        default=DEFAULT_WEWE_RSS_AUTH_CODE,
    )
    resolved_wxclaw_bot = _pick_str(
        wxclaw_bot,
        environ.get("WXKIT_WXCLAW_BOT"),
        toml_data.get("wxclaw_bot"),
        wxclaw_tbl.get("bot"),
        default=DEFAULT_WXCLAW_BOT,
    )

    resolved_connect_timeout = _pick_float(
        connect_timeout,
        environ.get("WXKIT_CONNECT_TIMEOUT"),
        toml_data.get("connect_timeout"),
        http_tbl.get("connect_timeout"),
        default=DEFAULT_CONNECT_TIMEOUT,
    )
    resolved_read_timeout = _pick_float(
        read_timeout,
        environ.get("WXKIT_READ_TIMEOUT"),
        toml_data.get("read_timeout"),
        http_tbl.get("read_timeout"),
        default=DEFAULT_READ_TIMEOUT,
    )

    return WxkitConfig(
        config_path=resolved_cfg_path,
        config_exists=cfg_exists,
        archive_dir=resolved_archive,
        db_path=resolved_db,
        wewe_rss_db_path=resolved_wewe_db,
        wewe_rss_url=resolved_wewe_url,
        wewe_rss_auth_code=resolved_auth,
        wxclaw_bot=resolved_wxclaw_bot,
        connect_timeout=resolved_connect_timeout,
        read_timeout=resolved_read_timeout,
    )


def render_starter_config_toml(archive_dir: str = "~/.local/share/wxkit") -> str:
    """Render clean starter `~/.config/wxkit/config.toml` content."""
    escaped_archive = json.dumps(archive_dir, ensure_ascii=False)
    return "\n".join(
        [
            "# wxkit configuration (~/.config/wxkit/config.toml)",
            "# Precedence: CLI flags > WXKIT_* environment variables > config.toml > defaults.",
            "",
            "# Root directory storing `content/<account>/<YYYY-MM-DD>-<title>.md` and `data/wxkit_fts.db`.",
            "# Point this to any folder (e.g., an Obsidian vault subfolder or shared research archive).",
            f"archive_dir = {escaped_archive}",
            "",
            "# Optional explicit SQLite FTS5 index path (defaults to `<archive_dir>/data/wxkit_fts.db`).",
            '# db_path = "~/.local/share/wxkit/data/wxkit_fts.db"',
            "",
            "# Optional local WeWe-RSS Atom/RSS endpoint & auth code for `wxkit sync`.",
            f'wewe_rss_url = "{DEFAULT_WEWE_RSS_URL}"',
            'wewe_rss_auth_code = ""',
            "",
            "# Optional wxclaw bot used for WeRead login notifications.",
            '# wxclaw_bot = "my-bot"',
            "",
            "# HTTP transport timeouts in seconds.",
            f"connect_timeout = {DEFAULT_CONNECT_TIMEOUT}",
            f"read_timeout = {DEFAULT_READ_TIMEOUT}",
            "",
        ]
    )


def write_starter_config(
    config_path: Path,
    *,
    archive_dir: str | Path | None = None,
    overwrite: bool = False,
) -> tuple[Path, bool]:
    """Create or update `config.toml` with restrictive user-only permissions (`0600`).

    Returns `(config_path, created_or_updated)`.
    """
    target = config_path.expanduser().resolve()
    if target.exists() and not overwrite:
        return target, False

    target.parent.mkdir(parents=True, exist_ok=True)
    archive_display = str(archive_dir) if archive_dir is not None else "~/.local/share/wxkit"
    content = render_starter_config_toml(archive_display)
    tmp_path = target.with_suffix(".toml.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    tmp_path.replace(target)
    return target, True
