"""Общие фикстуры: изолированный конфиг без фонового check-loop (servers=[])."""

from __future__ import annotations

import pytest
from anet_switcher.events import configure_event_history
from tests.ssh_fakes import FakeRemote


@pytest.fixture
def fake_ssh():
    """Scripted SSH/SFTP; тесты сами вызывают fake.install(monkeypatch, …)."""
    return FakeRemote()


@pytest.fixture
def base_cfg(tmp_path):
    client_toml = tmp_path / "client.toml"
    client_toml.write_text(
        '[main]\naddress = "10.0.0.1:8443"\n',
        encoding="utf-8",
    )
    return {
        "client_toml_path": str(client_toml),
        "anet_service_name": "anet-client",
        "client_runtime": "systemd",
        "anet_client_pid_file": str(tmp_path / "anet-client.pid"),
        "anet_client_install_dir": str(tmp_path),
        "anet_client_binary_name": "anet-client",
        "servers": [],
        "client_toml_dsn_scheme": "quic",
        "check_interval_sec": 60,
        "egress_check_url": "https://api.ipify.org",
        "egress_check_timeout_sec": 10,
        "ssh_port": 22,
        "remote_management_enabled": False,
        "ssh_remote_user": "root",
        "ssh_key_path": None,
        "anet_server_service_name": "anet-server",
        "ssh_exec_timeout_sec": 120,
        "ssh_exec_allowed_prefixes": [],
        "anet_github_repo": "ZeroTworu/anet",
        "github_token": None,
        "github_api_timeout_sec": 30,
        "github_releases_cache_sec": 300,
        "anet_client_version_file": "",
        "anet_server_install_dir": str(tmp_path / "server"),
        "anet_server_version_file": str(tmp_path / "server" / "anet.tag"),
        "updates_apply_enabled": False,
        "anet_server_binary_name": "anet-server",
        "anet_server_bootstrap_enabled": False,
        "anet_bootstrap_credentials_enabled": False,
        "anet_server_bootstrap_host_allowlist": [],
        "anet_server_bootstrap_server_toml_template": "",
        "anet_server_bootstrap_unit_template": "",
        "anet_server_bootstrap_server_toml_name": "server.toml",
        "anet_server_configure_enabled": False,
        "anet_server_config_db": str(tmp_path / "cfg.sqlite"),
        "github_download_timeout_sec": 300,
        "updates_linux_arch_override": "amd64",
        "api_host": "127.0.0.1",
        "api_port": 8765,
        "state_persistence_path": "",
        "state_switch_history_max": 0,
        "client_stats_file": "",
        "client_stats_network_iface": "",
        "client_stats_speed_min_interval_sec": 8,
        "speed_include_server_tcp_rtt": False,
        "speed_tcp_connect_timeout_sec": 2.0,
        "api_auth_enabled": False,
        "api_bearer_token": "",
        "api_basic_user": "",
        "api_basic_password": "",
        "api_auth_public_extra_paths": [],
        "probe_via_iface": "",
        "observability_bandwidth_probe_enabled": False,
        "observability_bandwidth_probe_megabytes": 4,
        "observability_bandwidth_ssh_timeout_sec": 120.0,
        "api_post_rate_limit_per_minute": 0,
        "api_post_rate_limit_dangerous_per_minute": 0,
        "api_post_rate_limit_by_token": True,
        "api_dangerous_post_confirm": False,
        "api_trust_x_forwarded_for": False,
        "failover_policy": "egress_first",
        "event_webhook_urls": [],
        "event_webhook_timeout_sec": 5.0,
        "event_history_max": 100,
        "event_persist_path": "",
        "event_persist_max": 5000,
        "server_runtime": "systemd",
        "anet_server_compose_dir": str(tmp_path / "server" / "compose"),
        "anet_server_docker_project": "anet-server",
        "double_vpn_enabled": False,
        "double_vpn_provider": "wireguard",
        "double_vpn_iface": "wg0",
        "double_vpn_listen_port": 51820,
        "double_vpn_address": "10.66.0.1/24",
        "double_vpn_endpoint": "vpn.example.com:51820",
        "double_vpn_endpoint_public": "vpn-public.example.com:51820",
        "double_vpn_dns": "1.1.1.1",
        "double_vpn_anet_iface": "anet-client",
        "double_vpn_db": str(tmp_path / "double-vpn.sqlite"),
        "double_vpn_data_dir": str(tmp_path / "double-vpn"),
        "double_vpn_autostart": False,
        "double_vpn_host_on_wan": False,
        "double_vpn_anet_table": 51821,
        "double_vpn_fwmark": 51820,
        "double_vpn_alt_ports": "443",
        "double_vpn_lan_iface": "eth0",
        "docker_lan_routes": True,
        "docker_lan_cidrs": "",
    }


@pytest.fixture(autouse=True)
def _reset_event_ring():
    configure_event_history(100)
    # очистить кольцо
    configure_event_history(0)
    configure_event_history(100)
    yield
    configure_event_history(0)
    configure_event_history(100)


@pytest.fixture
def client(base_cfg, monkeypatch):
    """FastAPI TestClient с патчем load_config (без фонового loop: servers=[])."""
    monkeypatch.setattr("anet_switcher.config.load_config", lambda: dict(base_cfg))
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    from fastapi.testclient import TestClient

    import main as main_mod

    with TestClient(main_mod.app) as c:
        yield c
