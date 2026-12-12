"""Q.2: bootstrap allowlist / dry_run / mkdir fail / systemd happy path via FakeRemote."""

from __future__ import annotations

from anet_switcher.server_bootstrap import (
    _bootstrap_host_allowlisted,
    bootstrap_one_host,
)


def test_bootstrap_allowlist():
    cfg = {"anet_server_bootstrap_host_allowlist": ["10.0.0.5"]}
    assert _bootstrap_host_allowlisted(cfg, "10.0.0.5", []) is True
    assert _bootstrap_host_allowlisted(cfg, "10.0.0.9", []) is False
    assert _bootstrap_host_allowlisted(cfg, "10.0.0.9", ["10.0.0.9:8443"]) is True
    assert _bootstrap_host_allowlisted({"anet_server_bootstrap_host_allowlist": []}, "x", []) is True


def test_bootstrap_dry_run(fake_ssh, monkeypatch, base_cfg, tmp_path):
    cfg = dict(base_cfg)
    cfg["anet_server_bootstrap_enabled"] = True
    cfg["server_runtime"] = "systemd"
    # без SQLite — dry_run не пишет в БД
    cfg["anet_server_config_db"] = ""
    fake_ssh.on_cmd("BIN=", (0, "BIN=0\nUNIT=0\n", ""))
    fake_ssh.install(monkeypatch, "anet_switcher.server_bootstrap")
    bin_path = tmp_path / "anet-server"
    bin_path.write_bytes(b"\x7fELFfake")
    out = bootstrap_one_host(
        cfg,
        "10.0.0.1",
        "v0.9.0",
        "0.9.0",
        bin_path,
        "0.0.0.0:8443",
        "reinstall",
        dry_run=True,
    )
    assert out["ok"] is True
    assert out.get("dry_run") is True
    assert out.get("probe", {}).get("has_binary") is False


def test_bootstrap_mkdir_fail(fake_ssh, monkeypatch, base_cfg, tmp_path):
    cfg = dict(base_cfg)
    cfg["anet_server_config_db"] = ""
    cfg["server_runtime"] = "systemd"
    fake_ssh.on_cmd("BIN=", (0, "BIN=0\nUNIT=0\n", ""))
    fake_ssh.on_cmd("mkdir -p", (1, "", "mkdir failed"))
    fake_ssh.install(monkeypatch, "anet_switcher.server_bootstrap")
    bin_path = tmp_path / "anet-server"
    bin_path.write_bytes(b"bin")
    out = bootstrap_one_host(
        cfg,
        "10.0.0.1",
        "v0.9.0",
        "0.9.0",
        bin_path,
        "0.0.0.0:8443",
        "reinstall",
        dry_run=False,
    )
    assert out["ok"] is False
    assert "mkdir" in (out.get("error") or "").lower()


def test_bootstrap_systemd_ok(fake_ssh, monkeypatch, base_cfg, tmp_path):
    cfg = dict(base_cfg)
    cfg["anet_server_config_db"] = ""
    cfg["server_runtime"] = "systemd"
    fake_ssh.on_cmd("BIN=", (0, "BIN=0\nUNIT=0\n", ""))
    fake_ssh.install(monkeypatch, "anet_switcher.server_bootstrap")
    # set_host_runtime may touch db — leave empty path
    bin_path = tmp_path / "anet-server"
    bin_path.write_bytes(b"bin")
    out = bootstrap_one_host(
        cfg,
        "10.0.0.1",
        "v0.9.0",
        "0.9.0",
        bin_path,
        "0.0.0.0:8443",
        "reinstall",
        dry_run=False,
    )
    assert out["ok"] is True, out
    assert out.get("runtime") == "systemd"
    assert fake_ssh.put_calls  # binary + tag + toml + unit
    assert any("systemctl start" in c for c in fake_ssh.calls)
