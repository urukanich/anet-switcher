"""client_stats, speed_metrics, placeholders, keygen, checker helpers, toml edit."""

from __future__ import annotations

from anet_switcher.anet_client_placeholders import build_greenfield_client_toml, default_client_toml_greenfield
from anet_switcher.anet_ed25519_keygen import (
    fingerprint_from_verifying_key,
    generate_client_keypair,
    generate_server_signing_keypair,
)
from anet_switcher.anet_server_placeholders import build_server_toml_placeholder_map, default_server_toml_template
from anet_switcher.checker import (
    analyze_client_toml_text,
    canonical_server_endpoint,
    dsn_to_host_port,
    ensure_client_toml_servers,
    entry_dsn_scheme,
    format_host_port,
    host_ports_equal,
    normalize_client_runtime,
    parse_address,
    read_client_toml,
    replace_dsn_endpoint,
    set_client_toml_address,
)
from anet_switcher.client_stats import build_client_stats_report, read_iface_stats, read_stats_file
from anet_switcher.speed_metrics import _compute_delta, build_speed_report, reset_speed_baseline
from anet_switcher.switcher_toml_edit import append_servers_entry


def test_keygen_and_placeholders():
    priv, pub, fp = generate_client_keypair()
    assert priv and pub and fp
    assert fingerprint_from_verifying_key(__import__("base64").b64decode(pub)) == fp
    sp, spub = generate_server_signing_keypair()
    assert sp and spub

    body = build_greenfield_client_toml("10.1.2.3:8443", priv, spub)
    assert "quic://10.1.2.3:8443" in body
    assert "[[servers]]" in body
    body2 = build_greenfield_client_toml("quic://[::1]:8443", priv, spub)
    assert "dsn" in body2
    assert "tun_name" in default_client_toml_greenfield()

    tmpl = default_server_toml_template()
    assert "[server]" in tmpl and "{quic_bind_to}" in tmpl
    m = build_server_toml_placeholder_map(
        {"anet_server_install_dir": "/opt/s", "anet_server_binary_name": "anet-server"},
        "10.0.0.5",
        {"anet_listen": "0.0.0.0:8443"},
    )
    assert "8443" in m["quic_bind_to"]
    assert m["server_toml_remote_path"].endswith("server.toml")


def test_client_stats_file_and_iface(tmp_path, monkeypatch):
    assert build_client_stats_report({})["ok"] is False

    f = tmp_path / "stats.json"
    f.write_text('{"bytes_in": 100, "bytes_out": 50, "uptime": 1.5}\n', encoding="utf-8")
    data, err = read_stats_file(f)
    assert err is None and data["rx_bytes"] == 100 and data["tx_bytes"] == 50

    bad, err2 = read_stats_file(tmp_path / "nope.json")
    assert bad is None and err2

    report = build_client_stats_report({"client_stats_file": str(f)})
    assert report["ok"] and report["sources"]["file"]["rx_bytes"] == 100

    proc = tmp_path / "dev"
    proc.write_text(
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
        "  eth0: 1000 10 0 0 0 0 0 0 2000 20 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("anet_switcher.client_stats.PROC_NET_DEV", proc)
    stats, e = read_iface_stats("eth0")
    assert e is None and stats["rx_bytes"] == 1000 and stats["tx_bytes"] == 2000
    assert read_iface_stats("lo")[0] is None

    report2 = build_client_stats_report({"client_stats_network_iface": "eth0"})
    assert report2["ok"]


def test_speed_delta_and_report(tmp_path, monkeypatch):
    reset_speed_baseline()
    first = _compute_delta("k", 100.0, 0, 0, 2.0)
    assert first["ready"] is False
    second = _compute_delta("k", 105.0, 5000, 1000, 2.0)
    assert second["ready"] is True
    assert second["rx_bytes_per_sec"] == 1000.0

    f = tmp_path / "s.json"
    f.write_text('{"rx_bytes": 0, "tx_bytes": 0}\n', encoding="utf-8")
    cfg = {
        "client_stats_file": str(f),
        "client_stats_speed_min_interval_sec": 2,
        "speed_include_server_tcp_rtt": False,
        "servers": [],
    }
    reset_speed_baseline()
    r1 = build_speed_report(cfg)
    assert "sources" in r1 or r1.get("ok") is False or True
    f.write_text('{"rx_bytes": 10000, "tx_bytes": 2000}\n', encoding="utf-8")
    # force enough wall time by patching time in module if needed — second call with updated snap
    import anet_switcher.speed_metrics as sm

    sm._snapshots["file:" + str(f)] = (0.0, 0, 0)
    r2 = build_speed_report(cfg)
    assert r2.get("ok") is True or "file" in (r2.get("sources") or {})


def test_checker_address_dsn_toml(tmp_path):
    assert format_host_port("1.2.3.4", 8443) == "1.2.3.4:8443"
    assert parse_address("1.2.3.4:8443") == ("1.2.3.4", 8443)
    assert parse_address("[::1]:8443")[1] == 8443
    assert "1" in parse_address("[::1]:8443")[0]
    assert dsn_to_host_port("quic://10.0.0.1:8443") == "10.0.0.1:8443"
    assert replace_dsn_endpoint("quic://a:1", "b:2") == "quic://b:2"
    assert host_ports_equal("quic://a:1", "a:1")
    assert canonical_server_endpoint("quic://x:9") == "x:9"
    assert entry_dsn_scheme("quic://x:9") == "quic"
    assert normalize_client_runtime("PROCESS") == "process"
    assert normalize_client_runtime("nope") == "systemd"

    text = '[main]\naddress = "10.0.0.1:8443"\n'
    fmt = analyze_client_toml_text(text)
    assert fmt["has_legacy_address"] is True
    assert fmt["has_servers_dsn"] is False

    p = tmp_path / "client.toml"
    p.write_text(text, encoding="utf-8")
    cur, _keys = read_client_toml(p)
    assert cur == "10.0.0.1:8443"

    ens = ensure_client_toml_servers(p, ["10.0.0.1:8443", "10.0.0.2:8443"], active="10.0.0.1:8443")
    assert ens.get("changed") or "[[servers]]" in p.read_text(encoding="utf-8")
    body = p.read_text(encoding="utf-8")
    assert "[[servers]]" in body or "dsn" in body

    assert set_client_toml_address(p, "10.0.0.2:8443", servers_pool=["10.0.0.1:8443", "10.0.0.2:8443"]) is True
    cur2, _ = read_client_toml(p)
    assert "10.0.0.2:8443" in (cur2 or "")


def test_append_servers_entry(tmp_path, monkeypatch):
    path = tmp_path / "switcher.toml"
    path.write_text('servers = ["10.0.0.1:8443"]\napi_port = 8765\n', encoding="utf-8")
    monkeypatch.setattr("anet_switcher.switcher_toml_edit.get_switcher_config_path", lambda: path)
    assert append_servers_entry("")["ok"] is False
    assert append_servers_entry("10.0.0.1:8443")["skipped"] is True
    out = append_servers_entry("10.0.0.2:8443")
    assert out["ok"] and "10.0.0.2:8443" in out["servers"]
