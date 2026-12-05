"""Rate limit (path/token), confirm опасных POST, backup, семантика server.toml."""

from __future__ import annotations

import pytest
from anet_switcher.rate_limit import reset_rate_limit_state_for_tests
from anet_switcher.server_configure import validate_server_toml_semantics


@pytest.fixture(autouse=True)
def _clear_rl():
    reset_rate_limit_state_for_tests()
    yield
    reset_rate_limit_state_for_tests()


def test_dangerous_confirm_required(client, base_cfg, monkeypatch):
    base_cfg["api_dangerous_post_confirm"] = True
    monkeypatch.setattr("anet_switcher.config.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.post("/switch")
    assert r.status_code == 400
    assert r.json().get("error_code") == "confirm_required"

    r2 = client.post("/switch", headers={"X-Confirm-Action": "true"})
    # servers=[] → 400 can_switch / policy, но не confirm
    assert r2.json().get("error_code") != "confirm_required"


def test_confirm_skipped_for_dry_run(client, base_cfg, monkeypatch):
    base_cfg["api_dangerous_post_confirm"] = True
    base_cfg["anet_server_configure_enabled"] = True
    base_cfg["remote_management_enabled"] = True
    monkeypatch.setattr("anet_switcher.config.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.post("/servers/configure", json={"dry_run": True, "hosts": []})
    assert r.json().get("error_code") != "confirm_required"


def test_rate_limit_dangerous_bucket(client, base_cfg, monkeypatch):
    base_cfg["api_post_rate_limit_dangerous_per_minute"] = 1
    base_cfg["api_dangerous_post_confirm"] = False
    monkeypatch.setattr("anet_switcher.config.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    client.post("/switch")
    r2 = client.post("/switch")
    assert r2.status_code == 429
    assert r2.json().get("error_code") == "rate_limited"


def test_backup_manifest_and_zip(client, base_cfg, tmp_path, monkeypatch):
    toml = tmp_path / "switcher.toml"
    toml.write_text("api_port = 8765\n", encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text('{"switches_count": 0}\n', encoding="utf-8")
    db = tmp_path / "cfg.sqlite"
    db.write_bytes(b"")  # empty file still packs; schema not required for zip test

    base_cfg["state_persistence_path"] = str(state)
    base_cfg["anet_server_config_db"] = str(db)
    base_cfg["client_toml_path"] = str(tmp_path / "missing-client.toml")
    monkeypatch.setenv("ANET_SWITCHER_CONFIG", str(toml))
    monkeypatch.setattr("anet_switcher.config.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.backup.get_switcher_config_path", lambda: toml)

    m = client.get("/backup/manifest")
    assert m.status_code == 200
    data = m.json()
    assert data["ok"] is True
    labels = {i["label"] for i in data["items"]}
    assert "state" in labels and "config_db" in labels

    z = client.get("/backup")
    assert z.status_code == 200
    assert z.headers.get("content-type", "").startswith("application/zip")
    assert z.content[:2] == b"PK"


def test_server_toml_semantics_ok_and_fail():
    good = {
        "network": {
            "mask": "24",
            "net": "10.0.0.0",
            "gateway": "10.0.0.1",
            "self_ip": "10.0.0.2",
            "if_name": "anet0",
        },
        "server": {"quic_bind_to": "0.0.0.0:8443"},
        "crypto": {"quic_cert": "/c.pem", "quic_key": "/k.pem", "server_signing_key": "abc"},
    }
    assert validate_server_toml_semantics(good) == []
    bad = {"server": {"quic_bind_to": "noport"}, "crypto": {}, "network": {}}
    errs = validate_server_toml_semantics(bad)
    assert any("quic_bind_to" in e for e in errs)
    assert any("crypto" in e or "quic_cert" in e for e in errs)


def test_audit_includes_actor(base_cfg, tmp_path, monkeypatch):
    from anet_switcher.api_actor import reset_api_actor, set_api_actor
    from anet_switcher.server_config_db import append_audit_log, list_audit_log

    db = tmp_path / "audit.sqlite"
    base_cfg["anet_server_config_db"] = str(db)
    token = set_api_actor({"method": "basic", "label": "admin", "user": "admin"})
    try:
        append_audit_log(base_cfg, "configure", True, {"dry_run": True})
    finally:
        reset_api_actor(token)
    out = list_audit_log(base_cfg, limit=5)
    assert out["ok"]
    assert out["entries"]
    assert out["entries"][0]["detail"].get("actor", {}).get("user") == "admin"
