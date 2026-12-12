"""Double VPN: store, routing helpers, WireGuard provider mocks, API smoke."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from anet_switcher.double_vpn import service as dvpn_service
from anet_switcher.double_vpn import store
from anet_switcher.double_vpn.providers import wireguard as wg
from anet_switcher.double_vpn.routing import (
    _subnet_cidr,
    apply_wg_endpoint_routing,
    maybe_reapply_wg_endpoint_routing,
    resolve_anet_iface,
    resolve_lan_iface,
    wg_endpoint_routing_status,
)


@pytest.fixture
def dvpn_cfg(base_cfg, tmp_path):
    cfg = dict(base_cfg)
    cfg.update(
        {
            "double_vpn_enabled": True,
            "double_vpn_endpoint": "vpn.example.com:51820",
            "double_vpn_endpoint_public": "vpn-public.example.com:51820",
            "double_vpn_dns": "1.1.1.1",
            "double_vpn_db": str(tmp_path / "dvpn.sqlite"),
            "double_vpn_data_dir": str(tmp_path / "dvpn-data"),
            "double_vpn_address": "10.66.0.1/24",
            "double_vpn_anet_iface": "anet-client",
        }
    )
    return cfg


def test_store_peers_crud(dvpn_cfg):
    addr = store.next_peer_address(dvpn_cfg, "10.66.0.1/24")
    assert addr.startswith("10.66.0.")
    assert addr.endswith("/32")
    assert addr != "10.66.0.1/32"

    peer = store.insert_peer(
        dvpn_cfg,
        name="phone",
        public_key="pubAAA",
        private_key="privAAA",
        address=addr,
    )
    assert peer["id"] >= 1
    assert peer["name"] == "phone"
    listed = store.list_peers(dvpn_cfg)
    assert len(listed) == 1
    assert "private_key" not in listed[0]

    got = store.get_peer(dvpn_cfg, peer["id"])
    assert got and got["private_key"] == "privAAA"

    assert store.delete_peer(dvpn_cfg, peer["id"]) is True
    assert store.get_peer(dvpn_cfg, peer["id"]) is None


def test_routing_helpers(dvpn_cfg):
    assert _subnet_cidr("10.66.0.1/24") == "10.66.0.0/24"
    assert _subnet_cidr("10.66.66.1/24,fd42:42:42::1/64") == "10.66.66.0/24"
    assert resolve_anet_iface(dvpn_cfg) == "anet-client"
    assert resolve_lan_iface(dvpn_cfg) == "eth0"
    cfg2 = dict(dvpn_cfg)
    cfg2["double_vpn_anet_iface"] = ""
    cfg2["client_stats_network_iface"] = "tun0"
    assert resolve_anet_iface(cfg2) == "tun0"


def test_apply_wg_endpoint_routing_sets_fwmark(dvpn_cfg):
    from anet_switcher.double_vpn import routing as rt

    calls: list[list[str]] = []

    def fake_run(cmd, check=False):
        calls.append(list(cmd))
        if cmd[:4] == ["ip", "-4", "route", "show"] and "dev" in cmd and "scope" not in cmd:
            return (
                0,
                "default via 192.168.1.1 proto dhcp\n192.168.1.0/24 proto kernel scope link src 192.168.1.188\n",
                "",
            )
        if cmd[:3] == ["ip", "rule", "show"]:
            return 0, "0:\tfrom all lookup local\n", ""
        if "scope" in cmd and "link" in cmd:
            return 0, "192.168.1.0/24 proto kernel scope link src 192.168.1.188\n", ""
        if "route" in cmd and "get" in cmd:
            return 0, "1.1.1.1 via 192.168.1.1 dev eth0 table 51820 mark 0xca6c\n", ""
        if cmd[:3] == ["ip", "link", "show"]:
            return 0, "", ""
        if cmd[:3] == ["ip", "-br", "link"]:
            return 0, "wg0              UNKNOWN        <POINTOPOINT,NOARP,UP,LOWER_UP>", ""
        if cmd[:3] == ["wg", "show", "wg0"] and len(cmd) >= 4 and cmd[3] == "fwmark":
            return 0, "0xca6c", ""
        if cmd[:4] == ["ip", "-4", "route", "show"] and "table" in cmd:
            return 0, "default via 192.168.1.1 dev eth0\n192.168.1.0/24 dev eth0 scope link\n", ""
        return 0, "", ""

    with patch.object(rt, "_run", side_effect=fake_run):
        out = apply_wg_endpoint_routing(dvpn_cfg)
    assert out["ok"] is True
    assert out["fwmark"] == 51820
    assert any(c[:3] == ["wg", "set", "wg0"] and "fwmark" in c for c in calls)
    assert any(c[:3] == ["ip", "rule", "add"] for c in calls)


def test_wg_endpoint_routing_status_detects_mark_without_rule(dvpn_cfg):
    """D.12: mark на wg0 есть, rule/table нет — LTE peer мёртв, LAN peer жив."""
    from anet_switcher.double_vpn import routing as rt

    def fake_run(cmd, check=False):
        if cmd[:3] == ["ip", "link", "show"]:
            return 0, "", ""
        if cmd[:3] == ["ip", "-br", "link"]:
            return 0, "wg0              UNKNOWN        <POINTOPOINT,NOARP,UP,LOWER_UP>", ""
        if cmd[:3] == ["wg", "show", "wg0"] and len(cmd) >= 4 and cmd[3] == "fwmark":
            return 0, "0xca6c", ""
        if cmd[:3] == ["ip", "rule", "show"]:
            return 0, "0:\tfrom all lookup local\n32766:\tfrom all lookup main\n", ""
        if cmd[:4] == ["ip", "-4", "route", "show"] and "table" in cmd:
            return 0, "", ""
        if "route" in cmd and "get" in cmd:
            # без rule mark игнорируется → уходит в TUN
            return 0, "1.1.1.1 via 10.0.0.1 dev anet-client src 10.0.0.3\n", ""
        return 0, "", ""

    with patch.object(rt, "_run", side_effect=fake_run):
        st = wg_endpoint_routing_status(dvpn_cfg)
    assert st["iface_up"] is True
    assert st["has_fwmark"] is True
    assert st["has_rule"] is False
    assert st["needs_reapply"] is True
    assert st["ok"] is False
    assert "ip_rule" in (st.get("reason") or "")


def test_maybe_reapply_wg_endpoint_routing_heals(dvpn_cfg):
    from anet_switcher.double_vpn import routing as rt

    apply_calls = {"n": 0}

    def fake_status(cfg):
        return {
            "ok": False,
            "needs_reapply": True,
            "iface_up": True,
            "reason": "missing:ip_rule,table_default",
        }

    def fake_apply(cfg):
        apply_calls["n"] += 1
        return {"ok": True, "fwmark": 51820, "steps": []}

    with (
        patch.object(rt, "wg_endpoint_routing_status", side_effect=fake_status),
        patch.object(rt, "apply_wg_endpoint_routing", side_effect=fake_apply),
    ):
        out = maybe_reapply_wg_endpoint_routing(dvpn_cfg)
    assert out is not None
    assert out.get("reapplied") is True
    assert apply_calls["n"] == 1
    assert maybe_reapply_wg_endpoint_routing({**dvpn_cfg, "double_vpn_enabled": False}) is None


def test_generate_keypair_fallback():
    with patch.object(wg, "_run", return_value=(127, "", "not found")):
        priv, pub = wg.generate_keypair()
    assert len(priv) > 20 and len(pub) > 20


def test_wireguard_create_config_delete(dvpn_cfg):
    provider = wg.WireGuardProvider()

    def fake_run(cmd, input_text=None):
        if cmd[:2] == ["wg", "genkey"]:
            return 0, "privKEYBASE64====", ""
        if cmd[:2] == ["wg", "pubkey"]:
            return 0, "pubKEYBASE64=====", ""
        if cmd[:2] == ["wg", "genpsk"]:
            return 0, "pskKEYBASE64======", ""
        if cmd[:3] == ["ip", "link", "show"]:
            return 1, "", "not found"
        if cmd[:2] == ["wg", "show"]:
            return 1, "", "No such device"
        return 0, "", ""

    with patch.object(wg, "_run", side_effect=fake_run):
        out = provider.create_peer(dvpn_cfg, "laptop")
        assert out["ok"] is True
        assert out["peer"]["preshared_key"]
        pid = out["peer"]["id"]
        conf = provider.render_client_config(dvpn_cfg, pid)
        assert "PrivateKey =" in conf
        assert "PresharedKey =" in conf
        assert "Address = 10.66.0." in conf and "/32" in conf
        assert "Endpoint = vpn.example.com:51820" in conf
        assert "AllowedIPs = 0.0.0.0/0" in conf
        assert "DNS = 1.1.1.1" in conf
        conf_pub = provider.render_client_config(dvpn_cfg, pid, endpoint_profile="public")
        assert "Endpoint = vpn-public.example.com:51820" in conf_pub
        deleted = provider.delete_peer(dvpn_cfg, pid)
        assert deleted["ok"] is True


def test_resolve_endpoint_profiles(dvpn_cfg):
    from anet_switcher.double_vpn.providers.wireguard import resolve_client_endpoint

    assert resolve_client_endpoint(dvpn_cfg, "lan")[0] == "vpn.example.com:51820"
    assert resolve_client_endpoint(dvpn_cfg, "public")[0] == "vpn-public.example.com:51820"
    cfg2 = dict(dvpn_cfg)
    cfg2["double_vpn_endpoint_public"] = ""
    with pytest.raises(ValueError, match="endpoint_public"):
        resolve_client_endpoint(cfg2, "public")


SAMPLE_WG0 = """
[Interface]
Address = 10.66.66.1/24,fd42:42:42::1/64
ListenPort = 64229
PrivateKey = YBe5OeIlx3s5h3s5h3s5h3s5h3s5h3s5h3s5h3s5h30=

