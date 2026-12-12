"""D.11: host_on_wan policy routing (mocked ip)."""

from __future__ import annotations

import anet_switcher.double_vpn.routing as rt


def _cfg(**kw):
    base = {
        "double_vpn_enabled": True,
        "double_vpn_host_on_wan": True,
        "double_vpn_iface": "wg0",
        "double_vpn_anet_iface": "anet-client",
        "double_vpn_lan_iface": "eth0",
        "double_vpn_address": "10.66.0.1/24",
        "double_vpn_anet_table": 51821,
        "double_vpn_fwmark": 51820,
    }
    base.update(kw)
    return base


def test_apply_moves_fulltunnel_and_adds_rules(monkeypatch):
    calls: list[list[str]] = []
    state = {"main_half": True, "rules": False}

    def fake_run(cmd, check=False):
        calls.append(list(cmd))
        joined = " ".join(cmd)
        if "del" in cmd and ("0.0.0.0/1" in cmd or "128.0.0.0/1" in cmd):
            state["main_half"] = False
            return 0, "", ""
        if "rule" in cmd and "add" in cmd:
            state["rules"] = True
            return 0, "", ""
        if "default" in cmd and "show" in cmd:
            return 0, "default via 192.168.1.1 dev eth0", ""
        if cmd[:4] == ["ip", "-4", "route", "show"] and "table" in cmd and "main" in cmd:
            if state["main_half"]:
                return 0, "0.0.0.0/1 dev anet-client\n128.0.0.0/1 dev anet-client\n", ""
            return 0, "default via 192.168.1.1 dev eth0\n", ""
        if cmd[:3] == ["ip", "rule", "show"]:
            if state["rules"]:
                return (
                    0,
                    "150: from all iif wg0 lookup 51821\n151: from 10.66.0.0/24 lookup 51821\n",
                    "",
                )
            return 0, "", ""
        if "show" in cmd and "table" in cmd and "51821" in cmd:
            return 0, "0.0.0.0/1 dev anet-client\n128.0.0.0/1 dev anet-client\n", ""
        if joined.startswith("ip route replace"):
            return 0, "", ""
        return 0, "", ""

    monkeypatch.setattr(rt, "_run", fake_run)
    monkeypatch.setattr(rt, "resolve_lan_gateway", lambda cfg: "192.168.1.1")
    out = rt.apply_host_on_wan_routing(_cfg())
    assert out["ok"] is True
    flat = [" ".join(c) for c in calls]
    assert any("table 51821" in x and "0.0.0.0/1" in x for x in flat)
    assert any("iif wg0 lookup 51821" in x for x in flat)
    assert any("from 10.66.0.0/24 lookup 51821" in x for x in flat)
    assert any("default via 192.168.1.1 dev eth0" in x for x in flat)


def test_apply_skipped_when_disabled():
    out = rt.apply_host_on_wan_routing(_cfg(double_vpn_host_on_wan=False))
    assert out.get("skipped") is True


def test_remove_clears_rules(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, check=False):
        calls.append(list(cmd))
        return 0, "", ""

    monkeypatch.setattr(rt, "_run", fake_run)
    out = rt.remove_host_on_wan_routing(_cfg())
    assert out["ok"] is True
    flat = [" ".join(c) for c in calls]
    assert any("rule del iif wg0" in x for x in flat)
    assert any("route flush table 51821" in x for x in flat)


def test_status_needs_reapply_when_main_has_half(monkeypatch):
    def fake_run(cmd, check=False):
        if cmd[:4] == ["ip", "-4", "route", "show"] and "main" in cmd and "default" not in cmd:
            return 0, "0.0.0.0/1 dev anet-client\n", ""
        if "default" in cmd and "main" in cmd:
            return 0, "default via 192.168.1.1 dev eth0", ""
        if cmd[:3] == ["ip", "rule", "show"]:
            return 0, "150: from all iif wg0 lookup 51821\n", ""
        if "table" in cmd and "51821" in cmd:
            return 0, "0.0.0.0/1 dev anet-client\n", ""
        return 0, "", ""

    monkeypatch.setattr(rt, "_run", fake_run)
    st = rt.host_on_wan_status(_cfg())
    assert st["enabled"] is True
    assert st["needs_reapply"] is True
    assert "0.0.0.0/1" in st["main_anet_routes"]


def test_status_needs_reapply_when_table_empty(monkeypatch):
    """ok=false + needs_reapply=true при пустой ANet-table / missing from."""

    def fake_run(cmd, check=False):
        if cmd[:4] == ["ip", "-4", "route", "show"] and "main" in cmd and "default" not in cmd:
            return 0, "default via 192.168.1.1 dev eth0\n", ""
        if "default" in cmd and "main" in cmd:
            return 0, "default via 192.168.1.1 dev eth0", ""
        if cmd[:3] == ["ip", "rule", "show"]:
            return 0, "150: from all iif wg0 lookup 51821\n", ""
        if "table" in cmd and "51821" in cmd:
            return 0, "", ""
        return 0, "", ""

    monkeypatch.setattr(rt, "_run", fake_run)
    st = rt.host_on_wan_status(_cfg())
    assert st["ok"] is False
    assert st["needs_reapply"] is True
    assert st["rule_from_subnet"] is False
    assert not st["anet_table_routes"]


def test_maybe_reapply_calls_apply(monkeypatch):
    monkeypatch.setattr(
        rt,
        "host_on_wan_status",
        lambda cfg: {"needs_reapply": True, "ok": False, "enabled": True},
    )
    called = []

    def fake_apply(cfg):
        called.append(1)
        return {"ok": True}

    monkeypatch.setattr(rt, "apply_host_on_wan_routing", fake_apply)
    out = rt.maybe_reapply_host_on_wan(_cfg())
    assert called == [1]
    assert out and out.get("ok") is True
