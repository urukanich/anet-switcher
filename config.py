# -*- coding: utf-8 -*-
"""Конфигурация ANet Switcher из переменных окружения и/или TOML."""
from __future__ import annotations

import os
from pathlib import Path

def _default_config_path() -> Path:
    """Путь к switcher.toml: env ANET_SWITCHER_CONFIG, иначе текущая папка, иначе папка скрипта, иначе /opt."""
    if os.environ.get("ANET_SWITCHER_CONFIG"):
        return Path(os.environ["ANET_SWITCHER_CONFIG"])
    for candidate in [
        Path.cwd() / "switcher.toml",
        Path(__file__).resolve().parent / "switcher.toml",
        Path("/opt/anet-client/switcher.toml"),
    ]:
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "switcher.toml"  # пусть будет папка скрипта по умолчанию

# Значения по умолчанию (переопределяются из TOML или env)
def load_config() -> dict:
    raw: dict = {
        "client_toml_path": os.environ.get("ANET_CLIENT_TOML", "/opt/anet-client/client.toml"),
        "anet_service_name": os.environ.get("ANET_SERVICE_NAME", "anet-client"),
        "servers": [],  # list of "host:port"
        "check_interval_sec": int(os.environ.get("ANET_SWITCHER_INTERVAL", "60")),
        "egress_check_url": os.environ.get("ANET_EGRESS_URL", "https://api.ipify.org"),
        "egress_check_timeout_sec": int(os.environ.get("ANET_EGRESS_TIMEOUT", "10")),
        "ssh_port": int(os.environ.get("ANET_SSH_PORT", "22")),
        "api_host": os.environ.get("ANET_SWITCHER_API_HOST", "127.0.0.1"),
        "api_port": int(os.environ.get("ANET_SWITCHER_API_PORT", "8765")),
    }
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
    if "servers" in data:
        raw["servers"] = [str(s).strip() for s in data["servers"] if s]
    if "check_interval_sec" in data:
        raw["check_interval_sec"] = int(data["check_interval_sec"])
    if "egress_check_url" in data:
        raw["egress_check_url"] = str(data["egress_check_url"]).strip()
    if "egress_check_timeout_sec" in data:
        raw["egress_check_timeout_sec"] = int(data["egress_check_timeout_sec"])
    if "ssh_port" in data:
        raw["ssh_port"] = int(data["ssh_port"])
    if "api_host" in data:
        raw["api_host"] = str(data["api_host"]).strip()
    if "api_port" in data:
        raw["api_port"] = int(data["api_port"])

    return raw
