"""Q.2: updates_apply client local + server host via FakeRemote."""

from __future__ import annotations

import zipfile
from pathlib import Path

from anet_switcher.updates_apply import (
    apply_client,
    apply_server_host,
    release_apply_slot,
    try_reserve_apply_slot,
)


def test_apply_slot_reserve():
    release_apply_slot()
    assert try_reserve_apply_slot() is True
    assert try_reserve_apply_slot() is False
    release_apply_slot()
    assert try_reserve_apply_slot() is True
    release_apply_slot()


def test_apply_client_local(monkeypatch, base_cfg, tmp_path):
    install = tmp_path / "client-install"
    install.mkdir()
    tag = tmp_path / "anet.tag"
    base_cfg["anet_client_install_dir"] = str(install)
    base_cfg["anet_client_binary_name"] = "anet-client"
    base_cfg["anet_client_version_file"] = str(tag)
    base_cfg["client_runtime"] = "process"

    monkeypatch.setattr("anet_switcher.updates_apply.detect_linux_zip_arch", lambda cfg: "amd64")
    monkeypatch.setattr(
        "anet_switcher.updates_apply.asset_browser_url",
        lambda release, name: "https://example.test/client.zip",
    )

    def fake_download(url, dest, token, timeout):
        dest = Path(dest)
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("anet-client", b"#!/bin/sh\necho client\n")

    monkeypatch.setattr("anet_switcher.updates_apply.download_to_path", fake_download)
    monkeypatch.setattr(
        "anet_switcher.updates_apply.client_service_action",
        lambda cfg, action, timeout_sec=60.0: (True, "ok"),
    )

    release = {"tag_name": "v0.9.0", "assets": []}
    out = apply_client(base_cfg, release, "v0.9.0", "0.9.0")
    assert out["ok"] is True, out
    assert (install / "anet-client").is_file()
    assert tag.read_text(encoding="utf-8").strip() == "v0.9.0"


def test_apply_server_host_ok(fake_ssh, monkeypatch, base_cfg, tmp_path):
    base_cfg["servers"] = ["10.0.0.1:8443"]
    base_cfg["anet_server_install_dir"] = "/root/server"
    bin_local = tmp_path / "anet-server"
    bin_local.write_bytes(b"SERVERBIN")

    fake_ssh.install(
        monkeypatch,
        "anet_switcher.updates_apply",
        "anet_switcher.server_runtime",
    )
    # remote_server_action uses run_remote_command from server_runtime
    monkeypatch.setattr(
        "anet_switcher.updates_apply.remote_server_action",
        lambda *a, **k: (0, "", ""),
    )

    out = apply_server_host(base_cfg, "10.0.0.1", "v0.9.0", bin_local)
    assert out["ok"] is True, out
    assert out["tag"] == "v0.9.0"
    remotes = [p["remote"] for p in fake_ssh.put_calls]
    assert any(r.endswith("anet-server.new") or "anet-server" in r for r in remotes)
    assert any("mkdir -p" in c for c in fake_ssh.calls)
    assert any("mv -f" in c for c in fake_ssh.calls)


def test_apply_server_host_mkdir_fail(fake_ssh, monkeypatch, base_cfg, tmp_path):
    bin_local = tmp_path / "anet-server"
    bin_local.write_bytes(b"x")
    fake_ssh.on_cmd("mkdir -p", (1, "", "nope"))
    fake_ssh.install(monkeypatch, "anet_switcher.updates_apply")
    monkeypatch.setattr(
        "anet_switcher.updates_apply.remote_server_action",
        lambda *a, **k: (0, "", ""),
    )
    out = apply_server_host(base_cfg, "10.0.0.1", "v0.9.0", bin_local)
    assert out["ok"] is False
    assert "mkdir" in (out.get("error") or "").lower() or "nope" in (out.get("error") or "")
