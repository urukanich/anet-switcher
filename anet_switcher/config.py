"""Конфигурация ANet Switcher из переменных окружения и/или TOML."""

from __future__ import annotations

import os
from pathlib import Path


def _default_config_path() -> Path:
    """Путь к switcher.toml: env, cwd, корень репо (рядом с main.py), пакет, /opt."""
    if os.environ.get("ANET_SWITCHER_CONFIG"):
        return Path(os.environ["ANET_SWITCHER_CONFIG"])
    pkg_dir = Path(__file__).resolve().parent
    repo_root = pkg_dir.parent
    for candidate in [
        Path.cwd() / "switcher.toml",
        repo_root / "switcher.toml",
        pkg_dir / "switcher.toml",
        Path("/opt/anet-client/switcher.toml"),
    ]:
        if candidate.exists():
            return candidate
    # дефолт для сообщения об ошибке / первого запуска: корень репо (checkout), иначе пакет
    if (repo_root / "main.py").exists():
        return repo_root / "switcher.toml"
    return pkg_dir / "switcher.toml"


def get_switcher_config_path() -> Path:
    """Путь к switcher.toml (то же разрешение, что у load_config)."""
    return _default_config_path()


def _as_bool(v) -> bool:
    """TOML bool; строка 'false' не должна превращаться в True (как при bool('false'))."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v != 0
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("0", "false", "no", "off", ""):
            return False
        if s in ("1", "true", "yes", "on"):
            return True
        return False
    return bool(v)


# Значения по умолчанию (переопределяются из TOML или env)
def load_config() -> dict:
    raw: dict = {
        "client_toml_path": os.environ.get("ANET_CLIENT_TOML", "/opt/anet-client/client.toml"),
        "anet_service_name": os.environ.get("ANET_SERVICE_NAME", "anet-client"),
        "client_runtime": (os.environ.get("ANET_CLIENT_RUNTIME", "systemd").strip().lower() or "systemd"),
        "anet_client_pid_file": os.environ.get("ANET_CLIENT_PID_FILE", "/var/run/anet-client.pid").strip(),
        "server_runtime": (os.environ.get("ANET_SERVER_RUNTIME", "systemd").strip().lower() or "systemd"),
        "anet_server_compose_dir": (os.environ.get("ANET_SERVER_COMPOSE_DIR", "").strip() or ""),
        "anet_server_docker_project": os.environ.get("ANET_SERVER_DOCKER_PROJECT", "anet-server").strip()
        or "anet-server",
        "servers": [],  # list of "host:port" или "quic://host:port" (API всё равно host:port)
        "client_toml_dsn_scheme": (os.environ.get("ANET_CLIENT_DSN_SCHEME", "quic").strip() or "quic"),
        "check_interval_sec": int(os.environ.get("ANET_SWITCHER_INTERVAL", "60")),
        "egress_check_url": os.environ.get("ANET_EGRESS_URL", "https://api.ipify.org"),
        "egress_check_timeout_sec": int(os.environ.get("ANET_EGRESS_TIMEOUT", "10")),
        # TUN iface: egress ок только если маршрут через него (пусто / off — выключить проверку).
        "egress_via_iface": os.environ.get("ANET_EGRESS_VIA_IFACE", "anet-client").strip(),
        # Underlay для проб пула (/servers/status): ANet/SSH/ICMP с LAN/WAN, не через TUN. Пусто/off — как раньше.
        "probe_via_iface": os.environ.get("ANET_PROBE_VIA_IFACE", "").strip(),
        "ssh_port": int(os.environ.get("ANET_SSH_PORT", "22")),
        "remote_management_enabled": os.environ.get("ANET_REMOTE_MANAGEMENT", "").lower() in ("1", "true", "yes"),
        "ssh_remote_user": os.environ.get("ANET_SSH_USER", "root"),
        "ssh_key_path": os.environ.get("ANET_SSH_KEY_PATH", "").strip() or None,
        "anet_server_service_name": os.environ.get("ANET_SERVER_SERVICE", "anet-server"),
        "ssh_exec_timeout_sec": int(os.environ.get("ANET_SSH_EXEC_TIMEOUT", "120")),
        "ssh_exec_allowed_prefixes": [],  # пусто = без whitelist
        "anet_github_repo": os.environ.get("ANET_GITHUB_REPO", "ZeroTworu/anet").strip(),
        "github_token": os.environ.get("ANET_GITHUB_TOKEN", "").strip() or None,
        "github_api_timeout_sec": int(os.environ.get("ANET_GITHUB_API_TIMEOUT", "30")),
        "github_releases_cache_sec": int(os.environ.get("ANET_GITHUB_CACHE_SEC", "300")),
        "anet_client_version_file": os.environ.get("ANET_CLIENT_VERSION_FILE", "").strip(),
        # На удалённых серверах: каталог установки (бинарник anet-server и anet.tag после развёртывания)
        "anet_server_install_dir": (os.environ.get("ANET_SERVER_INSTALL_DIR") or "/root/server").strip().rstrip("/"),
        "updates_apply_enabled": os.environ.get("ANET_UPDATES_APPLY", "").lower() in ("1", "true", "yes"),
        "anet_client_install_dir": (os.environ.get("ANET_CLIENT_INSTALL_DIR") or "/opt/anet-client")
        .strip()
        .rstrip("/"),
        "anet_client_binary_name": os.environ.get("ANET_CLIENT_BINARY", "anet-client").strip(),
        "anet_server_binary_name": os.environ.get("ANET_SERVER_BINARY", "anet-server").strip(),
        "anet_server_bootstrap_enabled": os.environ.get("ANET_SERVER_BOOTSTRAP", "").lower() in ("1", "true", "yes"),
        "anet_bootstrap_credentials_enabled": os.environ.get("ANET_BOOTSTRAP_CREDENTIALS", "").lower()
        in ("1", "true", "yes"),
        "anet_server_bootstrap_host_allowlist": [],
        "anet_server_bootstrap_server_toml_template": os.environ.get("ANET_BOOTSTRAP_SERVER_TOML_TEMPLATE", "").strip(),
        "anet_server_bootstrap_unit_template": os.environ.get("ANET_BOOTSTRAP_UNIT_TEMPLATE", "").strip(),
        "anet_server_bootstrap_server_toml_name": os.environ.get(
            "ANET_BOOTSTRAP_SERVER_TOML_NAME", "server.toml"
        ).strip(),
        "anet_server_configure_enabled": os.environ.get("ANET_SERVER_CONFIGURE", "").lower() in ("1", "true", "yes"),
        "anet_server_config_db": os.environ.get("ANET_SERVER_CONFIG_DB", "").strip(),
        "github_download_timeout_sec": int(os.environ.get("ANET_GITHUB_DOWNLOAD_TIMEOUT", "300")),
        "updates_linux_arch_override": os.environ.get("ANET_UPDATES_LINUX_ARCH", "").strip(),
        "api_host": os.environ.get("ANET_SWITCHER_API_HOST", "127.0.0.1"),
        "api_port": int(os.environ.get("ANET_SWITCHER_API_PORT", "8765")),
        "state_persistence_path": "",
        "state_switch_history_max": int(os.environ.get("ANET_STATE_HISTORY_MAX", "20")),
        "client_stats_file": os.environ.get("ANET_CLIENT_STATS_FILE", "").strip(),
        "client_stats_network_iface": os.environ.get("ANET_CLIENT_STATS_IFACE", "").strip(),
        "client_stats_speed_min_interval_sec": int(os.environ.get("ANET_SPEED_MIN_INTERVAL", "8")),
        "speed_include_server_tcp_rtt": os.environ.get("ANET_SPEED_SERVER_RTT", "").lower() in ("1", "true", "yes"),
        "speed_tcp_connect_timeout_sec": float(os.environ.get("ANET_SPEED_TCP_TIMEOUT", "2")),
        "api_auth_enabled": os.environ.get("ANET_API_AUTH", "").lower() in ("1", "true", "yes"),
        "api_bearer_token": os.environ.get("ANET_API_BEARER_TOKEN", "").strip(),
        "api_basic_user": os.environ.get("ANET_API_BASIC_USER", "").strip(),
        "api_basic_password": os.environ.get("ANET_API_BASIC_PASSWORD", ""),
        "api_auth_public_extra_paths": [],
        "observability_bandwidth_probe_enabled": False,
        "observability_bandwidth_probe_megabytes": 4,
        "observability_bandwidth_ssh_timeout_sec": 120.0,
        "api_post_rate_limit_per_minute": int(os.environ.get("ANET_POST_RATE_LIMIT", "0")),
        "api_post_rate_limit_dangerous_per_minute": int(os.environ.get("ANET_POST_RATE_LIMIT_DANGEROUS", "0")),
        "api_post_rate_limit_by_token": os.environ.get("ANET_POST_RATE_LIMIT_BY_TOKEN", "1").lower()
        not in ("0", "false", "no", "off"),
        "api_dangerous_post_confirm": os.environ.get("ANET_DANGEROUS_POST_CONFIRM", "").lower() in ("1", "true", "yes"),
        "api_trust_x_forwarded_for": os.environ.get("ANET_TRUST_X_FORWARDED_FOR", "").lower() in ("1", "true", "yes"),
        "failover_policy": (os.environ.get("ANET_FAILOVER_POLICY", "egress_first").strip().lower() or "egress_first"),
        "event_webhook_urls": [],
        "event_webhook_timeout_sec": float(os.environ.get("ANET_EVENT_WEBHOOK_TIMEOUT", "5")),
        "event_history_max": int(os.environ.get("ANET_EVENT_HISTORY_MAX", "100")),
        "event_persist_path": "",
        "event_persist_max": int(os.environ.get("ANET_EVENT_PERSIST_MAX", "5000")),
        "double_vpn_enabled": os.environ.get("ANET_DOUBLE_VPN", "").lower() in ("1", "true", "yes"),
        "double_vpn_provider": (os.environ.get("ANET_DOUBLE_VPN_PROVIDER", "wireguard").strip().lower() or "wireguard"),
        "double_vpn_iface": (os.environ.get("ANET_DOUBLE_VPN_IFACE", "wg0").strip() or "wg0"),
        "double_vpn_listen_port": int(os.environ.get("ANET_DOUBLE_VPN_PORT", "51820")),
        "double_vpn_address": (os.environ.get("ANET_DOUBLE_VPN_ADDRESS", "10.66.0.1/24").strip() or "10.66.0.1/24"),
        "double_vpn_endpoint": os.environ.get("ANET_DOUBLE_VPN_ENDPOINT", "").strip(),
        "double_vpn_endpoint_public": os.environ.get("ANET_DOUBLE_VPN_ENDPOINT_PUBLIC", "").strip(),
        "double_vpn_dns": (os.environ.get("ANET_DOUBLE_VPN_DNS", "").strip() or "1.1.1.1,8.8.8.8"),
        "double_vpn_anet_iface": os.environ.get("ANET_DOUBLE_VPN_ANET_IFACE", "").strip(),
        "double_vpn_lan_iface": os.environ.get("ANET_DOUBLE_VPN_LAN_IFACE", "").strip(),
        "double_vpn_fwmark": int(os.environ.get("ANET_DOUBLE_VPN_FWMARK", "51820")),
        "double_vpn_alt_ports": (os.environ.get("ANET_DOUBLE_VPN_ALT_PORTS", "443").strip() or "443"),
        "double_vpn_db": os.environ.get("ANET_DOUBLE_VPN_DB", "").strip(),
        "double_vpn_data_dir": os.environ.get("ANET_DOUBLE_VPN_DATA_DIR", "").strip(),
        "double_vpn_autostart": os.environ.get("ANET_DOUBLE_VPN_AUTOSTART", "").lower() in ("1", "true", "yes"),
        "double_vpn_host_on_wan": os.environ.get("ANET_DOUBLE_VPN_HOST_ON_WAN", "").lower() in ("1", "true", "yes"),
        "double_vpn_anet_table": int(os.environ.get("ANET_DOUBLE_VPN_ANET_TABLE", "51821")),
        "docker_lan_routes": os.environ.get("ANET_DOCKER_LAN_ROUTES", "1").lower()
        not in ("0", "false", "no", "off"),
        "docker_lan_cidrs": os.environ.get("ANET_DOCKER_LAN_CIDRS", "").strip(),
    }
    if "ANET_STATE_FILE" in os.environ:
        raw["state_persistence_path"] = os.environ["ANET_STATE_FILE"].strip()
    if "ANET_EVENT_PERSIST_PATH" in os.environ:
        raw["event_persist_path"] = os.environ["ANET_EVENT_PERSIST_PATH"].strip()
    if "ANET_SERVER_VERSION_FILE" in os.environ:
        raw["anet_server_version_file"] = os.environ["ANET_SERVER_VERSION_FILE"].strip()
    else:
        raw["anet_server_version_file"] = str(Path(raw["anet_server_install_dir"]) / "anet.tag")

    config_path = _default_config_path()
    if not config_path.exists():
        return raw

    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        with open(config_path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return raw

    if "client_toml_path" in data:
        raw["client_toml_path"] = str(data["client_toml_path"]).strip()
    if "anet_service_name" in data:
        raw["anet_service_name"] = str(data["anet_service_name"]).strip()
    if "client_runtime" in data and str(data["client_runtime"]).strip():
        raw["client_runtime"] = str(data["client_runtime"]).strip().lower()
    if "anet_client_pid_file" in data and str(data["anet_client_pid_file"]).strip():
        raw["anet_client_pid_file"] = str(data["anet_client_pid_file"]).strip()
    if "server_runtime" in data and str(data["server_runtime"]).strip():
        raw["server_runtime"] = str(data["server_runtime"]).strip().lower()
    if "anet_server_compose_dir" in data and data["anet_server_compose_dir"] is not None:
        raw["anet_server_compose_dir"] = str(data["anet_server_compose_dir"]).strip()
    if "anet_server_docker_project" in data and str(data["anet_server_docker_project"]).strip():
        raw["anet_server_docker_project"] = str(data["anet_server_docker_project"]).strip()
    if "servers" in data:
        raw["servers"] = [str(s).strip() for s in data["servers"] if s]
    if "client_toml_dsn_scheme" in data and str(data["client_toml_dsn_scheme"]).strip():
        raw["client_toml_dsn_scheme"] = str(data["client_toml_dsn_scheme"]).strip().lower()
    if "check_interval_sec" in data:
        raw["check_interval_sec"] = int(data["check_interval_sec"])
    if "egress_check_url" in data:
        raw["egress_check_url"] = str(data["egress_check_url"]).strip()
    if "egress_check_timeout_sec" in data:
        raw["egress_check_timeout_sec"] = int(data["egress_check_timeout_sec"])
    if "egress_via_iface" in data:
        raw["egress_via_iface"] = str(data["egress_via_iface"] or "").strip()
    if "probe_via_iface" in data:
        raw["probe_via_iface"] = str(data["probe_via_iface"] or "").strip()
    if "ssh_port" in data:
        raw["ssh_port"] = int(data["ssh_port"])
    if "remote_management_enabled" in data:
        raw["remote_management_enabled"] = _as_bool(data["remote_management_enabled"])
    if "ssh_remote_user" in data:
        raw["ssh_remote_user"] = str(data["ssh_remote_user"]).strip()
    if "ssh_key_path" in data and str(data["ssh_key_path"]).strip():
        raw["ssh_key_path"] = str(data["ssh_key_path"]).strip()
    elif "ssh_key_path" in data:
        raw["ssh_key_path"] = None
    if "anet_server_service_name" in data:
        raw["anet_server_service_name"] = str(data["anet_server_service_name"]).strip()
    if "ssh_exec_timeout_sec" in data:
        raw["ssh_exec_timeout_sec"] = int(data["ssh_exec_timeout_sec"])
    if "ssh_exec_allowed_prefixes" in data and data["ssh_exec_allowed_prefixes"] is not None:
        raw["ssh_exec_allowed_prefixes"] = [str(p).strip() for p in data["ssh_exec_allowed_prefixes"] if p]
    if "anet_github_repo" in data:
        raw["anet_github_repo"] = str(data["anet_github_repo"]).strip()
    if "github_token" in data and str(data["github_token"]).strip():
        raw["github_token"] = str(data["github_token"]).strip()
    elif "github_token" in data:
        raw["github_token"] = None
    if "github_api_timeout_sec" in data:
        raw["github_api_timeout_sec"] = int(data["github_api_timeout_sec"])
    if "github_releases_cache_sec" in data:
        raw["github_releases_cache_sec"] = int(data["github_releases_cache_sec"])
    if "anet_client_version_file" in data:
        raw["anet_client_version_file"] = str(data["anet_client_version_file"]).strip()
    if "anet_server_install_dir" in data:
        raw["anet_server_install_dir"] = str(data["anet_server_install_dir"]).strip().rstrip("/")
    if "updates_apply_enabled" in data:
        raw["updates_apply_enabled"] = _as_bool(data["updates_apply_enabled"])
    if "anet_client_install_dir" in data:
        raw["anet_client_install_dir"] = str(data["anet_client_install_dir"]).strip().rstrip("/")
    if "anet_client_binary_name" in data:
        raw["anet_client_binary_name"] = str(data["anet_client_binary_name"]).strip()
    if "anet_server_binary_name" in data:
        raw["anet_server_binary_name"] = str(data["anet_server_binary_name"]).strip()
    if "anet_server_bootstrap_enabled" in data:
        raw["anet_server_bootstrap_enabled"] = _as_bool(data["anet_server_bootstrap_enabled"])
    if "anet_bootstrap_credentials_enabled" in data:
        raw["anet_bootstrap_credentials_enabled"] = _as_bool(data["anet_bootstrap_credentials_enabled"])
    if "anet_server_bootstrap_host_allowlist" in data and data["anet_server_bootstrap_host_allowlist"] is not None:
        raw["anet_server_bootstrap_host_allowlist"] = [
            str(x).strip() for x in data["anet_server_bootstrap_host_allowlist"] if x and str(x).strip()
        ]
    if "anet_server_bootstrap_server_toml_template" in data:
        raw["anet_server_bootstrap_server_toml_template"] = str(
            data["anet_server_bootstrap_server_toml_template"]
        ).strip()
    if "anet_server_bootstrap_unit_template" in data:
        raw["anet_server_bootstrap_unit_template"] = str(data["anet_server_bootstrap_unit_template"]).strip()
    if "anet_server_bootstrap_server_toml_name" in data:
        raw["anet_server_bootstrap_server_toml_name"] = str(data["anet_server_bootstrap_server_toml_name"]).strip()
    if "anet_server_configure_enabled" in data:
        raw["anet_server_configure_enabled"] = _as_bool(data["anet_server_configure_enabled"])
    if "anet_server_config_db" in data and str(data["anet_server_config_db"]).strip():
        raw["anet_server_config_db"] = str(data["anet_server_config_db"]).strip()
    elif "anet_server_config_db" in data:
        raw["anet_server_config_db"] = ""
    if "github_download_timeout_sec" in data:
        raw["github_download_timeout_sec"] = int(data["github_download_timeout_sec"])
    if "updates_linux_arch_override" in data:
        raw["updates_linux_arch_override"] = str(data["updates_linux_arch_override"]).strip()
    if "anet_server_version_file" in data:
        raw["anet_server_version_file"] = str(data["anet_server_version_file"]).strip()
    if "api_host" in data:
        raw["api_host"] = str(data["api_host"]).strip()
    if "api_port" in data:
        raw["api_port"] = int(data["api_port"])

    if "anet_server_version_file" not in os.environ and "anet_server_version_file" not in data:
        raw["anet_server_version_file"] = str(Path(raw["anet_server_install_dir"]) / "anet.tag")

    if "ANET_STATE_FILE" not in os.environ:
        if "state_persistence_path" in data:
            raw["state_persistence_path"] = str(data["state_persistence_path"]).strip()
        else:
            raw["state_persistence_path"] = str(config_path.parent / "anet-switcher-state.json")
    if "ANET_STATE_HISTORY_MAX" not in os.environ and "state_switch_history_max" in data:
        raw["state_switch_history_max"] = int(data["state_switch_history_max"])
    if "client_stats_file" in data:
        raw["client_stats_file"] = str(data["client_stats_file"]).strip()
    if "client_stats_network_iface" in data:
        raw["client_stats_network_iface"] = str(data["client_stats_network_iface"]).strip()
    if "client_stats_speed_min_interval_sec" in data:
        raw["client_stats_speed_min_interval_sec"] = int(data["client_stats_speed_min_interval_sec"])
    if "speed_include_server_tcp_rtt" in data:
        raw["speed_include_server_tcp_rtt"] = _as_bool(data["speed_include_server_tcp_rtt"])
    if "speed_tcp_connect_timeout_sec" in data:
        raw["speed_tcp_connect_timeout_sec"] = float(data["speed_tcp_connect_timeout_sec"])
    if "api_auth_enabled" in data:
        raw["api_auth_enabled"] = _as_bool(data["api_auth_enabled"])
    if "api_bearer_token" in data and str(data["api_bearer_token"]).strip():
        raw["api_bearer_token"] = str(data["api_bearer_token"]).strip()
    elif "api_bearer_token" in data:
        raw["api_bearer_token"] = ""
    if "api_basic_user" in data:
        raw["api_basic_user"] = str(data["api_basic_user"]).strip()
    if "api_basic_password" in data:
        raw["api_basic_password"] = str(data["api_basic_password"])
    if "api_auth_public_extra_paths" in data and data["api_auth_public_extra_paths"] is not None:
        raw["api_auth_public_extra_paths"] = [
            str(p).strip() for p in data["api_auth_public_extra_paths"] if p and str(p).strip()
        ]
    if "observability_bandwidth_probe_enabled" in data:
        raw["observability_bandwidth_probe_enabled"] = _as_bool(data["observability_bandwidth_probe_enabled"])
    if "observability_bandwidth_probe_megabytes" in data:
        raw["observability_bandwidth_probe_megabytes"] = int(data["observability_bandwidth_probe_megabytes"])
    if "observability_bandwidth_ssh_timeout_sec" in data:
        raw["observability_bandwidth_ssh_timeout_sec"] = float(data["observability_bandwidth_ssh_timeout_sec"])
    if "api_post_rate_limit_per_minute" in data:
        raw["api_post_rate_limit_per_minute"] = int(data["api_post_rate_limit_per_minute"])
    if "api_post_rate_limit_dangerous_per_minute" in data:
        raw["api_post_rate_limit_dangerous_per_minute"] = int(data["api_post_rate_limit_dangerous_per_minute"])
    if "api_post_rate_limit_by_token" in data:
        raw["api_post_rate_limit_by_token"] = _as_bool(data["api_post_rate_limit_by_token"])
    if "api_dangerous_post_confirm" in data:
        raw["api_dangerous_post_confirm"] = _as_bool(data["api_dangerous_post_confirm"])
    if "api_trust_x_forwarded_for" in data:
        raw["api_trust_x_forwarded_for"] = _as_bool(data["api_trust_x_forwarded_for"])
    if "failover_policy" in data and str(data["failover_policy"]).strip():
        raw["failover_policy"] = str(data["failover_policy"]).strip().lower()
    if "event_webhook_urls" in data and data["event_webhook_urls"] is not None:
        raw["event_webhook_urls"] = [str(u).strip() for u in data["event_webhook_urls"] if u and str(u).strip()]
    if "event_webhook_timeout_sec" in data:
        raw["event_webhook_timeout_sec"] = float(data["event_webhook_timeout_sec"])
    if "event_history_max" in data:
        raw["event_history_max"] = int(data["event_history_max"])
    if "ANET_EVENT_PERSIST_PATH" in os.environ:
        raw["event_persist_path"] = os.environ["ANET_EVENT_PERSIST_PATH"].strip()
    elif "event_persist_path" in data:
        raw["event_persist_path"] = str(data["event_persist_path"]).strip()
    if "ANET_EVENT_PERSIST_MAX" not in os.environ and "event_persist_max" in data:
        raw["event_persist_max"] = int(data["event_persist_max"])
    if "double_vpn_enabled" in data:
        raw["double_vpn_enabled"] = _as_bool(data["double_vpn_enabled"])
    if "double_vpn_provider" in data and str(data["double_vpn_provider"]).strip():
        raw["double_vpn_provider"] = str(data["double_vpn_provider"]).strip().lower()
    if "double_vpn_iface" in data and str(data["double_vpn_iface"]).strip():
        raw["double_vpn_iface"] = str(data["double_vpn_iface"]).strip()
    if "double_vpn_listen_port" in data:
        raw["double_vpn_listen_port"] = int(data["double_vpn_listen_port"])
    if "double_vpn_address" in data and str(data["double_vpn_address"]).strip():
        raw["double_vpn_address"] = str(data["double_vpn_address"]).strip()
    if "double_vpn_endpoint" in data:
        raw["double_vpn_endpoint"] = str(data["double_vpn_endpoint"]).strip()
    if "double_vpn_endpoint_public" in data:
        raw["double_vpn_endpoint_public"] = str(data["double_vpn_endpoint_public"]).strip()
    if "double_vpn_dns" in data:
        raw["double_vpn_dns"] = str(data["double_vpn_dns"]).strip()
    if not (raw.get("double_vpn_dns") or "").strip():
        raw["double_vpn_dns"] = "1.1.1.1,8.8.8.8"
    if "double_vpn_anet_iface" in data:
        raw["double_vpn_anet_iface"] = str(data["double_vpn_anet_iface"]).strip()
    if "double_vpn_lan_iface" in data:
        raw["double_vpn_lan_iface"] = str(data["double_vpn_lan_iface"]).strip()
    if "double_vpn_fwmark" in data:
        raw["double_vpn_fwmark"] = int(data["double_vpn_fwmark"])
    if "double_vpn_host_on_wan" in data:
        raw["double_vpn_host_on_wan"] = _as_bool(data["double_vpn_host_on_wan"])
    if "double_vpn_anet_table" in data:
        raw["double_vpn_anet_table"] = int(data["double_vpn_anet_table"])
    if "double_vpn_alt_ports" in data:
        if data["double_vpn_alt_ports"] is None:
            raw["double_vpn_alt_ports"] = ""
        elif isinstance(data["double_vpn_alt_ports"], (list, tuple)):
            raw["double_vpn_alt_ports"] = ",".join(
                str(p).strip() for p in data["double_vpn_alt_ports"] if str(p).strip()
            )
        else:
            raw["double_vpn_alt_ports"] = str(data["double_vpn_alt_ports"]).strip()
    if "double_vpn_db" in data:
        raw["double_vpn_db"] = str(data["double_vpn_db"]).strip()
    if "double_vpn_data_dir" in data:
        raw["double_vpn_data_dir"] = str(data["double_vpn_data_dir"]).strip()
    if "double_vpn_autostart" in data:
        raw["double_vpn_autostart"] = _as_bool(data["double_vpn_autostart"])
    if "docker_lan_routes" in data:
        raw["docker_lan_routes"] = _as_bool(data["docker_lan_routes"])
    if "docker_lan_cidrs" in data:
        if data["docker_lan_cidrs"] is None:
            raw["docker_lan_cidrs"] = ""
        elif isinstance(data["docker_lan_cidrs"], (list, tuple)):
            raw["docker_lan_cidrs"] = ",".join(
                str(p).strip() for p in data["docker_lan_cidrs"] if str(p).strip()
            )
        else:
            raw["docker_lan_cidrs"] = str(data["docker_lan_cidrs"]).strip()

    # Нормализация failover_policy
    fp = (raw.get("failover_policy") or "egress_first").strip().lower()
    if fp not in ("egress_first", "switcher_full", "client_native"):
        fp = "egress_first"
    raw["failover_policy"] = fp

    evi = str(raw.get("egress_via_iface") or "").strip()
    if evi.lower() in ("0", "off", "false", "no", "-"):
        evi = ""
    raw["egress_via_iface"] = evi

    pvi = str(raw.get("probe_via_iface") or "").strip()
    if pvi.lower() in ("0", "off", "false", "no", "-"):
        pvi = ""
    raw["probe_via_iface"] = pvi

    cr = (raw.get("client_runtime") or "systemd").strip().lower()
    if cr not in ("systemd", "process"):
        cr = "systemd"
    raw["client_runtime"] = cr

    sr = (raw.get("server_runtime") or "systemd").strip().lower()
    if sr not in ("systemd", "docker"):
        sr = "systemd"
    raw["server_runtime"] = sr

    if not (raw.get("anet_server_compose_dir") or "").strip():
        raw["anet_server_compose_dir"] = str(Path(raw.get("anet_server_install_dir") or "/root/server") / "compose")

    if not (raw.get("anet_server_config_db") or "").strip():
        sp = (raw.get("state_persistence_path") or "").strip()
        if sp:
            raw["anet_server_config_db"] = str(Path(sp).parent / "anet-server-config.sqlite")

    # event_persist_path: default рядом со state / switcher.toml; явный "" — выкл.
    if "ANET_EVENT_PERSIST_PATH" not in os.environ and "event_persist_path" not in data:
        sp = (raw.get("state_persistence_path") or "").strip()
        if sp:
            raw["event_persist_path"] = str(Path(sp).parent / "anet-switcher-events.sqlite")
        else:
            raw["event_persist_path"] = str(config_path.parent / "anet-switcher-events.sqlite")
    try:
        raw["event_persist_max"] = max(0, int(raw.get("event_persist_max") or 0))
    except (TypeError, ValueError):
        raw["event_persist_max"] = 5000

    dvp = (raw.get("double_vpn_provider") or "wireguard").strip().lower()
    if dvp not in ("wireguard", "wg"):
        dvp = "wireguard"
    raw["double_vpn_provider"] = "wireguard"

    if not (raw.get("double_vpn_data_dir") or "").strip():
        sp = (raw.get("state_persistence_path") or "").strip()
        if sp:
            raw["double_vpn_data_dir"] = str(Path(sp).parent / "double-vpn")
        else:
            raw["double_vpn_data_dir"] = "/var/lib/anet-switcher/double-vpn"
    if not (raw.get("double_vpn_db") or "").strip():
        raw["double_vpn_db"] = str(Path(raw["double_vpn_data_dir"]) / "double-vpn.sqlite")

    return raw