### Client asus
[Peer]
PublicKey = LgVBUd0VMYdo8cxPoLHwH78S4ymVILjyHoOT6fNT4Uc=
PresharedKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
AllowedIPs = 10.66.66.2/32,fd42:42:42::2/128

### Client win
[Peer]
PublicKey = vNOPLwDvixeM+baWOOKQFRJCkGZTCrHAWIFYi5CdJiM=
PresharedKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=
AllowedIPs = 10.66.66.3/32,fd42:42:42::3/128
"""


def test_import_wg_quick_preserves_identity(dvpn_cfg):
    from anet_switcher.double_vpn import import_wg

    parsed = import_wg.parse_wg_quick_conf(SAMPLE_WG0)
    assert parsed["interface"]["listen_port"] == 64229
    assert "10.66.66.1/24" in parsed["interface"]["address"]
    assert len(parsed["peers"]) == 2
    assert parsed["peers"][0]["name"] == "asus"
    assert parsed["peers"][0]["preshared_key"].startswith("AAA")
    assert parsed["peers"][0]["allowed_ips"].startswith("10.66.66.2/32")

    provider = wg.WireGuardProvider()

    def fake_run(cmd, input_text=None):
        if cmd[:2] == ["wg", "pubkey"]:
            return 0, "ServerPubKeyFromImport=======", ""
        if cmd[:3] == ["ip", "link", "show"]:
            return 1, "", ""
        return 0, "", ""

    with patch.object(wg, "_run", side_effect=fake_run):
        out = provider.import_wg_quick(dvpn_cfg, conf_text=SAMPLE_WG0, replace_peers=True)
    assert out["ok"] is True
    assert out["server_public_key"] == "ServerPubKeyFromImport======="
    assert out["peer_count"] == 2
    assert out["suggested_toml"]["double_vpn_listen_port"] == 64229
    peers = store.list_peers(dvpn_cfg)
    assert {p["name"] for p in peers} == {"asus", "win"}
    asus = store.get_peer_by_name(dvpn_cfg, "asus")
    assert asus and asus["preshared_key"].startswith("AAA")
    assert "fd42:42:42::2/128" in (asus.get("allowed_ips") or "")
    # imported peers have no client private key — config download must explain
    with pytest.raises(ValueError, match="private_key"):
        provider.render_client_config(dvpn_cfg, asus["id"])


def test_api_import(client, dvpn_cfg, monkeypatch, tmp_path):
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(dvpn_cfg))
    conf = tmp_path / "wg0.conf"
    conf.write_text(SAMPLE_WG0, encoding="utf-8")

    def fake_run(cmd, input_text=None):
        if cmd[:2] == ["wg", "pubkey"]:
            return 0, "ServerPubKeyFromImport=======", ""
        if cmd[:3] == ["ip", "link", "show"]:
            return 1, "", ""
        return 0, "", ""

    with patch("anet_switcher.double_vpn.providers.wireguard._run", side_effect=fake_run):
        r = client.post(
            "/double-vpn/import",
            json={"conf_path": str(conf), "replace_peers": True},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["peer_count"] == 2
    assert "migration_note" in body


def test_api_disabled_403(client, base_cfg, monkeypatch):
    base_cfg["double_vpn_enabled"] = False
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.get("/double-vpn/status")
    assert r.status_code == 403
    assert r.json()["error_code"] == "double_vpn_disabled"


def test_api_enabled_crud(client, dvpn_cfg, monkeypatch):
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(dvpn_cfg))

    def fake_run(cmd, input_text=None):
        if cmd[:2] == ["wg", "genkey"]:
            return 0, "AAAAAprivKEY=======", ""
        if cmd[:2] == ["wg", "pubkey"]:
            return 0, "AAAAApubKEY========", ""
        if cmd[:2] == ["wg", "genpsk"]:
            return 0, "AAAAApskKEY========", ""
        if cmd[:3] == ["ip", "link", "show"]:
            return 1, "", ""
        if cmd[:2] == ["wg", "show"]:
            return 1, "", ""
        if cmd[:3] == ["ip", "-br", "link"]:
            return 1, "", ""
        return 0, "", ""

    with patch("anet_switcher.double_vpn.providers.wireguard._run", side_effect=fake_run):
        r = client.get("/status")
        assert r.status_code == 200
        assert r.json()["double_vpn_enabled"] is True

        r = client.get("/double-vpn/status")
        assert r.status_code == 200
        assert r.json()["ok"] is True
        assert r.json()["peer_count"] == 0

        r = client.post("/double-vpn/peers", json={"name": "phone"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        pid = body["peer"]["id"]
        assert body["peer"]["private_key"]
        assert body["peer"]["preshared_key"]

        r = client.get("/double-vpn/peers")
        assert r.status_code == 200
        assert len(r.json()["peers"]) == 1
        assert r.json()["peers"][0]["has_preshared_key"] is True
        assert "preshared_key" not in r.json()["peers"][0]

        r = client.get(f"/double-vpn/peers/{pid}/config")
        assert r.status_code == 200
        assert "text/plain" in r.headers.get("content-type", "")
        assert b"PrivateKey" in r.content
        assert b"PresharedKey" in r.content
        assert b"Endpoint = vpn.example.com:51820" in r.content

        r = client.get(f"/double-vpn/peers/{pid}/config?endpoint=public")
        assert r.status_code == 200
        assert b"Endpoint = vpn-public.example.com:51820" in r.content
        assert r.headers.get("X-Endpoint-Profile") == "public"

        r = client.get(f"/double-vpn/peers/{pid}/qr?endpoint=lan")
        assert r.status_code == 200
        assert r.headers.get("content-type") == "image/png"
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n"

        r = client.delete(f"/double-vpn/peers/{pid}")
        assert r.status_code == 200
        assert r.json()["ok"] is True


def test_maybe_autostart_skips_when_disabled(dvpn_cfg):
    dvpn_cfg["double_vpn_enabled"] = False
    dvpn_cfg["double_vpn_autostart"] = True
    with patch.object(dvpn_service, "start") as start:
        dvpn_service.maybe_autostart(dvpn_cfg)
        start.assert_not_called()
