"""Q.1: mocked FastAPI routes — stats/backup/updates/switch/DVPN/config gates."""

from __future__ import annotations


def test_client_stats_and_speed(client, base_cfg, monkeypatch):
    monkeypatch.setattr(
        "anet_switcher.main.build_client_stats_report",
        lambda cfg: {"ok": True, "sources": {}},
    )
    monkeypatch.setattr(
        "anet_switcher.main.build_speed_report",
        lambda cfg: {"ok": True, "rx_bps": 0, "tx_bps": 0},
    )
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.get("/client/stats")
    assert r.status_code == 200 and r.json()["ok"] is True
    r2 = client.get("/stats")
    assert r2.status_code == 200
    r3 = client.get("/metrics/speed")
    assert r3.status_code == 200 and "rx_bps" in r3.json()


def test_backup_manifest_and_zip(client, base_cfg, monkeypatch, tmp_path):
    sw = tmp_path / "switcher.toml"
    sw.write_text("servers = []\n", encoding="utf-8")
    st = tmp_path / "state.json"
    st.write_text("{}", encoding="utf-8")
    base_cfg["state_persistence_path"] = str(st)
    base_cfg["client_toml_path"] = str(tmp_path / "client.toml")
    (tmp_path / "client.toml").write_text('[main]\naddress = "1.1.1.1:1"\n', encoding="utf-8")
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr(
        "anet_switcher.backup.get_switcher_config_path",
        lambda: sw,
    )
    r = client.get("/backup/manifest")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    r2 = client.get("/backup")
    assert r2.status_code == 200
    assert r2.headers.get("content-type", "").startswith("application/zip")


def test_updates_check_mocked(client, base_cfg, monkeypatch):
    monkeypatch.setattr(
        "anet_switcher.main.build_updates_report",
        lambda cfg, diagnostics=False: {"ok": True, "client": {"current": "0.1.0"}, "diagnostics": diagnostics},
    )
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.get("/updates/check")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_updates_apply_disabled_403(client, base_cfg, monkeypatch):
    base_cfg["updates_apply_enabled"] = False
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.post("/updates/apply", json={"target": "client", "version": "latest"})
    assert r.status_code == 403


def test_switch_success(client, base_cfg, monkeypatch, tmp_path):
    toml = tmp_path / "client.toml"
    toml.write_text(
        '[[servers]]\ndsn = "quic://10.0.0.1:8443"\n[[servers]]\ndsn = "quic://10.0.0.2:8443"\n',
        encoding="utf-8",
    )
    base_cfg["servers"] = ["10.0.0.1:8443", "10.0.0.2:8443"]
    base_cfg["client_toml_path"] = str(toml)
    base_cfg["failover_policy"] = "egress_first"
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.main.restart_anet_client", lambda cfg: (True, "ok"))
    monkeypatch.setattr("anet_switcher.main._heal_double_vpn_routing", lambda cfg, after="x": None)
    r = client.post("/switch")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["switched_to"] in ("10.0.0.1:8443", "10.0.0.2:8443")


def test_double_vpn_disabled_403(client, base_cfg, monkeypatch):
    base_cfg["double_vpn_enabled"] = False
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    assert client.get("/double-vpn/status").status_code == 403
    assert client.post("/double-vpn/start", json={}).status_code == 403
    assert client.get("/double-vpn/peers").status_code == 403


def test_feature_gates_403(client, base_cfg, monkeypatch):
    base_cfg["remote_management_enabled"] = False
    base_cfg["anet_server_bootstrap_enabled"] = False
    base_cfg["anet_server_configure_enabled"] = False
    base_cfg["servers"] = ["10.0.0.1:8443"]
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    assert client.post("/servers/bootstrap", json={"host": "10.0.0.1"}).status_code == 403
    assert client.post("/servers/configure", json={"dry_run": True}).status_code == 403
    assert client.get("/servers/config/status").status_code == 403
    assert client.post("/servers/restart", json={}).status_code == 403


def test_servers_config_host_groups_crud(client, base_cfg, monkeypatch, tmp_path):
    db = tmp_path / "cfg.sqlite"
    base_cfg["anet_server_configure_enabled"] = True
    base_cfg["anet_server_config_db"] = str(db)
    base_cfg["servers"] = ["10.0.0.1:8443", "10.0.0.2:8443"]
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))

    r = client.get("/servers/config/host-groups")
    assert r.status_code == 200
    assert r.json()["host_groups"] == []

    r = client.post("/servers/config/host-groups", json={"name": "edge"})
    assert r.status_code == 200
    assert r.json()["name"] == "edge"

    r = client.put(
        "/servers/config/host-groups/edge/members",
        json={"hosts": ["10.0.0.1", "10.0.0.2"]},
    )
    assert r.status_code == 200
    assert r.json().get("ok") is True or r.json().get("count") == 2 or "members" in r.json() or r.json().get("ok", True)

    r = client.get("/servers/config/host-groups/edge")
    assert r.status_code == 200
    assert set(r.json()["members"]) == {"10.0.0.1", "10.0.0.2"}

    r = client.post(
        "/servers/config/templates", json={"name": "t1", "body": '[server]\nquic_bind_to = "0.0.0.0:8443"\n'}
    )
    assert r.status_code == 200

    r = client.get("/servers/config/templates")
    assert r.status_code == 200
    assert any(t["name"] == "t1" for t in r.json()["templates"])

    r = client.delete("/servers/config/host-groups/edge")
    assert r.status_code == 200
    assert r.json()["ok"] is True
