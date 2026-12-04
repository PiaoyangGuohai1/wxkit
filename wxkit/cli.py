#!/usr/bin/env python3
"""wxkit CLI — WeChat Official Account search, Markdown archiver, CJK FTS5 search, and MCP lifecycle."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    WxkitConfig,
    default_archive_dir,
    default_config_dir,
    default_config_path,
    load_config,
    write_starter_config,
)
from .fetch import fetch_article
from .mcp_server import TOOLS, serve_mcp_stdio
from .search import search_wechat
from .store import ArchiveStore
from .updater import run_update


def _emit_json(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cfg_from_args(args: argparse.Namespace) -> WxkitConfig:
    return load_config(
        config_path=getattr(args, "config", None),
        archive_dir=getattr(args, "archive_dir", None),
        db_path=getattr(args, "db_path", None),
    )


def cmd_search(args: argparse.Namespace) -> int:
    cfg = _cfg_from_args(args)
    res = search_wechat(args.query, limit=args.limit, web_only=args.web, config=cfg)
    if args.json:
        _emit_json(res)
        return 0 if res.get("ok") else 1

    if not res.get("ok"):
        print(f"[ERR] {res.get('error')}", file=sys.stderr)
        return 1

    meta_flags = [f"source={res['source']}", f"count={res['count']}"]
    if res.get("captcha_blocked"):
        meta_flags.append("captcha_blocked=true (fell back cleanly)")
    print(f"Search: {res['query']!r} ({', '.join(meta_flags)})")
    for idx, item in enumerate(res.get("results", []), 1):
        acc = item.get("account") or "-"
        dt = item.get("date") or "-"
        perm = "yes" if item.get("permanent") else "no"
        print(f"\n{idx}. {item['title']}")
        print(f"   Account: {acc} | Date: {dt} | Source: {item['source']} | Permanent: {perm}")
        print(f"   URL: {item['url']}")
        if item.get("snippet"):
            print(f"   Snippet: {item['snippet']}")
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = _cfg_from_args(args)
    store = ArchiveStore(config=cfg)
    res = fetch_article(
        args.url,
        save=args.save,
        download_images=bool(getattr(args, "images", False)),
        store=store,
        config=cfg,
    )
    if args.json:
        _emit_json(res)
        return 0 if res.get("ok") else 1

    if not res.get("ok"):
        print(f"[ERR] {res.get('error')}", file=sys.stderr)
        return 1

    print(res["markdown"], end="")
    if res.get("images_note"):
        print(f"\n[WARN] {res['images_note']}", file=sys.stderr)
    if res.get("saved_path"):
        dl_cnt = len(res.get("downloaded_images") or [])
        img_suffix = f" ({dl_cnt} image(s) -> _assets/)" if dl_cnt else ""
        print(f"\n[saved] {res['saved_path']}{img_suffix}", file=sys.stderr)
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    cfg = _cfg_from_args(args)
    store = ArchiveStore(config=cfg)
    res = store.rebuild_index(full=bool(args.full))
    if args.json:
        _emit_json(res)
        return 0

    mode = "incremental" if res.get("incremental") else "full"
    print(
        f"Indexed {res['total_indexed']} articles across {res['accounts_count']} accounts ({mode}) -> {res['fts_db']}\n"
        f"  markdown_files={res['markdown_files']} (updated={res['updated_files']}, "
        f"skipped_unchanged={res['skipped_unchanged']}, removed={res['removed_files']})\n"
        f"  wewe_db_records={res['wewe_db_records']} "
        f"(merged={res['merged_with_markdown']}, db_only={res['wewe_db_only']})"
    )
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    cfg = _cfg_from_args(args)
    store = ArchiveStore(config=cfg)
    res = store.query(
        args.terms,
        account=args.account or "",
        since=args.since or "",
        limit=args.limit,
    )
    if args.json:
        _emit_json(res)
        return 0 if res.get("ok") else 1

    if not res.get("ok"):
        print(f"[ERR] {res.get('error')}", file=sys.stderr)
        return 1

    print(f"Local FTS5 query: {res['terms']!r} -> {res['count']} hit(s)")
    for idx, item in enumerate(res.get("results", []), 1):
        tag = "MD" if item.get("has_fulltext") else "DB-meta"
        print(f"\n{idx}. [{tag}] {item['date'] or '-'} | {item['account']} | {item['title']}")
        if item.get("file_path"):
            print(f"   File: {item['file_path']}")
        if item.get("url"):
            print(f"   URL:  {item['url']}")
        if item.get("snippet") and item["snippet"] != item["title"]:
            print(f"   Snippet: {item['snippet']}")
    return 0


def cmd_accounts(args: argparse.Namespace) -> int:
    cfg = _cfg_from_args(args)
    store = ArchiveStore(config=cfg)
    res = store.list_accounts()
    if args.json:
        _emit_json(res)
        return 0

    print(
        f"Accounts: {res['count']} | Total articles: {res['total_articles']} "
        f"(fulltext Markdown: {res['total_markdown']})"
    )
    print(f"{'ACCOUNT':20s} {'FOLLOWED':8s} {'MD':5s} {'DB_ONLY':7s} {'TOTAL':6s} {'LATEST':12s}")
    print("-" * 68)
    for acc in res.get("accounts", []):
        fol = "yes" if acc["followed"] else "saved"
        print(
            f"{acc['account'][:20]:20s} {fol:8s} {acc['markdown_count']:5d} "
            f"{acc['db_only_count']:7d} {acc['total_articles']:6d} {acc['latest_date'] or '-':12s}"
        )
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    cfg = _cfg_from_args(args)
    store = ArchiveStore(config=cfg)
    res = store.sync_wewe_rss(
        feed_url=args.feed_url,
        auth_code=args.auth_code,
        hours=args.hours,
    )
    if args.json:
        _emit_json(res)
        return 0 if res.get("ok") else 1

    if not res.get("ok"):
        print(f"[ERR] {res.get('error')}", file=sys.stderr)
        return 1

    print(
        f"Synced from {res['feed_url']} (window={res['window_hours']}h): "
        f"entries={res['feed_entries']}, saved_new={res['saved_new']}, "
        f"skipped_existing={res['skipped_existing']}, total_indexed={res['index']['total_indexed']}"
    )
    for p in res.get("saved_files", []):
        print(f"  + {p}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    raw_cfg_path = (
        getattr(args, "config", None)
        or os.environ.get("WXKIT_CONFIG")
        or str(default_config_path())
    )
    cfg_path = Path(os.path.expandvars(raw_cfg_path)).expanduser().resolve()
    explicit_archive = getattr(args, "archive_dir", None)
    should_overwrite = bool(args.force or explicit_archive is not None)

    written_path, config_written = write_starter_config(
        cfg_path,
        archive_dir=explicit_archive,
        overwrite=should_overwrite,
    )
    cfg = load_config(
        config_path=written_path,
        archive_dir=explicit_archive,
        db_path=getattr(args, "db_path", None),
    )
    store = ArchiveStore(config=cfg)
    idx_stats = store.init_storage()

    payload = {
        "ok": True,
        "config_path": str(cfg.config_path),
        "config_written": config_written,
        "archive_dir": str(cfg.archive_dir),
        "content_dir": str(cfg.content_dir),
        "db_path": str(cfg.db_path),
        "total_indexed": idx_stats["total_indexed"],
    }
    if args.json:
        _emit_json(payload)
        return 0

    status_word = "Created/updated" if config_written else "Kept existing"
    print(f"[OK] {status_word} config: {cfg.config_path}")
    print(f"[OK] Initialized archive content dir: {cfg.content_dir}")
    print(f"[OK] Initialized SQLite FTS5 WAL index: {cfg.db_path} ({idx_stats['total_indexed']} articles)")
    return 0


def cmd_mcp_config(args: argparse.Namespace) -> int:
    mcp_json_obj = {
        "mcpServers": {
            "wxkit": {
                "command": "wxkit",
                "args": ["mcp"],
            }
        }
    }
    json_block = json.dumps(mcp_json_obj, indent=2)
    client = args.client

    if client == "json":
        print(json_block)
        return 0

    if client == "orca":
        print(
            "# Option 1 — Install Native Orca Plugin (recommended, mounts wxkit MCP server host-wide):\n"
            "orca plugin install PiaoyangGuohai1/wxkit\n\n"
            "# Option 2 — Attach wxkit MCP server to a single Orca bot via CLI:\n"
            'orca bot tools add "wxkit mcp" --name wxkit'
        )
        return 0

    if client == "claude":
        print(
            "# Register wxkit MCP server globally in Claude Code:\n"
            "claude mcp add --scope user wxkit -- wxkit mcp\n\n"
            "# Or merge into ~/.claude.json:\n"
            f"{json_block}"
        )
        return 0

    if client == "codex":
        print(
            "# Register wxkit MCP server in OpenAI Codex CLI:\n"
            "codex mcp add wxkit -- wxkit mcp\n\n"
            "# Or add to ~/.codex/config.toml:\n"
            "[mcp_servers.wxkit]\n"
            'command = "wxkit"\n'
            'args = ["mcp"]'
        )
        return 0

    return 1


def _probe_directory_rw(target: Path) -> tuple[bool, bool, str]:
    """Return `(exists, writable, detail)` without leaving files behind."""
    resolved = target.expanduser().resolve()
    if resolved.exists():
        if not resolved.is_dir():
            return True, False, f"{resolved} exists but is not a directory"
        readable = os.access(resolved, os.R_OK | os.X_OK)
        writable = os.access(resolved, os.W_OK | os.X_OK)
        return True, bool(readable and writable), "directory exists and is readable/writable" if (readable and writable) else "insufficient r/w permissions"

    cur = resolved.parent
    while not cur.exists() and cur.parent != cur:
        cur = cur.parent
    can_create = cur.is_dir() and os.access(cur, os.W_OK | os.X_OK)
    return (
        False,
        bool(can_create),
        f"not yet created (parent {cur} is {'writable' if can_create else 'not writable'})",
    )


def _check_mcp_subprocess(env_overrides: dict[str, str]) -> dict[str, Any]:
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "wxkit", "mcp"],
            input=payload,
            capture_output=True,
            text=True,
            env={**os.environ, **env_overrides},
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr.strip() or f"exit code {proc.returncode}"}
        lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
        if len(lines) < 2:
            return {"ok": False, "error": "incomplete MCP handshake response"}
        server_info = (lines[0].get("result") or {}).get("serverInfo") or {}
        listed_tools = [t.get("name") for t in ((lines[1].get("result") or {}).get("tools") or [])]
        expected_names = [t["name"] for t in TOOLS]
        ok = server_info.get("name") == "wxkit" and set(listed_tools) == set(expected_names)
        return {
            "ok": ok,
            "server_version": server_info.get("version"),
            "tools": listed_tools,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def collect_doctor_report(args: argparse.Namespace | None = None) -> dict[str, Any]:
    """Collect non-destructive health diagnostics without creating or modifying user files."""
    ns = args if args is not None else argparse.Namespace()
    py_ok = sys.version_info >= (3, 12)
    py_check = {
        "ok": py_ok,
        "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "executable": sys.executable,
        "wxkit_version": __version__,
        "cli_on_path": shutil.which("wxkit"),
    }

    raw_cfg_path = (
        getattr(ns, "config", None)
        or os.environ.get("WXKIT_CONFIG")
        or str(default_config_path())
    )
    resolved_cfg_path = Path(os.path.expandvars(raw_cfg_path)).expanduser().resolve()
    cfg_parse_ok = True
    cfg_error = ""
    cfg: WxkitConfig | None = None
    try:
        cfg = _cfg_from_args(ns)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        cfg_parse_ok = False
        cfg_error = str(exc)

    cfg_check: dict[str, Any] = {
        "ok": cfg_parse_ok,
        "config_path": str(resolved_cfg_path),
        "exists": resolved_cfg_path.is_file(),
    }
    if cfg_error:
        cfg_check["error"] = cfg_error
    elif cfg is not None:
        cfg_check["resolved"] = cfg.to_public_dict()

    if cfg is not None:
        arch_exists, arch_writable, arch_detail = _probe_directory_rw(cfg.archive_dir)
        archive_check = {
            "ok": arch_writable,
            "archive_dir": str(cfg.archive_dir),
            "exists": arch_exists,
            "writable": arch_writable,
            "detail": arch_detail,
        }
        fts_stats = ArchiveStore(config=cfg).inspect_fts_health()
        fts_ok = bool(fts_stats["fts5_available"]) and (
            not fts_stats["db_exists"] or fts_stats["journal_mode"] == "wal"
        )
        fts_check = {"ok": fts_ok, **fts_stats}
        mcp_env = {
            "WXKIT_CONFIG": str(cfg.config_path),
            "WXKIT_ARCHIVE_DIR": str(cfg.archive_dir),
            "WXKIT_DB_PATH": str(cfg.db_path),
        }
    else:
        archive_check = {"ok": False, "detail": "skipped due to invalid config.toml"}
        fts_check = {"ok": False, "detail": "skipped due to invalid config.toml"}
        mcp_env = {}

    mcp_check = _check_mcp_subprocess(mcp_env) if cfg_parse_ok else {"ok": False, "error": "invalid config.toml"}
    overall_ok = all(
        c.get("ok")
        for c in (py_check, cfg_check, archive_check, fts_check, mcp_check)
    )

    return {
        "ok": overall_ok,
        "checks": {
            "python": py_check,
            "config": cfg_check,
            "archive": archive_check,
            "sqlite_fts5": fts_check,
            "mcp_server": mcp_check,
        },
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    report = collect_doctor_report(args)
    overall_ok = bool(report["ok"])
    checks = report["checks"]
    py_check = checks["python"]
    cfg_check = checks["config"]
    archive_check = checks["archive"]
    fts_check = checks["sqlite_fts5"]
    mcp_check = checks["mcp_server"]

    if args.json:
        _emit_json(report)
        return 0 if overall_ok else 1

    def _tag(flag: bool) -> str:
        return "[OK]  " if flag else "[FAIL]"

    print(f"wxkit doctor (v{__version__})")
    print(f"  {_tag(py_check['ok'])} Python {py_check['version']} ({py_check['executable']})")
    cfg_note = "loaded" if cfg_check["exists"] else "not created yet (using defaults; run `wxkit init`)"
    if not cfg_check["ok"]:
        cfg_note = f"parse error: {cfg_check.get('error')}"
    print(f"  {_tag(cfg_check['ok'])} Config: {cfg_check['config_path']} ({cfg_note})")
    if cfg_check["ok"] and "archive_dir" in archive_check:
        print(f"  {_tag(archive_check['ok'])} Archive dir: {archive_check['archive_dir']} ({archive_check['detail']})")
        db_note = (
            f"WAL={fts_check['journal_mode']}, articles={fts_check['total_articles']}, accounts={fts_check['accounts_count']}"
            if fts_check.get("db_exists")
            else "FTS5 compiled & ready (DB will initialize on `wxkit init` or first save)"
        )
        print(f"  {_tag(fts_check['ok'])} SQLite FTS5: {fts_check['db_path']} ({db_note})")
    print(
        f"  {_tag(mcp_check['ok'])} MCP stdio server: "
        + (f"{len(mcp_check.get('tools', []))} tools ready" if mcp_check["ok"] else str(mcp_check.get("error")))
    )
    return 0 if overall_ok else 1


def cmd_update(args: argparse.Namespace) -> int:
    res = run_update(
        check_only=bool(args.check),
        ref=args.ref,
        no_post=bool(args.no_post),
        doctor_runner=lambda: collect_doctor_report(args),
    )
    if args.json:
        _emit_json(res)
        return 0 if res.get("ok") else 1

    if not res.get("ok") and not res.get("update_ok"):
        print(f"[ERR] {res.get('error')}", file=sys.stderr)
        for dirty_line in res.get("dirty_files") or []:
            print(f"  {dirty_line}", file=sys.stderr)
        if res.get("fallback_commands"):
            print("Fallback commands:", file=sys.stderr)
            for fb in res["fallback_commands"]:
                print(f"  {fb}", file=sys.stderr)
        return 1

    mode = res.get("install_mode", "unknown")
    if res.get("check_only"):
        inst_ver = res.get("installed_version", __version__)
        if res.get("remote_source") == "github_release":
            tag = res.get("latest_tag") or res.get("latest_version") or "unknown"
            if res.get("update_available"):
                print(f"wxkit update check ({mode}): update available (installed v{inst_ver} -> latest {tag})")
                print(f"  Release: {res.get('release_url')}")
                print("  Run `wxkit update` to upgrade.")
            else:
                print(f"wxkit update check ({mode}): already up to date (v{inst_ver}, latest {tag})")
        else:
            rem_short = (res.get("remote_commit") or "")[:7] or "unknown"
            loc_short = (res.get("local_head") or "")[:7]
            branch_label = res.get("ref") or "main"
            if res.get("update_available") is True:
                print(
                    f"wxkit update check ({mode}): update available "
                    f"(local {loc_short or inst_ver} -> remote {branch_label}@{rem_short})"
                )
                print("  Run `wxkit update` to upgrade.")
            elif res.get("up_to_date") is True:
                print(f"wxkit update check ({mode}): already up to date at {branch_label}@{rem_short} (v{inst_ver})")
            else:
                print(
                    f"wxkit update check ({mode}): installed v{inst_ver}; "
                    f"latest {branch_label} commit is {rem_short} (run `wxkit update` to install latest commit)"
                )
        return 0

    action = res.get("action")
    if action == "git_pull_ff_only":
        before_short = (res.get("before_head") or "")[:7]
        after_short = (res.get("after_head") or "")[:7]
        if res.get("updated"):
            detail = f" ({before_short} -> {after_short})" if (before_short and after_short) else ""
            print(f"[OK] Updated editable checkout via `git pull --ff-only`{detail}")
        else:
            detail = f" ({after_short})" if after_short else ""
            print(f"[OK] Editable checkout already up to date{detail}")
    elif action == "git_fetch_tags":
        print(f"[OK] Fetched latest tags and refs from origin ({res.get('source_dir')})")
        if res.get("guidance"):
            print(f"[INFO] {res['guidance']}")
    elif action == "uv_tool_install":
        print(f"[OK] Updated packaged install via `uv tool install --force {res.get('target')}`")

    if res.get("post_update_ran"):
        if res.get("doctor_ok"):
            print("[OK] Post-update `wxkit doctor` check passed.")
        else:
            print(
                "[ERR] Post-update `wxkit doctor` check reported failures (run `wxkit doctor` for details).",
                file=sys.stderr,
            )
        if res.get("orca_hint"):
            print(f"[HINT] Orca CLI detected — to update the Orca plugin too, run: {res['orca_hint']}")

    return 0 if res.get("ok") else 1


def _is_safe_removable_dir(path: Path) -> bool:
    resolved = path.resolve()
    home = Path.home().resolve()
    if resolved == Path("/") or resolved == home or resolved in home.parents:
        return False
    if len(resolved.parts) <= 2:
        return False
    return True


def cmd_uninstall(args: argparse.Namespace) -> int:
    try:
        cfg = _cfg_from_args(args)
        cfg_path = cfg.config_path
        archive_dir = cfg.archive_dir
        is_default_archive = cfg.is_default_archive_dir()
    except Exception:
        cfg_path = default_config_path().resolve()
        archive_dir = default_archive_dir().resolve()
        is_default_archive = True

    def_cfg_dir = default_config_dir().resolve()
    remove_cfg_dir = cfg_path.parent.resolve() == def_cfg_dir

    if not args.yes:
        if not sys.stdin.isatty():
            err = "Refusing non-interactive uninstall without `--yes`."
            if args.json:
                _emit_json({"ok": False, "error": err})
            else:
                print(f"[ERR] {err}", file=sys.stderr)
            return 1
        target_desc = str(def_cfg_dir if remove_cfg_dir else cfg_path)
        if args.purge_data:
            target_desc += f" AND archive ({archive_dir})"
        ans = input(f"Remove {target_desc}? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            if args.json:
                _emit_json({"ok": False, "aborted": True})
            else:
                print("Aborted.")
            return 1

    removed_paths: list[str] = []
    preserved_paths: list[str] = []
    warnings: list[str] = []

    # 1. Remove `~/.config/wxkit` (or explicit custom config file)
    if remove_cfg_dir:
        if def_cfg_dir.exists() and _is_safe_removable_dir(def_cfg_dir):
            shutil.rmtree(def_cfg_dir)
            removed_paths.append(str(def_cfg_dir))
    elif cfg_path.is_file():
        cfg_path.unlink()
        removed_paths.append(str(cfg_path))

    # 2. Handle archive data only when `--purge-data` is explicitly passed
    if args.purge_data:
        if is_default_archive:
            if archive_dir.exists() and _is_safe_removable_dir(archive_dir):
                shutil.rmtree(archive_dir)
                removed_paths.append(str(archive_dir))
        else:
            # Custom user-specified `archive_dir` outside `~/.local/share/wxkit`:
            # never delete unless `--purge-custom-archive` is explicitly passed!
            if args.purge_custom_archive:
                if archive_dir.exists() and _is_safe_removable_dir(archive_dir):
                    shutil.rmtree(archive_dir)
                    removed_paths.append(str(archive_dir))
                else:
                    warnings.append(f"Refused unsafe custom archive_dir path: {archive_dir}")
            else:
                preserved_paths.append(str(archive_dir))
                warnings.append(
                    f"Preserved custom archive_dir outside default ({archive_dir}). "
                    "Pass `--purge-data --purge-custom-archive --yes` only if you really want to delete it."
                )
    else:
        if archive_dir.exists():
            preserved_paths.append(str(archive_dir))

    next_commands = [
        "orca plugin uninstall piaoyangguohai1.wxkit",
        "uv tool uninstall wxkit",
    ]
    payload = {
        "ok": True,
        "removed": removed_paths,
        "preserved": preserved_paths,
        "warnings": warnings,
        "next_commands": next_commands,
    }

    if args.json:
        _emit_json(payload)
        return 0

    for rp in removed_paths:
        print(f"[removed] {rp}")
    for pp in preserved_paths:
        print(f"[kept]    {pp}")
    for w in warnings:
        print(f"[WARN]    {w}", file=sys.stderr)
    print("\nTo finish removing the Orca plugin and CLI binary, run:")
    for cmd in next_commands:
        print(f"  {cmd}")
    return 0


def _add_global_overrides(p: argparse.ArgumentParser, *, suppress_defaults: bool = False) -> None:
    default_val = argparse.SUPPRESS if suppress_defaults else None
    p.add_argument(
        "--config",
        default=default_val,
        help="Path to TOML config file (overrides WXKIT_CONFIG and ~/.config/wxkit/config.toml).",
    )
    p.add_argument(
        "--archive-dir",
        default=default_val,
        help="Path to archive directory (overrides WXKIT_ARCHIVE_DIR and config.toml).",
    )
    p.add_argument(
        "--db-path",
        default=default_val,
        help="Explicit path to SQLite FTS5 database (overrides WXKIT_DB_PATH).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wxkit",
        description="WeChat Official Account web search, clean Markdown archiver, and CJK SQLite FTS5 search (CLI + MCP).",
    )
    parser.add_argument("--version", action="version", version=f"wxkit {__version__}")
    _add_global_overrides(parser, suppress_defaults=False)

    sub_parent = argparse.ArgumentParser(add_help=False)
    _add_global_overrides(sub_parent, suppress_defaults=True)

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser(
        "init",
        parents=[sub_parent],
        help="Create ~/.config/wxkit/config.toml and initialize archive content/ & SQLite FTS5 index.",
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.toml even when --archive-dir is omitted.")
    p_init.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_mcp_cfg = sub.add_parser(
        "mcp-config",
        parents=[sub_parent],
        help="Print ready-to-paste MCP server setup for Orca, Claude Code, Codex, or raw JSON.",
    )
    p_mcp_cfg.add_argument(
        "--client",
        choices=("orca", "claude", "codex", "json"),
        default="json",
        help="Target MCP client format (default: json).",
    )

    p_doc = sub.add_parser(
        "doctor",
        parents=[sub_parent],
        help="Check Python env, config, archive r/w access, SQLite WAL+FTS5 stats, and MCP server startup.",
    )
    p_doc.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_upd = sub.add_parser(
        "update",
        parents=[sub_parent],
        help="Self-update wxkit from GitHub (git pull --ff-only for editable checkout, or uv tool install --force).",
    )
    p_upd.add_argument(
        "--check",
        action="store_true",
        help="Query GitHub for the latest release/commit and compare against local version/HEAD without modifying anything.",
    )
    p_upd.add_argument(
        "--ref",
        default=None,
        metavar="<tag|branch>",
        help="Target Git tag or branch (e.g. v0.2.0 or main).",
    )
    p_upd.add_argument(
        "--no-post",
        action="store_true",
        help="Skip post-update `wxkit doctor` check and Orca plugin update hint.",
    )
    p_upd.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_uninst = sub.add_parser(
        "uninstall",
        parents=[sub_parent],
        help="Safely remove ~/.config/wxkit (and default ~/.local/share/wxkit only with --purge-data).",
    )
    p_uninst.add_argument(
        "--purge-data",
        action="store_true",
        help="Also delete default ~/.local/share/wxkit archive data.",
    )
    p_uninst.add_argument(
        "--purge-custom-archive",
        action="store_true",
        help="Explicitly confirm deleting a custom user-configured archive_dir outside ~/.local/share/wxkit.",
    )
    p_uninst.add_argument("--yes", "-y", action="store_true", help="Skip interactive confirmation prompt.")
    p_uninst.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_search = sub.add_parser(
        "search",
        parents=[sub_parent],
        help="Search WeChat Official Account articles across the web.",
    )
    p_search.add_argument("query", help="Search keywords.")
    p_search.add_argument("--limit", type=int, default=10, help="Max results (default: 10).")
    p_search.add_argument(
        "--web",
        action="store_true",
        help="Query `site:mp.weixin.qq.com` web search directly for permanent `/s/<id>` links.",
    )
    p_search.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_fetch = sub.add_parser(
        "fetch",
        parents=[sub_parent],
        help="Fetch a mp.weixin.qq.com article as clean Markdown.",
    )
    p_fetch.add_argument("url", help="Article URL (https://mp.weixin.qq.com/s/...).")
    p_fetch.add_argument("--save", action="store_true", help="Save Markdown to local archive and atomically update FTS5 index.")
    p_fetch.add_argument(
        "--images",
        action="store_true",
        help="When used with --save, download article images to _assets/<id>/img_XX.<ext> and rewrite Markdown links.",
    )
    p_fetch.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_index = sub.add_parser(
        "index",
        parents=[sub_parent],
        help="Incrementally update (or rebuild with --full) local CJK FTS5 index.",
    )
    p_index.add_argument("--full", action="store_true", help="Force full re-parse of all Markdown files.")
    p_index.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_query = sub.add_parser(
        "query",
        parents=[sub_parent],
        help="Search the local WeChat SQLite FTS5 archive.",
    )
    p_query.add_argument("terms", help="Search terms (Chinese substrings, English words, or `OR`).")
    p_query.add_argument("--account", default="", help="Filter by exact Official Account name.")
    p_query.add_argument("--since", default="", help="Filter by publish date >= YYYY-MM-DD.")
    p_query.add_argument("--limit", type=int, default=20, help="Max results (default: 20).")
    p_query.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_acc = sub.add_parser(
        "accounts",
        parents=[sub_parent],
        help="List followed and archived WeChat Official Accounts.",
    )
    p_acc.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_sync = sub.add_parser(
        "sync",
        parents=[sub_parent],
        help="Incrementally pull articles from local WeWe-RSS into content/ and refresh FTS5.",
    )
    p_sync.add_argument("--feed-url", default=None, help="Override WeWe-RSS Atom/RSS URL.")
    p_sync.add_argument("--auth-code", default=None, help="Override WeWe-RSS auth code.")
    p_sync.add_argument("--hours", type=int, default=168, help="Lookback window in hours (default: 168).")
    p_sync.add_argument("--json", action="store_true", help="Output structured JSON.")

    sub.add_parser("mcp", parents=[sub_parent], help="Run stdio MCP server.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "init": cmd_init,
        "mcp-config": cmd_mcp_config,
        "doctor": cmd_doctor,
        "update": cmd_update,
        "uninstall": cmd_uninstall,
        "search": cmd_search,
        "fetch": cmd_fetch,
        "index": cmd_index,
        "query": cmd_query,
        "accounts": cmd_accounts,
        "sync": cmd_sync,
        "mcp": lambda a: serve_mcp_stdio(config=_cfg_from_args(a)),
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
