"""One-command self-updater for `wxkit` (stdlib only, zero config/archive side effects)."""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Mapping

from . import __version__
from .http_client import HttpSession

REPO_SLUG = "PiaoyangGuohai1/wxkit"
DEFAULT_REPO_URL = f"https://github.com/{REPO_SLUG}"
GITHUB_API_BASE = "https://api.github.com"
ORCA_PLUGIN_KEY = "piaoyangguohai1.wxkit"

UPDATE_CONNECT_TIMEOUT = 5.0
UPDATE_READ_TIMEOUT = 10.0

_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def build_updater_user_agent(version: str = __version__) -> str:
    """Return clean, non-personal User-Agent string for GitHub REST API requests."""
    return f"wxkit/{version} (+{DEFAULT_REPO_URL})"


def validate_ref(ref: str | None) -> str | None:
    """Validate optional `--ref <tag|branch>` value against flag/path injection."""
    if ref is None:
        return None
    cleaned = ref.strip()
    if not cleaned:
        return None
    if (
        cleaned.startswith("-")
        or ".." in cleaned
        or "@{" in cleaned
        or "//" in cleaned
        or cleaned.endswith(("/", ".lock", "."))
        or not _SAFE_REF_RE.match(cleaned)
    ):
        raise ValueError(f"Invalid git ref {ref!r}: expected a clean tag or branch name.")
    return cleaned


def normalize_version_tag(raw: str) -> str:
    """Strip leading `v`/`V` prefix from a release tag."""
    s = (raw or "").strip()
    if s.startswith(("v", "V")) and len(s) > 1 and s[1].isdigit():
        return s[1:]
    return s


def _parse_semver(ver: str) -> tuple[tuple[int, int, int], int, str] | None:
    """Parse `X.Y.Z[-prerelease]` into an orderable tuple where final release > prerelease."""
    m = _SEMVER_RE.match((ver or "").strip())
    if not m:
        return None
    core = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    prerelease = m.group(4) or ""
    is_final = 1 if prerelease == "" else 0
    return (core, is_final, prerelease)


def compare_versions(installed: str, remote_tag: str) -> tuple[bool, bool]:
    """Return `(up_to_date, update_available)` comparing `installed` against `remote_tag`."""
    inst_parsed = _parse_semver(installed)
    rem_parsed = _parse_semver(remote_tag)
    if inst_parsed is not None and rem_parsed is not None:
        update_available = rem_parsed > inst_parsed
        return (not update_available), update_available

    inst_norm = normalize_version_tag(installed)
    rem_norm = normalize_version_tag(remote_tag)
    if not rem_norm:
        return True, False
    update_available = rem_norm != inst_norm
    return (not update_available), update_available


def detect_install_mode(source_dir: Path | None = None) -> tuple[str, Path]:
    """Detect whether `wxkit` runs from an editable git checkout or a packaged install."""
    root = (source_dir if source_dir is not None else Path(__file__).resolve().parents[1]).resolve()
    if (root / ".git").exists():
        return "editable", root
    return "packaged", root


