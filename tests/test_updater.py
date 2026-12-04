"""Unit and CLI integration tests for `wxkit update` (`wxkit/updater.py` and `wxkit/cli.py`)."""

from __future__ import annotations

import email.message
import http.server
import json
import subprocess
import threading
import urllib.error
from pathlib import Path
from typing import Any

import pytest

import wxkit.updater as updater_mod
from wxkit.cli import main as cli_main
from wxkit.updater import (
    DEFAULT_REPO_URL,
    ORCA_PLUGIN_KEY,
    REPO_SLUG,
    UPDATE_CONNECT_TIMEOUT,
    UPDATE_READ_TIMEOUT,
    _default_github_json_getter,
    build_updater_user_agent,
    compare_versions,
    detect_install_mode,
    run_update,
    validate_ref,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _proc(
    args: list[str],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


def _http_404(url: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, 404, "Not Found", email.message.Message(), None)


def test_semver_and_ref_validation() -> None:
    assert compare_versions("0.1.0", "v0.1.0") == (True, False)
    assert compare_versions("0.1.0", "v0.2.0") == (False, True)
    assert compare_versions("0.2.0", "v0.10.0") == (False, True)
    assert compare_versions("0.2.0", "v0.1.9") == (True, False)
    assert compare_versions("0.2.0-rc.1", "v0.2.0") == (False, True)
    assert compare_versions("0.2.0", "v0.2.0-rc.1") == (True, False)

    assert validate_ref(None) is None
    assert validate_ref("  v0.2.0 ") == "v0.2.0"
    assert validate_ref("feature/update-cmd") == "feature/update-cmd"
    for bad_ref in ("-u", "--upload-pack=evil", "main..dev", "bad ref", "ref@{0}", "branch.lock"):
        with pytest.raises(ValueError):
            validate_ref(bad_ref)


def test_default_github_json_getter_user_agent_and_timeouts() -> None:
    seen_headers: dict[str, str] = {}

    class _ApiHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

        def do_GET(self) -> None:
            for k, v in self.headers.items():
                seen_headers[k.lower()] = v
            if self.path.endswith("/404"):
                self.send_response(404)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            payload = json.dumps({"tag_name": "v0.2.0"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ApiHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        data = _default_github_json_getter(f"http://127.0.0.1:{port}/repos/{REPO_SLUG}/releases/latest")
        assert data["tag_name"] == "v0.2.0"
        assert seen_headers["user-agent"] == build_updater_user_agent()
        assert DEFAULT_REPO_URL in seen_headers["user-agent"]
        assert "application/vnd.github+json" in seen_headers["accept"]

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            _default_github_json_getter(f"http://127.0.0.1:{port}/404")
        assert exc_info.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_check_release_latest_and_404_commit_fallback(tmp_path: Path) -> None:
    editable_dir = tmp_path / "editable_repo"
    (editable_dir / ".git").mkdir(parents=True)
    mode, resolved = detect_install_mode(editable_dir)
    assert mode == "editable"
    assert resolved == editable_dir.resolve()

    packaged_dir = tmp_path / "site_packages"
    packaged_dir.mkdir()
    p_mode, _ = detect_install_mode(packaged_dir)
    assert p_mode == "packaged"

    api_calls: list[tuple[str, float, float]] = []

    def fake_release_api(url: str, c_timeout: float, r_timeout: float) -> dict[str, Any]:
        api_calls.append((url, c_timeout, r_timeout))
        return {
            "tag_name": "v0.3.0",
            "html_url": f"{DEFAULT_REPO_URL}/releases/tag/v0.3.0",
            "published_at": "2026-12-04T08:00:00Z",
        }

    cmd_calls: list[list[str]] = []

    def fake_git_head(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        cmd_calls.append(cmd)
        assert cmd[-2:] == ["rev-parse", "HEAD"]
        return _proc(cmd, stdout="1111111111111111111111111111111111111111\n")

    res_rel = run_update(
        check_only=True,
        source_dir=editable_dir,
        installed_version="0.1.0",
        http_json_getter=fake_release_api,
        cmd_runner=fake_git_head,
        which_fn=lambda name: "/usr/bin/git" if name == "git" else None,
        doctor_runner=lambda: (_ for _ in ()).throw(AssertionError("--check must not run doctor")),
    )
    assert res_rel["ok"] is True
    assert res_rel["check_only"] is True
    assert res_rel["remote_source"] == "github_release"
    assert res_rel["fallback_used"] is False
    assert res_rel["latest_version"] == "0.3.0"
    assert res_rel["latest_tag"] == "v0.3.0"
    assert res_rel["update_available"] is True
    assert res_rel["up_to_date"] is False
    assert api_calls == [
        (
            f"https://api.github.com/repos/{REPO_SLUG}/releases/latest",
            UPDATE_CONNECT_TIMEOUT,
            UPDATE_READ_TIMEOUT,
        )
    ]
    assert len(cmd_calls) == 1  # Only read-only `git rev-parse HEAD`

    # Now test 404 on `releases/latest` -> automatic fallback to `commits/main`
    fallback_urls: list[str] = []

    def fake_404_then_commit(url: str, _c: float, _r: float) -> dict[str, Any]:
        fallback_urls.append(url)
        if "/releases/" in url:
            raise _http_404(url)
        return {
            "sha": "2222222222222222222222222222222222222222",
            "html_url": f"{DEFAULT_REPO_URL}/commit/2222222222222222222222222222222222222222",
            "commit": {"committer": {"date": "2026-12-04T09:00:00Z"}},
        }

    res_fb_behind = run_update(
        check_only=True,
        source_dir=editable_dir,
        installed_version="0.1.0",
        http_json_getter=fake_404_then_commit,
        cmd_runner=fake_git_head,
        which_fn=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res_fb_behind["ok"] is True
    assert res_fb_behind["remote_source"] == "github_commit"
    assert res_fb_behind["fallback_used"] is True
    assert res_fb_behind["remote_commit"] == "2222222222222222222222222222222222222222"
    assert res_fb_behind["update_available"] is True
    assert res_fb_behind["up_to_date"] is False
    assert fallback_urls == [
        f"https://api.github.com/repos/{REPO_SLUG}/releases/latest",
        f"https://api.github.com/repos/{REPO_SLUG}/commits/main",
    ]

    # Same local HEAD == remote SHA -> up_to_date is True
    res_fb_same = run_update(
        check_only=True,
        source_dir=editable_dir,
        installed_version="0.1.0",
        http_json_getter=fake_404_then_commit,
        cmd_runner=lambda cmd, _t: _proc(cmd, stdout="2222222222222222222222222222222222222222\n"),
        which_fn=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res_fb_same["ok"] is True
    assert res_fb_same["up_to_date"] is True
    assert res_fb_same["update_available"] is False

    # Packaged install with 404 fallback and no local git commit metadata -> graceful None comparison
    res_pkg_fb = run_update(
        check_only=True,
        source_dir=packaged_dir,
        installed_version="0.1.0",
        http_json_getter=fake_404_then_commit,
        which_fn=lambda _name: None,
    )
    assert res_pkg_fb["ok"] is True
    assert res_pkg_fb["install_mode"] == "packaged"
    assert res_pkg_fb["up_to_date"] is None
    assert res_pkg_fb["update_available"] is None


def test_editable_dirty_refusal_is_fail_closed(tmp_path: Path) -> None:
    editable_dir = tmp_path / "dirty_checkout"
    (editable_dir / ".git").mkdir(parents=True)

    ran_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        ran_cmds.append(cmd)
        if cmd[-2:] == ["status", "--porcelain"]:
            return _proc(cmd, stdout=" M wxkit/cli.py\n?? notes.txt\n")
        raise AssertionError(f"Unexpected command after dirty status: {cmd}")

    res = run_update(
        source_dir=editable_dir,
        cmd_runner=fake_runner,
        which_fn=lambda name: "/usr/bin/git" if name == "git" else None,
        doctor_runner=lambda: (_ for _ in ()).throw(AssertionError("dirty refusal must not run doctor")),
    )
    assert res["ok"] is False
    assert res["install_mode"] == "editable"
    assert res["dirty"] is True
    assert res["dirty_files"] == ["M wxkit/cli.py", "?? notes.txt"]
    assert "uncommitted changes" in res["error"]
    assert len(ran_cmds) == 1


def test_editable_clean_pull_ff_only_and_ref_fetch_tags(tmp_path: Path) -> None:
    editable_dir = tmp_path / "clean_checkout"
    (editable_dir / ".git").mkdir(parents=True)

    ran_cmds: list[list[str]] = []
    rev_parse_count = 0

    def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        nonlocal rev_parse_count
        ran_cmds.append(cmd)
        if cmd[-2:] == ["status", "--porcelain"]:
            return _proc(cmd, stdout="")
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            rev_parse_count += 1
            sha = "aaaaaaa1111111" if rev_parse_count == 1 else "bbbbbbb2222222"
            return _proc(cmd, stdout=f"{sha}\n")
        if cmd[-2:] == ["pull", "--ff-only"]:
            return _proc(cmd, stdout="Updating aaaaaaa..bbbbbbb\nFast-forward\n")
        if cmd[-3:] == ["fetch", "--tags", "origin"]:
            return _proc(cmd, stdout="")
        raise AssertionError(f"Unexpected command: {cmd}")

    doctor_calls = 0

    def fake_doctor() -> dict[str, Any]:
        nonlocal doctor_calls
        doctor_calls += 1
        return {"ok": True, "checks": {}}

    # 1. Clean editable update (no --ref) + Orca CLI detected
    res_pull = run_update(
        source_dir=editable_dir,
        cmd_runner=fake_runner,
        which_fn=lambda name: f"/usr/bin/{name}" if name in ("git", "orca") else None,
        doctor_runner=fake_doctor,
        env={},
    )
    assert res_pull["ok"] is True
    assert res_pull["action"] == "git_pull_ff_only"
    assert res_pull["updated"] is True
    assert res_pull["before_head"] == "aaaaaaa1111111"
    assert res_pull["after_head"] == "bbbbbbb2222222"
    assert res_pull["post_update_ran"] is True
    assert res_pull["doctor_ok"] is True
    assert res_pull["orca_detected"] is True
    assert res_pull["orca_hint"] == f"orca plugin update {ORCA_PLUGIN_KEY}"
    assert doctor_calls == 1
    assert ["git", "-C", str(editable_dir.resolve()), "pull", "--ff-only"] in ran_cmds

    # 2. Clean editable update WITH `--ref v0.2.0` -> runs `git fetch --tags origin` + guidance, and `--no-post`
    ran_cmds.clear()
    res_ref = run_update(
        ref="v0.2.0",
        no_post=True,
        source_dir=editable_dir,
        cmd_runner=fake_runner,
        which_fn=lambda name: "/usr/bin/git" if name == "git" else None,
        doctor_runner=fake_doctor,
        env={},
    )
    assert res_ref["ok"] is True
    assert res_ref["action"] == "git_fetch_tags"
    assert res_ref["command"] == ["git", "-C", str(editable_dir.resolve()), "fetch", "--tags", "origin"]
    assert "checkout v0.2.0" in res_ref["guidance"]
    assert res_ref["post_update_ran"] is False
    assert res_ref["doctor"] is None
    assert res_ref["orca_hint"] is None
    assert doctor_calls == 1  # Unchanged because `no_post=True`


def test_packaged_uv_tool_install_and_missing_uv_fallback(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "packaged_site"
    pkg_dir.mkdir()

    ran_cmds: list[list[str]] = []

    def fake_uv_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        ran_cmds.append(cmd)
        return _proc(cmd, stdout="Installed 1 executable: wxkit\n")

    # 1. Packaged default update (`uv tool install --force git+https://github.com/PiaoyangGuohai1/wxkit`)
    res_uv = run_update(
        source_dir=pkg_dir,
        cmd_runner=fake_uv_runner,
        which_fn=lambda name: "/opt/homebrew/bin/uv" if name == "uv" else None,
        doctor_runner=lambda: {"ok": True, "checks": {}},
        env={},
    )
    assert res_uv["ok"] is True
    assert res_uv["install_mode"] == "packaged"
    assert res_uv["action"] == "uv_tool_install"
    assert res_uv["command"] == ["uv", "tool", "install", "--force", f"git+{DEFAULT_REPO_URL}"]
    assert res_uv["orca_detected"] is False
    assert res_uv["orca_hint"] is None

    # 2. Packaged update with `--ref v0.2.0`
    ran_cmds.clear()
    res_uv_ref = run_update(
        ref="v0.2.0",
        no_post=True,
        source_dir=pkg_dir,
        cmd_runner=fake_uv_runner,
        which_fn=lambda name: "/opt/homebrew/bin/uv" if name == "uv" else None,
        env={},
    )
    assert res_uv_ref["ok"] is True
    assert res_uv_ref["command"] == ["uv", "tool", "install", "--force", f"git+{DEFAULT_REPO_URL}@v0.2.0"]

    # 3. Packaged update when `uv` is absent -> clean pipx/pip fallback message
    res_no_uv = run_update(
        ref="v0.2.0",
        source_dir=pkg_dir,
        cmd_runner=fake_uv_runner,
        which_fn=lambda _name: None,
        env={},
    )
    assert res_no_uv["ok"] is False
    assert res_no_uv["uv_available"] is False
    assert f"pipx install --force git+{DEFAULT_REPO_URL}@v0.2.0" in res_no_uv["fallback_commands"]
    assert f"python3 -m pip install --upgrade git+{DEFAULT_REPO_URL}@v0.2.0" in res_no_uv["fallback_commands"]


def test_cli_update_json_text_and_zero_user_data_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_home = tmp_path / "isolated_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    for k in ("WXKIT_CONFIG", "WXKIT_ARCHIVE_DIR", "WXKIT_DB_PATH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ORCA_CLI_COMMAND", "/fake/bin/orca")

    pkg_dir = tmp_path / "pkg_install"
    pkg_dir.mkdir()
    orig_run_update = updater_mod.run_update

    def patched_run_update(**kwargs: Any) -> dict[str, Any]:
        return orig_run_update(
            **kwargs,
            source_dir=pkg_dir,
            installed_version="0.1.0",
            http_json_getter=lambda _u, _c, _r: {
                "tag_name": "v0.2.0",
                "html_url": f"{DEFAULT_REPO_URL}/releases/tag/v0.2.0",
                "published_at": "2026-12-04T12:00:00Z",
            },
            cmd_runner=lambda cmd, _t: _proc(cmd, stdout="Updated wxkit\n"),
            which_fn=lambda name: name if name in ("uv", "/fake/bin/orca") else None,
        )

    monkeypatch.setattr("wxkit.cli.run_update", patched_run_update)

    # 1. `wxkit update --check --json`
    assert cli_main(["update", "--check", "--json"]) == 0
    chk_json = json.loads(capsys.readouterr().out)
    assert chk_json["ok"] is True
    assert chk_json["check_only"] is True
    assert chk_json["update_available"] is True
    assert chk_json["latest_version"] == "0.2.0"

    # 2. `wxkit update --check` (human text)
    assert cli_main(["update", "--check"]) == 0
    chk_txt = capsys.readouterr().out
    assert "update available" in chk_txt
    assert "v0.2.0" in chk_txt

    # 3. `wxkit update --json` (runs real `collect_doctor_report` against `fake_home`!)
    assert cli_main(["update", "--json"]) == 0
    upd_json = json.loads(capsys.readouterr().out)
    assert upd_json["ok"] is True
    assert upd_json["post_update_ran"] is True
    assert upd_json["doctor"]["ok"] is True
    assert upd_json["orca_hint"] == f"orca plugin update {ORCA_PLUGIN_KEY}"
    # CRITICAL SAFETY INVARIANT: post-update MUST NEVER create or touch ~/.config/wxkit or ~/.local/share/wxkit
    assert not (fake_home / ".config" / "wxkit").exists()
    assert not (fake_home / ".local" / "share" / "wxkit").exists()

    # 4. `wxkit update` (human text with Orca hint)
    assert cli_main(["update"]) == 0
    upd_txt = capsys.readouterr().out
    assert "[OK] Updated packaged install" in upd_txt
    assert "[OK] Post-update `wxkit doctor` check passed." in upd_txt
    assert f"orca plugin update {ORCA_PLUGIN_KEY}" in upd_txt
    assert not (fake_home / ".config" / "wxkit").exists()
    assert not (fake_home / ".local" / "share" / "wxkit").exists()

    # 5. `wxkit update --no-post --json`
    assert cli_main(["update", "--no-post", "--json"]) == 0
    nopost_json = json.loads(capsys.readouterr().out)
    assert nopost_json["ok"] is True
    assert nopost_json["post_update_ran"] is False
    assert nopost_json["doctor"] is None
    assert nopost_json["orca_hint"] is None


def test_skill_and_docs_document_wxkit_update_within_budget() -> None:
    skill_text = (REPO_ROOT / "skills" / "wxkit" / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill_text.splitlines()) <= 80
    assert "wxkit update" in skill_text
    assert "wxkit update --check" in skill_text

    readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    readme_zh = (REPO_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
    for doc in (readme_en, readme_zh):
        assert "wxkit update" in doc
        assert "wxkit update --check" in doc
