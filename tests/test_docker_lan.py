"""Docker bridge: LAN return-path мимо ANet /1."""

from __future__ import annotations

from unittest.mock import patch

from anet_switcher import docker_lan as dl


def _cfg(**extra):
    cfg = {
        "docker_lan_routes": True,
        "docker_lan_cidrs": "192.168.0.0/16",
        "double_vpn_lan_iface": "eth0",
        "double_vpn_anet_iface": "anet-client",
        "double_vpn_endpoint": "192.168.1.188:64229",
    }
    cfg.update(extra)
    return cfg


def test_skip_when_not_docker(monkeypatch):
    monkeypatch.setattr(dl, "running_in_docker", lambda: False)
    st = dl.docker_lan_status(_cfg())
    assert st["enabled"] is False
    assert st["ok"] is True
    out = dl.apply_docker_lan_routes(_cfg())
    assert out.get("skipped") is True


def test_apply_replaces_lan_via_gateway(monkeypatch):
    monkeypatch.setattr(dl, "running_in_docker", lambda: True)
    calls: list[list[str]] = []

    def fake_run(cmd):
        calls.append(list(cmd))
        if cmd[:3] == ["ip", "route", "replace"]:
            return 0, "", ""
        if cmd[:5] == ["ip", "-4", "route", "show", "dev"]:
            return 0, "172.18.0.0/16 proto kernel scope link src 172.18.0.2\n", ""
        if cmd[:4] == ["ip", "-4", "route", "show"]:
            return 0, "192.168.0.0/16 via 172.18.0.1 dev eth0\n", ""
        return 0, "default via 172.18.0.1 dev eth0\n", ""

    with (
        patch.object(dl, "_run", side_effect=fake_run),
        patch.object(dl, "resolve_lan_gateway", return_value="172.18.0.1"),
        patch.object(dl, "resolve_lan_iface", return_value="eth0"),
    ):
        out = dl.apply_docker_lan_routes(_cfg())
    assert out["ok"] is True
    assert any(c[:3] == ["ip", "route", "replace"] and "192.168.0.0/16" in c for c in calls)


def test_status_needs_reapply_when_lan_via_tun(monkeypatch):
    monkeypatch.setattr(dl, "running_in_docker", lambda: True)

    def fake_run(cmd):
        if cmd[:5] == ["ip", "-4", "route", "show", "dev"]:
            return 0, "172.18.0.0/16 proto kernel scope link src 172.18.0.2\n", ""
        if cmd[:4] == ["ip", "-4", "route", "show"] and "table" in cmd:
            return 0, "", ""
        if cmd[:4] == ["ip", "-4", "route", "show"]:
            return 0, "", ""
        return 0, "default via 172.18.0.1 dev eth0\n", ""

    with (
        patch.object(dl, "_run", side_effect=fake_run),
        patch.object(dl, "resolve_lan_gateway", return_value="172.18.0.1"),
        patch.object(dl, "resolve_lan_iface", return_value="eth0"),
    ):
        st = dl.docker_lan_status(_cfg())
        heal = dl.maybe_reapply_docker_lan_routes(_cfg())
    assert st["needs_reapply"] is True
    assert "192.168.0.0/16" in st["missing"]
    assert heal and heal.get("reapplied") is True


def test_disabled_by_config(monkeypatch):
    monkeypatch.setattr(dl, "running_in_docker", lambda: True)
    assert dl.docker_lan_enabled(_cfg(docker_lan_routes=False)) is False


def test_empty_cidrs_prefer_endpoint_slash24():
    cfg = _cfg(docker_lan_cidrs="")
    assert dl.docker_lan_cidrs(cfg) == ["192.168.1.0/24"]
    assert dl.cidr_from_double_vpn_endpoint(cfg) == "192.168.1.0/24"


def test_empty_cidrs_fallback_rfc1918_without_private_endpoint():
    cfg = _cfg(docker_lan_cidrs="", double_vpn_endpoint="vpn.example.com:51820")
    assert dl.docker_lan_cidrs(cfg) == list(dl.DEFAULT_LAN_CIDRS)


def test_merge_exclude_route_for_adds_lan():
    text = '[main]\naddress = "x"\nexclude_route_for = ["10.0.0.0/8"]\n'
    new, added = dl.merge_exclude_route_for(text, ["192.168.1.0/24", "10.0.0.0/8"])
    assert added == ["192.168.1.0/24"]
    assert "192.168.1.0/24" in new
    assert dl.parse_exclude_route_for(new) == ["10.0.0.0/8", "192.168.1.0/24"]
