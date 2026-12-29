from __future__ import annotations

import argparse
import time
from pathlib import Path


def load_module():
    from wxkit import wechrss

    return wechrss


def test_unconfigured_pull_seeds_all_four_accounts_and_does_not_wake(tmp_path: Path):
    mod = load_module()
    state_dir = tmp_path / "state"
    content_dir = tmp_path / "content"
    res = mod.run_pull(state_dir=state_dir, content_dir=content_dir)
    assert res["status"] == "no_credentials"
    assert res["should_wake"] is False
    subs = mod.load_json_file(state_dir / "subscriptions.json", [])
    assert [s["name"] for s in subs] == ["BiotechNews", "Omics Pro", "BioTender", "智猩猩AI"]
    assert [s["category"] for s in subs] == ["bio", "bio", "bio", "ai"]


def test_pull_archives_new_covers_and_clears_after_brief(tmp_path: Path, monkeypatch):
    mod = load_module()
    from wxkit._wechrss.service import CredentialStore
    from wxkit._wechrss.weread_auth import WeReadCredentials

    state_dir = tmp_path / "state"
    content_dir = tmp_path / "content"
    mod.ensure_state_dir(state_dir)

    creds = CredentialStore(state_dir / "credentials.json")
    creds.save_record(
        WeReadCredentials(
            vid="12345678",
            accessToken="tok_valid",
            refreshToken="ref_valid",
            skey="skey_valid",
            deviceId="eink3346912250000000000000000001",
            profile="eink-2.1.2",
            name="Tester",
        )
    )

    now = int(time.time())
    fake_covers = {
        "MP_WXS_3001837671": {"review_id": "rev_bt_1217", "title": "虚拟细胞每日研究进展2026-12-17", "account": "BiotechNews"},
        "MP_WXS_3867708412": {"review_id": "rev_op_1217", "title": "谷歌虚拟细胞，虚像？", "account": "Omics Pro"},
        "MP_WXS_3908620408": {},
        "MP_WXS_2398114060": {},
    }
    fake_details = {
        "rev_bt_1217": ("https://mp.weixin.qq.com/s/vc1217", now - 600),
        "rev_op_1217": ("https://mp.weixin.qq.com/s/op1217", now - 500),
    }

    fetched_urls: list[str] = []

    def fake_wxkit(url: str):
        fetched_urls.append(url)
        slug = "BiotechNews" if "vc1217" in url else "Omics Pro"
        out = content_dir / slug / f"2026-12-17-{slug}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("# Test\n", encoding="utf-8")
        return {"ok": True, "saved_path": str(out)}

    res1 = mod.run_pull(
        state_dir=state_dir,
        content_dir=content_dir,
        wxkit_fetcher=fake_wxkit,
        cover_fetcher=lambda bid: fake_covers.get(bid, {}),
        detail_resolver=lambda rid, bid: fake_details[rid],
    )
    assert res1["ok"] is True
    assert res1["saved_new"] == 2
    assert fetched_urls == ["https://mp.weixin.qq.com/s/vc1217", "https://mp.weixin.qq.com/s/op1217"]
    assert res1["should_wake"] is True

    rc = mod.cmd_mark_briefed(argparse.Namespace(state_dir=str(state_dir)))
    assert rc == 0

    res2 = mod.run_pull(
        state_dir=state_dir,
        content_dir=content_dir,
        wxkit_fetcher=fake_wxkit,
        cover_fetcher=lambda bid: fake_covers.get(bid, {}),
        detail_resolver=lambda rid, bid: fake_details[rid],
    )
    assert res2["ok"] is True
    assert res2["saved_new"] == 0
    assert res2["should_wake"] is False
    assert len(fetched_urls) == 2


def test_pull_recognizes_existing_markdown_in_archive(tmp_path: Path):
    mod = load_module()
    from wxkit._wechrss.service import CredentialStore
    from wxkit._wechrss.weread_auth import WeReadCredentials

    state_dir = tmp_path / "state"
    content_dir = tmp_path / "content"
    existing = content_dir / "BiotechNews" / "2026-12-16-虚拟细胞每日研究进展2026-12-16.md"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("# 虚拟细胞每日研究进展2026-12-16\n", encoding="utf-8")

    mod.ensure_state_dir(state_dir)
    CredentialStore(state_dir / "credentials.json").save_record(
        WeReadCredentials(
            vid="12345678",
            accessToken="tok_valid",
            refreshToken="ref_valid",
            skey="skey_valid",
            deviceId="eink3346912250000000000000000001",
            profile="eink-2.1.2",
        )
    )

    calls = []
    res = mod.run_pull(
        state_dir=state_dir,
        content_dir=content_dir,
        wxkit_fetcher=lambda u: calls.append(u) or {"ok": True},
        cover_fetcher=lambda bid: (
            {"review_id": "rev_1216", "title": "虚拟细胞每日研究进展2026-12-16", "account": "BiotechNews"}
            if bid == "MP_WXS_3001837671"
            else {}
        ),
        detail_resolver=lambda rid, bid: ("https://mp.weixin.qq.com/s/sLnZwlHOf-cgzavptgtfTQ", int(time.time())),
    )
    assert res["ok"] is True
    assert res["saved_new"] == 0
    assert res["should_wake"] is False
    assert calls == []


def test_write_qr_png(tmp_path: Path):
    mod = load_module()
    from PIL import Image

    out_png = mod.write_qr_png("https://open.weixin.qq.com/connect/confirm?uuid=abc123", tmp_path / "qr.png")
    assert out_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(out_png) as im:
        assert im.mode == "RGB"

    out_jpg = mod.write_qr_png("https://open.weixin.qq.com/connect/confirm?uuid=abc123", tmp_path / "qr.jpg")
    assert out_jpg.read_bytes().startswith(b"\xff\xd8\xff")
    with Image.open(out_jpg) as im:
        assert im.mode == "RGB"


def test_send_wxclaw_notice_uses_configured_bot(tmp_path: Path, monkeypatch):
    mod = load_module()
    fake_wxclaw = tmp_path / "wxclaw"
    fake_wxclaw.write_text("#!/bin/sh\n", encoding="utf-8")
    calls = []

    class Config:
        wxclaw_bot = "demo-bot"

    monkeypatch.setattr(mod, "load_config", lambda: Config())
    monkeypatch.setattr(mod.subprocess, "run", lambda args, **kwargs: calls.append(args))

    mod.send_wxclaw_notice("Login result", "body", wxclaw_bin=fake_wxclaw)

    assert calls == [
        [
            str(fake_wxclaw),
            "send",
            "--from-bot",
            "demo-bot",
            "--task-title",
            "Login result",
            "--text-stdin",
        ]
    ]
