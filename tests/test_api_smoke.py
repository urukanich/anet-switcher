"""API smoke через TestClient (без реального VPN/SSH)."""


def test_health_and_root(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    r = client.get("/")
    assert r.status_code == 200
    body = r.json()
    assert body["service"] == "anet-switcher"
    assert body.get("ui") == "/ui/"


def test_status_includes_failover_and_runtimes(client, base_cfg, monkeypatch):
    base_cfg["failover_policy"] = "egress_first"
    base_cfg["client_runtime"] = "process"
    base_cfg["server_runtime"] = "docker"
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.get("/status")
    assert r.status_code == 200
    data = r.json()
    assert data["failover_policy"] == "egress_first"
    assert data["client_runtime"] == "process"
    assert data["server_runtime"] == "docker"
    assert data["can_switch"] is False  # servers=[]
    assert data["flap"] is False
    assert data["flap_count"] == 0
    assert data["last_flap_at"] is None


def test_events_endpoint(client, base_cfg, monkeypatch):
    from anet_switcher.events import emit

    emit("switch", True, {"from": "a", "to": "b"}, cfg=base_cfg)
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.get("/events")
    assert r.status_code == 200
    data = r.json()
    assert "events" in data and "history_max" in data
    assert data.get("persisted") is False
    assert any(e["kind"] == "switch" for e in data["events"])


def test_switch_client_native_returns_400(client, base_cfg, monkeypatch):
    base_cfg["failover_policy"] = "client_native"
    base_cfg["servers"] = ["10.0.0.1:8443", "10.0.0.2:8443"]
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.post("/switch")
    assert r.status_code == 400
    body = r.json()
    assert body["ok"] is False
    assert body["failover_policy"] == "client_native"


def test_switch_single_server_400(client, base_cfg, monkeypatch):
    base_cfg["failover_policy"] = "egress_first"
    base_cfg["servers"] = ["10.0.0.1:8443"]
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.post("/switch")
    assert r.status_code == 400


def test_migrate_requires_remote_mgmt(client, base_cfg, monkeypatch):
    base_cfg["remote_management_enabled"] = False
    base_cfg["servers"] = ["10.0.0.1:8443"]
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.post("/servers/migrate-to-docker", json={"dry_run": True})
    assert r.status_code == 403


def test_ui_index_if_built(client):
    r = client.get("/ui/")
    # 200 если web/dist есть, иначе 404 — оба допустимы в CI без артефакта
    assert r.status_code in (200, 404)
    if r.status_code == 200:
        assert "text/html" in r.headers.get("content-type", "")
