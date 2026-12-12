"""D.4: probe_via_iface — bind helper и проброс underlay в collect_servers_status."""

from __future__ import annotations

import socket
from unittest.mock import MagicMock, patch

import pytest
from anet_switcher.checker import (
    bind_socket_to_iface,
    normalize_probe_via_iface,
    resolve_probe_via_iface,
)
from anet_switcher.observability import collect_servers_status, icmp_ping_probe


def test_normalize_probe_via_iface():
    assert normalize_probe_via_iface(None) is None
    assert normalize_probe_via_iface("") is None
    assert normalize_probe_via_iface("off") is None
    assert normalize_probe_via_iface("OFF") is None
    assert normalize_probe_via_iface("eth0") == "eth0"
    assert normalize_probe_via_iface("  eth0  ") == "eth0"


def test_resolve_probe_via_iface_defaults_to_underlay():
    assert resolve_probe_via_iface({}) == "eth0"
    assert resolve_probe_via_iface({"probe_via_iface": ""}) == "eth0"
    assert resolve_probe_via_iface({"double_vpn_lan_iface": "enp1s0"}) == "enp1s0"
    assert resolve_probe_via_iface({"probe_via_iface": "eth1"}) == "eth1"
    assert resolve_probe_via_iface({"probe_via_iface": "off"}) is None
    assert resolve_probe_via_iface({"probe_via_iface": "off", "double_vpn_lan_iface": "enp1s0"}) is None


def test_bind_socket_to_iface_bindtodevice(monkeypatch):
    sock = MagicMock()
    calls: list[tuple] = []

    def fake_setsockopt(level, opt, val):
        calls.append((level, opt, val))

    sock.setsockopt.side_effect = fake_setsockopt
    monkeypatch.setattr(socket, "SO_BINDTODEVICE", 25, raising=False)
    bind_socket_to_iface(sock, "eth0")
    assert calls
    assert calls[0][0] == socket.SOL_SOCKET
    assert calls[0][2] == b"eth0\0"
    sock.bind.assert_not_called()


def test_bind_socket_to_iface_fallback_ip(monkeypatch):
    sock = MagicMock()

    def fail_setsockopt(*_a, **_k):
        raise OSError("nope")

    sock.setsockopt.side_effect = fail_setsockopt
    monkeypatch.setattr(socket, "SO_BINDTODEVICE", 25, raising=False)
    with patch("anet_switcher.checker.iface_ipv4_addrs", return_value=["192.168.1.10"]):
        bind_socket_to_iface(sock, "eth0")
    sock.bind.assert_called_once_with(("192.168.1.10", 0))


def test_bind_socket_to_iface_fails_without_addrs(monkeypatch):
    sock = MagicMock()
    sock.setsockopt.side_effect = OSError("nope")
    monkeypatch.setattr(socket, "SO_BINDTODEVICE", 25, raising=False)
    with patch("anet_switcher.checker.iface_ipv4_addrs", return_value=[]), pytest.raises(OSError, match="eth0"):
        bind_socket_to_iface(sock, "eth0")


def _patch_probes(monkeypatch):
    seen_anet: list = []
    seen_ssh: list = []
    seen_icmp: list = []

    def fake_anet(host, port, keys, *, via_iface=None):
        seen_anet.append(via_iface)
        return True, "OK"

    def fake_ssh(host, port=22, timeout=5.0, *, banner_preview=False, via_iface=None):
        seen_ssh.append(via_iface)
        return True, "OK", None

    def fake_icmp(host, *, timeout_sec=2.0, via_iface=None):
        seen_icmp.append(via_iface)
        return {"ok": True, "ms": 1, "message": "OK"}

    monkeypatch.setattr("anet_switcher.observability.check_anet_reachable", fake_anet)
    monkeypatch.setattr("anet_switcher.observability.check_ssh_banner", fake_ssh)
    monkeypatch.setattr("anet_switcher.observability.icmp_ping_probe", fake_icmp)
    monkeypatch.setattr(
        "anet_switcher.observability.read_client_toml",
        lambda _p: ({}, {"private_key": "x", "server_pub_key": "y"}),
    )
    return seen_anet, seen_ssh, seen_icmp


