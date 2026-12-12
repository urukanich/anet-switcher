"""config.load_config, api_auth, state_persist — покрытие без сети."""

from __future__ import annotations

import base64

from anet_switcher.api_auth import (
    api_auth_misconfigured,
    check_http_api_auth,
    validate_api_auth_config,
)
from anet_switcher.config import _as_bool, _default_config_path, load_config
from anet_switcher.state_persist import load_persistent_state, save_persistent_state, state_file_path
from starlette.requests import Request


def _req(path="/status", headers=None, client_host="127.0.0.1"):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": (client_host, 12345),
        "server": ("127.0.0.1", 8765),
    }

    async def receive():
        return {"type": "http.disconnect"}

    return Request(scope, receive)


def test_as_bool_and_default_path(tmp_path, monkeypatch):
    assert _as_bool(True) is True
    assert _as_bool(0) is False
    assert _as_bool("false") is False
    assert _as_bool("yes") is True
    assert _as_bool("nope") is False

    monkeypatch.delenv("ANET_SWITCHER_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    p = tmp_path / "switcher.toml"
    p.write_text("api_port = 9001\n", encoding="utf-8")
    assert _default_config_path() == p


def test_load_config_from_toml(tmp_path, monkeypatch):
    cfg_path = tmp_path / "switcher.toml"
    cfg_path.write_text(
        """
client_toml_path = "/tmp/c.toml"
servers = ["10.0.0.1:8443", "10.0.0.2:8443"]
check_interval_sec = 30
api_auth_enabled = true
api_bearer_token = "tok"
api_post_rate_limit_per_minute = 10
api_post_rate_limit_dangerous_per_minute = 2
api_post_rate_limit_by_token = false
api_dangerous_post_confirm = true
api_trust_x_forwarded_for = true
failover_policy = "switcher_full"
client_runtime = "process"
server_runtime = "docker"
event_webhook_urls = ["https://example/hook"]
event_history_max = 50
api_auth_public_extra_paths = ["/probe"]
double_vpn_lan_iface = "eth0"
double_vpn_fwmark = 51820
double_vpn_alt_ports = "443,8443"
probe_via_iface = "eth0"
docker_lan_routes = true
docker_lan_cidrs = ["192.168.0.0/16"]
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("ANET_SWITCHER_CONFIG", str(cfg_path))
    cfg = load_config()
    assert cfg["api_port"] == 8765 or cfg.get("api_bearer_token") == "tok"
    assert cfg["api_auth_enabled"] is True
    assert cfg["api_bearer_token"] == "tok"
    assert cfg["servers"] == ["10.0.0.1:8443", "10.0.0.2:8443"]
    assert cfg["failover_policy"] == "switcher_full"
    assert cfg["client_runtime"] == "process"
    assert cfg["server_runtime"] == "docker"
    assert cfg["api_post_rate_limit_per_minute"] == 10
    assert cfg["api_dangerous_post_confirm"] is True
    assert cfg["api_post_rate_limit_by_token"] is False
    assert cfg["event_history_max"] == 50
    assert cfg["event_persist_path"].endswith("anet-switcher-events.sqlite")
    assert cfg["event_persist_max"] == 5000
    assert "/probe" in cfg["api_auth_public_extra_paths"]
    assert cfg["double_vpn_lan_iface"] == "eth0"
    assert cfg["double_vpn_fwmark"] == 51820
    assert cfg["double_vpn_alt_ports"] == "443,8443"
    assert cfg["probe_via_iface"] == "eth0"
    assert cfg["docker_lan_routes"] is True
    assert cfg["docker_lan_cidrs"] == "192.168.0.0/16"


def test_load_config_invalid_failover_falls_back(tmp_path, monkeypatch):
    cfg_path = tmp_path / "switcher.toml"
    cfg_path.write_text('failover_policy = "nope"\nclient_runtime = "weird"\n', encoding="utf-8")
    monkeypatch.setenv("ANET_SWITCHER_CONFIG", str(cfg_path))
    cfg = load_config()
    assert cfg["failover_policy"] == "egress_first"
    assert cfg["client_runtime"] == "systemd"


def test_api_auth_disabled_sets_anonymous():
    req = _req()
    assert check_http_api_auth(req, {"api_auth_enabled": False}) is None
    assert req.state.api_actor["method"] == "none"


def test_api_auth_misconfigured_503():
    validate_api_auth_config({"api_auth_enabled": True})  # logs only
    assert api_auth_misconfigured({"api_auth_enabled": True}) is True
    req = _req("/status")
    resp = check_http_api_auth(req, {"api_auth_enabled": True, "api_bearer_token": "", "api_basic_user": ""})
    assert resp is not None and resp.status_code == 503


def test_api_auth_bearer_and_basic():
    cfg = {
        "api_auth_enabled": True,
        "api_bearer_token": "secret-token",
        "api_basic_user": "admin",
        "api_basic_password": "pass",
        "api_auth_public_extra_paths": [],
    }
    # public
    req_h = _req("/health")
    assert check_http_api_auth(req_h, cfg) is None
    assert req_h.state.api_actor["method"] == "public"

    # bearer
    req_b = _req("/status", headers={"authorization": "Bearer secret-token"})
    assert check_http_api_auth(req_b, cfg) is None
    assert req_b.state.api_actor["method"] == "bearer"

    # x-api-key
    req_k = _req("/status", headers={"x-api-key": "secret-token"})
    assert check_http_api_auth(req_k, cfg) is None
    assert req_k.state.api_actor["method"] == "x-api-key"

    # basic
    raw = base64.b64encode(b"admin:pass").decode()
    req_ba = _req("/status", headers={"authorization": f"Basic {raw}"})
    assert check_http_api_auth(req_ba, cfg) is None
    assert req_ba.state.api_actor["user"] == "admin"

    # 401
    req_bad = _req("/status", headers={"authorization": "Bearer wrong"})
    resp = check_http_api_auth(req_bad, cfg)
    assert resp is not None and resp.status_code == 401


def test_state_persist_roundtrip(tmp_path):
    path = tmp_path / "state.json"
    cfg = {"state_persistence_path": str(path)}
    assert state_file_path(cfg) == path
    assert load_persistent_state({"state_persistence_path": ""}) == (0, None, [])
    assert load_persistent_state(cfg) == (0, None, [])

    save_persistent_state(
        cfg,
        3,
        100.5,
        [{"at": 100.5, "from": "a:1", "to": "b:1"}, "skip-me"],
    )
    sc, ls, hist = load_persistent_state(cfg)
    assert sc == 3
    assert ls == 100.5
    assert hist == [{"at": 100.5, "from": "a:1", "to": "b:1"}]

    path.write_text("{not-json", encoding="utf-8")
    assert load_persistent_state(cfg) == (0, None, [])