def _default_cmd_runner(cmd: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _default_github_json_getter(
    url: str,
    connect_timeout: float = UPDATE_CONNECT_TIMEOUT,
    read_timeout: float = UPDATE_READ_TIMEOUT,
) -> dict[str, Any]:
    headers = {
        "User-Agent": build_updater_user_agent(),
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    with HttpSession(connect_timeout=connect_timeout, read_timeout=read_timeout) as session:
        _final_url, body_text = session.get_text(
            url,
            headers=headers,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
        )
    parsed = json.loads(body_text)
    if not isinstance(parsed, dict):
        raise ValueError(f"Unexpected non-object JSON payload from {url}")
    return parsed


def _read_local_git_head(
    source_root: Path,
    cmd_runner: Callable[[list[str], float], subprocess.CompletedProcess[str]],
    which_fn: Callable[[str], str | None],
) -> str | None:
    if which_fn("git") is None:
        return None
    proc = cmd_runner(["git", "-C", str(source_root), "rev-parse", "HEAD"], 10.0)
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def _read_packaged_vcs_commit() -> str | None:
    """Read PEP 610 `direct_url.json` commit SHA if installed from Git via uv/pip."""
    try:
        dist = importlib.metadata.distribution("wxkit")
        raw = dist.read_text("direct_url.json")
        if not raw:
            return None
        data = json.loads(raw)
        vcs_info = data.get("vcs_info") if isinstance(data, dict) else None
        commit_id = vcs_info.get("commit_id") if isinstance(vcs_info, dict) else None
        if isinstance(commit_id, str) and commit_id.strip():
            return commit_id.strip()
    except Exception:
        return None
    return None


def detect_orca_cli(
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Detect whether the Orca CLI is available without invoking it."""
    environ = os.environ if env is None else env
    env_cmd = (environ.get("ORCA_CLI_COMMAND") or "").strip()
    if env_cmd:
        resolved_env = which_fn(env_cmd)
        if resolved_env:
            return resolved_env
    for candidate in ("orca", "orca-ide"):
        found = which_fn(candidate)
        if found:
            return found
    return None


def _check_remote_update(
    *,
    install_mode: str,
    source_root: Path,
    installed_version: str,
    local_head: str | None,
    ref: str | None,
    http_json_getter: Callable[[str, float, float], dict[str, Any]],
) -> dict[str, Any]:
    quoted_ref = urllib.parse.quote(ref, safe="") if ref else ""
    release_url_api = (
        f"{GITHUB_API_BASE}/repos/{REPO_SLUG}/releases/tags/{quoted_ref}"
        if ref
        else f"{GITHUB_API_BASE}/repos/{REPO_SLUG}/releases/latest"
    )
    fallback_branch = quoted_ref if ref else "main"
    commit_url_api = f"{GITHUB_API_BASE}/repos/{REPO_SLUG}/commits/{fallback_branch}"

    base: dict[str, Any] = {
        "ok": True,
        "check_only": True,
        "repo": REPO_SLUG,
        "repo_url": DEFAULT_REPO_URL,
        "install_mode": install_mode,
        "source_dir": str(source_root),
        "installed_version": installed_version,
        "local_head": local_head,
        "ref": ref,
    }

    try:
        rel_data = http_json_getter(release_url_api, UPDATE_CONNECT_TIMEOUT, UPDATE_READ_TIMEOUT)
        tag_name = str(rel_data.get("tag_name") or "").strip()
        latest_ver = normalize_version_tag(tag_name)
        up_to_date, update_available = compare_versions(installed_version, tag_name)
        return {
            **base,
            "remote_source": "github_release",
            "fallback_used": False,
            "latest_tag": tag_name or None,
            "latest_version": latest_ver or None,
            "remote_commit": None,
            "release_url": str(rel_data.get("html_url") or DEFAULT_REPO_URL),
            "published_at": rel_data.get("published_at"),
            "up_to_date": up_to_date,
            "update_available": update_available,
        }
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return {
                **base,
                "ok": False,
                "error": f"GitHub API request failed ({release_url_api}): HTTP {exc.code}",
            }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            **base,
            "ok": False,
            "error": f"GitHub API request failed ({release_url_api}): {exc}",
        }

    # 404 on releases/latest (or releases/tags/<ref>) -> fallback cleanly to commits/main (or commits/<ref>)
    try:
        commit_data = http_json_getter(commit_url_api, UPDATE_CONNECT_TIMEOUT, UPDATE_READ_TIMEOUT)
    except urllib.error.HTTPError as exc:
        return {
            **base,
            "ok": False,
            "fallback_used": True,
            "error": f"GitHub API commit fallback failed ({commit_url_api}): HTTP {exc.code}",
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            **base,
            "ok": False,
            "fallback_used": True,
            "error": f"GitHub API commit fallback failed ({commit_url_api}): {exc}",
        }

    remote_sha = str(commit_data.get("sha") or "").strip()
    commit_obj = commit_data.get("commit") if isinstance(commit_data.get("commit"), dict) else {}
    committer_obj = commit_obj.get("committer") if isinstance(commit_obj.get("committer"), dict) else {}
    author_obj = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
    committed_at = committer_obj.get("date") or author_obj.get("date")

    up_to_date_commit: bool | None
    update_avail_commit: bool | None
    if local_head and remote_sha:
        lh = local_head.lower()
        rh = remote_sha.lower()
        same = (lh == rh) or (len(lh) >= 7 and rh.startswith(lh)) or (len(rh) >= 7 and lh.startswith(rh))
        up_to_date_commit = same
        update_avail_commit = not same
    else:
        up_to_date_commit = None
        update_avail_commit = None

    return {
        **base,
        "remote_source": "github_commit",
        "fallback_used": True,
        "latest_tag": None,
        "latest_version": None,
        "remote_commit": remote_sha or None,
        "release_url": str(commit_data.get("html_url") or DEFAULT_REPO_URL),
        "published_at": committed_at,
        "up_to_date": up_to_date_commit,
        "update_available": update_avail_commit,
    }


def run_update(
    *,
    check_only: bool = False,
    ref: str | None = None,
    no_post: bool = False,
    source_dir: Path | None = None,
    installed_version: str = __version__,
    http_json_getter: Callable[[str, float, float], dict[str, Any]] | None = None,
    cmd_runner: Callable[[list[str], float], subprocess.CompletedProcess[str]] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    doctor_runner: Callable[[], dict[str, Any]] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Check for or perform a `wxkit` self-update without touching `~/.config/wxkit` or `archive_dir`."""
    install_mode, source_root = detect_install_mode(source_dir)
    try:
        clean_ref = validate_ref(ref)
    except ValueError as exc:
        return {
            "ok": False,
            "check_only": bool(check_only),
            "repo": REPO_SLUG,
            "repo_url": DEFAULT_REPO_URL,
            "install_mode": install_mode,
            "source_dir": str(source_root),
            "installed_version": installed_version,
            "ref": ref,
            "error": str(exc),
        }

    runner = cmd_runner or _default_cmd_runner
    json_getter = http_json_getter or _default_github_json_getter

    if check_only:
        if install_mode == "editable":
            local_head = _read_local_git_head(source_root, runner, which_fn)
        elif source_dir is None:
            local_head = _read_packaged_vcs_commit()
        else:
            local_head = None
        return _check_remote_update(
            install_mode=install_mode,
            source_root=source_root,
            installed_version=installed_version,
            local_head=local_head,
            ref=clean_ref,
            http_json_getter=json_getter,
        )

    result: dict[str, Any] = {
        "ok": True,
        "check_only": False,
        "repo": REPO_SLUG,
        "repo_url": DEFAULT_REPO_URL,
        "install_mode": install_mode,
        "source_dir": str(source_root),
        "installed_version": installed_version,
        "ref": clean_ref,
    }

    if install_mode == "editable":
        if which_fn("git") is None:
            return {
                **result,
                "ok": False,
                "error": "`git` executable was not found on PATH; cannot update editable checkout.",
            }

        status_proc = runner(["git", "-C", str(source_root), "status", "--porcelain"], 15.0)
        if status_proc.returncode != 0:
            err_detail = status_proc.stderr.strip() or status_proc.stdout.strip() or f"exit code {status_proc.returncode}"
            return {
                **result,
                "ok": False,
                "error": f"`git status --porcelain` failed in {source_root}: {err_detail}",
            }

        dirty_lines = [ln.strip() for ln in status_proc.stdout.splitlines() if ln.strip()]
        if dirty_lines:
            return {
                **result,
                "ok": False,
                "dirty": True,
                "dirty_files": dirty_lines,
                "error": (
                    f"Editable git checkout at {source_root} has uncommitted changes; "
                    "refusing to update. Commit or stash changes first."
                ),
            }

        before_head = _read_local_git_head(source_root, runner, which_fn)
        result["before_head"] = before_head

        if clean_ref:
            fetch_cmd = ["git", "-C", str(source_root), "fetch", "--tags", "origin"]
            fetch_proc = runner(fetch_cmd, 60.0)
            if fetch_proc.returncode != 0:
                err_detail = fetch_proc.stderr.strip() or fetch_proc.stdout.strip() or f"exit code {fetch_proc.returncode}"
                return {
                    **result,
                    "ok": False,
                    "command": fetch_cmd,
                    "error": f"`git fetch --tags origin` failed: {err_detail}",
                }
            guidance = (
                f"Fetched latest tags and refs from origin ({source_root}). "
                f"Editable checkout stayed on its current branch; to switch to {clean_ref!r}, run: "
                f"git -C {source_root} checkout {clean_ref}"
            )
            result.update(
                {
                    "action": "git_fetch_tags",
                    "command": fetch_cmd,
                    "updated": False,
                    "after_head": before_head,
                    "guidance": guidance,
                }
            )
        else:
            pull_cmd = ["git", "-C", str(source_root), "pull", "--ff-only"]
            pull_proc = runner(pull_cmd, 60.0)
            if pull_proc.returncode != 0:
                err_detail = pull_proc.stderr.strip() or pull_proc.stdout.strip() or f"exit code {pull_proc.returncode}"
                return {
                    **result,
                    "ok": False,
                    "command": pull_cmd,
                    "error": f"`git pull --ff-only` failed: {err_detail}",
                }
            after_head = _read_local_git_head(source_root, runner, which_fn)
            updated = (before_head != after_head) if (before_head and after_head) else True
            result.update(
                {
                    "action": "git_pull_ff_only",
                    "command": pull_cmd,
                    "updated": updated,
                    "after_head": after_head,
                    "stdout": pull_proc.stdout.strip(),
                }
            )
    else:
        target_spec = f"git+{DEFAULT_REPO_URL}@{clean_ref}" if clean_ref else f"git+{DEFAULT_REPO_URL}"
        result["target"] = target_spec
        uv_bin = which_fn("uv")
        if not uv_bin:
            fallback_cmds = [
                f"pipx install --force {target_spec}",
                f"python3 -m pip install --upgrade {target_spec}",
            ]
            return {
                **result,
                "ok": False,
                "uv_available": False,
                "fallback_commands": fallback_cmds,
                "guidance": f"Install `uv` or update manually via `{fallback_cmds[0]}` or `{fallback_cmds[1]}`.",
                "error": "`uv` was not found on PATH; cannot run `uv tool install --force` automatically.",
            }

        uv_cmd = ["uv", "tool", "install", "--force", target_spec]
        uv_proc = runner(uv_cmd, 120.0)
        if uv_proc.returncode != 0:
            err_detail = uv_proc.stderr.strip() or uv_proc.stdout.strip() or f"exit code {uv_proc.returncode}"
            return {
                **result,
                "ok": False,
                "uv_available": True,
                "command": uv_cmd,
                "error": f"`{' '.join(uv_cmd)}` failed: {err_detail}",
            }
        result.update(
            {
                "action": "uv_tool_install",
                "uv_available": True,
                "command": uv_cmd,
                "updated": True,
                "stdout": uv_proc.stdout.strip(),
            }
        )

    result["update_ok"] = True
    if no_post:
        result["post_update_ran"] = False
        result["doctor"] = None
        result["orca_detected"] = False
        result["orca_hint"] = None
        return result

    result["post_update_ran"] = True
    if doctor_runner is not None:
        doctor_report = doctor_runner()
    else:
        from .cli import collect_doctor_report

        doctor_report = collect_doctor_report()

    orca_cli = detect_orca_cli(which_fn=which_fn, env=env)
    orca_hint = f"orca plugin update {ORCA_PLUGIN_KEY}" if orca_cli else None

    doctor_ok = bool(doctor_report.get("ok"))
    result["doctor"] = doctor_report
    result["doctor_ok"] = doctor_ok
    result["orca_detected"] = bool(orca_cli)
    result["orca_hint"] = orca_hint
    result["ok"] = doctor_ok
    if not doctor_ok:
        result["error"] = "Update succeeded, but post-update `wxkit doctor` reported failed health checks."
    return result