def test_collect_servers_status_defaults_to_underlay(base_cfg, tmp_path, monkeypatch):
    cfg = dict(base_cfg)
    cfg["probe_via_iface"] = ""
    cfg["servers"] = ["10.0.0.1:8443", "10.0.0.2:8443"]
    cfg["client_toml_path"] = str(tmp_path / "client.toml")
    seen_anet, seen_ssh, seen_icmp = _patch_probes(monkeypatch)
    out = collect_servers_status(cfg, include_diagnostics=True, include_icmp=True)
    assert out.get("probe_via_iface") == "eth0"
    assert seen_anet == ["eth0", "eth0"]
    assert seen_ssh == ["eth0", "eth0"]
    assert seen_icmp == ["eth0", "eth0"]


def test_collect_servers_status_passes_probe_via(base_cfg, tmp_path, monkeypatch):
    cfg = dict(base_cfg)
    cfg["probe_via_iface"] = "eth0"
    cfg["servers"] = ["10.0.0.1:8443", "10.0.0.2:8443"]
    cfg["client_toml_path"] = str(tmp_path / "client.toml")
    seen_anet, seen_ssh, seen_icmp = _patch_probes(monkeypatch)
    out = collect_servers_status(cfg, include_diagnostics=True, include_icmp=True)
    assert out.get("probe_via_iface") == "eth0"
    assert seen_anet == ["eth0", "eth0"]
    assert seen_ssh == ["eth0", "eth0"]
    assert seen_icmp == ["eth0", "eth0"]
    assert out["diagnostics"]["probe_via_iface"] == "eth0"
    assert out["servers"][0]["diagnostics"]["probe_via_iface"] == "eth0"


def test_collect_servers_status_off_disables_underlay(base_cfg, tmp_path, monkeypatch):
    cfg = dict(base_cfg)
    cfg["probe_via_iface"] = "off"
    cfg["servers"] = ["10.0.0.1:8443"]
    cfg["client_toml_path"] = str(tmp_path / "client.toml")
    seen_anet, seen_ssh, seen_icmp = _patch_probes(monkeypatch)
    out = collect_servers_status(cfg, include_diagnostics=False, include_icmp=True)
    assert "probe_via_iface" not in out
    assert seen_anet == [None]
    assert seen_ssh == [None]
    assert seen_icmp == [None]


def test_icmp_ping_probe_icmplib_ok(monkeypatch):
    host = MagicMock()
    host.is_alive = True
    host.avg_rtt = 1.2
    captured: dict = {}

    def fake_ping(address, **kwargs):
        captured["address"] = address
        captured["kwargs"] = kwargs
        return host

    monkeypatch.setattr("icmplib.ping", fake_ping)
    out = icmp_ping_probe("1.1.1.1")
    assert out["ok"] is True
    assert out["ms"] == 1
    assert out["message"] == "OK"
    assert captured["address"] == "1.1.1.1"
    assert captured["kwargs"].get("count") == 1
    assert captured["kwargs"].get("privileged") is True
    assert captured["kwargs"].get("source") is None


def test_icmp_ping_probe_via_iface_passes_source(monkeypatch):
    host = MagicMock()
    host.is_alive = True
    host.avg_rtt = 3.0
    captured: dict = {}

    def fake_ping(address, **kwargs):
        captured.update(kwargs)
        return host

    monkeypatch.setattr("icmplib.ping", fake_ping)
    monkeypatch.setattr("anet_switcher.observability.iface_ipv4_addrs", lambda _i: ["192.168.1.10"])
    out = icmp_ping_probe("8.8.8.8", via_iface="eth0")
    assert out["ok"] is True
    assert captured.get("source") == "192.168.1.10"


def test_icmp_ping_probe_permission_null(monkeypatch):
    from icmplib import SocketPermissionError

    def boom(*_a, **_k):
        raise SocketPermissionError(True)

    monkeypatch.setattr("icmplib.ping", boom)
    out = icmp_ping_probe("1.1.1.1")
    assert out["ok"] is None
    assert "CAP_NET_RAW" in out["message"] or "прав" in out["message"]


def test_icmp_ping_probe_no_reply(monkeypatch):
    host = MagicMock()
    host.is_alive = False
    host.avg_rtt = 0
    monkeypatch.setattr("icmplib.ping", lambda *_a, **_k: host)
    out = icmp_ping_probe("1.1.1.1")
    assert out["ok"] is None
    assert out.get("soft") is True
    assert out.get("filtered") is True
    assert "filtered" in out["message"] or "нет ответа" in out["message"]


def test_icmp_ping_probe_iface_without_ip(monkeypatch):
    monkeypatch.setattr("anet_switcher.observability.iface_ipv4_addrs", lambda _i: [])
    out = icmp_ping_probe("1.1.1.1", via_iface="eth0")
    assert out["ok"] is False
    assert "IPv4" in out["message"]
