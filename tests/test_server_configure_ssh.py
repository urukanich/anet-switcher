"""Q.2: server_configure dry_run + apply via FakeRemote."""

from __future__ import annotations

from anet_switcher import server_config_db as db
from anet_switcher.server_configure import run_configure

_VALID_TOML = """
[network]
net = "10.0.0.0"
mask = "255.255.255.0"
gateway = "10.0.0.1"
self_ip = "10.0.0.2"
if_name = "anet0"

[server]
quic_bind_to = "0.0.0.0:8443"

[crypto]
quic_cert = "/c.pem"
quic_key = "/k.pem"
server_signing_key = "abcKEY"
"""


def _cfg_configure(base_cfg, tmp_path):
    cfg = dict(base_cfg)
    cfg["anet_server_configure_enabled"] = True
    cfg["remote_management_enabled"] = True
    cfg["anet_server_config_db"] = str(tmp_path / "cfg.sqlite")
    cfg["servers"] = ["10.0.0.1:8443"]
    cfg["ssh_key_path"] = None
    db.upsert_template(cfg, "edge", _VALID_TOML)
    db.upsert_binding(cfg, "10.0.0.1", "edge", "{}")
    return cfg


def test_configure_dry_run(base_cfg, tmp_path):
    cfg = _cfg_configure(base_cfg, tmp_path)
    out = run_configure(cfg, ["10.0.0.1"], None, dry_run=True, restart=False)
    assert out["ok"] is True
    assert out["results"][0]["dry_run"] is True
    assert "quic_bind_to" in out["results"][0]["rendered_preview"]


def test_configure_apply_ok(fake_ssh, monkeypatch, base_cfg, tmp_path):
    cfg = _cfg_configure(base_cfg, tmp_path)
    fake_ssh.install(monkeypatch, "anet_switcher.server_configure")
    monkeypatch.setattr(
        "anet_switcher.server_configure.host_server_runtime",
        lambda c, h: "systemd",
    )
    out = run_configure(cfg, ["10.0.0.1"], None, dry_run=False, restart=False)
    assert out["ok"] is True, out
    assert out["results"][0]["ok"] is True
    assert any("cp -a" in c or "server.toml" in c for c in fake_ssh.calls)
    assert fake_ssh.put_calls
    audit = db.list_audit_log(cfg, limit=5)
    assert audit["ok"] and any(e["kind"] == "configure" for e in audit["entries"])


def test_configure_backup_fail(fake_ssh, monkeypatch, base_cfg, tmp_path):
    cfg = _cfg_configure(base_cfg, tmp_path)
    fake_ssh.on_cmd("cp -a", (1, "", "permission denied"))
    fake_ssh.install(monkeypatch, "anet_switcher.server_configure")
    out = run_configure(cfg, ["10.0.0.1"], None, dry_run=False, restart=False)
    assert out["ok"] is False
    assert out["results"][0]["ok"] is False
    assert out["results"][0].get("phase") == "backup_before_configure"
