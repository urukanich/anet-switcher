# -*- coding: utf-8 -*-
"""
Плейсхолдеры и минимальный server.toml в формате upstream ANet (anet-server).

Источник схемы: https://github.com/ZeroTworu/anet/blob/master/anet-server/src/config.rs
(секции [network], [server], [crypto], [authentication], [stealth]; [quic_transport] опущен — дефолты в бинарнике).
"""
from __future__ import annotations

import re
from typing import Any

ANET_UPSTREAM_CONFIG_REF = (
    "https://github.com/ZeroTworu/anet/blob/master/anet-server/src/config.rs"
)


def default_server_toml_template() -> str:
    """
    Минимальный server.toml под текущий десериализатор anet-server.
    Пути в [crypto] — подставляются из {install_dir}; перед запуском замените ключи/сертификаты или overrides.
    """
    return (
        "# Сгенерировано anet-switcher (bootstrap). Схема: "
        + ANET_UPSTREAM_CONFIG_REF
        + "\n"
        + """# Параметр API anet_listen = UDP/QUIC bind (в TOML: server.quic_bind_to).

[network]
mask = "{network_mask}"
net = "{network_net}"
gateway = "{network_gateway}"
self_ip = "{network_self_ip}"
if_name = "{network_if_name}"
mtu = {network_mtu}

[server]
quic_bind_to = "{quic_bind_to}"
ssh_bind_to = "{ssh_bind_to}"
vnc_bind_to = "{vnc_bind_to}"
ssh_host_key = "{ssh_host_key}"

[crypto]
quic_cert = "{quic_cert}"
quic_key = "{quic_key}"
server_signing_key = "{server_signing_key}"

[authentication]
allowed_clients = []
auth_servers = []
auth_server_token = "{auth_server_token}"

[stealth]
min_jitter_ns = 0
max_jitter_ns = 0
padding_step = 0
"""
    )


def build_server_toml_placeholder_map(
    cfg: dict,
    host: str,
    overrides: dict[str, Any] | None,
) -> dict[str, str]:
    """
    Плейсхолдеры для шаблонов server.toml (bootstrap, SQLite configure).
    overrides: из JSON привязки или {{\"anet_listen\": \"...\"}} — задаёт quic_bind_to, если нет quic_bind_to.
    Доп. ключи overrides: quic_bind_to, ssh_bind_to, vnc_bind_to, ssh_host_key, install_dir,
    network_*, quic_cert, quic_key, server_signing_key, auth_server_token,
    плюс вложенный \"placeholders\": {{\"имя\": \"значение\"}}.
    """
    o = dict(overrides or {})

    install_dir = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    if isinstance(o.get("install_dir"), str) and o["install_dir"].strip():
        install_dir = o["install_dir"].strip().rstrip("/")

    bin_name = (cfg.get("anet_server_binary_name") or "anet-server").strip()
    svc = (cfg.get("anet_server_service_name") or "anet-server").strip()
    toml_name = (cfg.get("anet_server_bootstrap_server_toml_name") or "server.toml").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", toml_name):
        toml_name = "server.toml"
    remote_toml = f"{install_dir.rstrip('/')}/{toml_name}"

    quic_bind_to = "0.0.0.0:8443"
    if isinstance(o.get("quic_bind_to"), str) and o["quic_bind_to"].strip():
        quic_bind_to = o["quic_bind_to"].strip()
    elif isinstance(o.get("anet_listen"), str) and o["anet_listen"].strip():
        quic_bind_to = o["anet_listen"].strip()

    ssh_bind_to = "0.0.0.0:822"
    if isinstance(o.get("ssh_bind_to"), str) and o["ssh_bind_to"].strip():
        ssh_bind_to = o["ssh_bind_to"].strip()

    vnc_bind_to = "0.0.0.0:5900"
    if isinstance(o.get("vnc_bind_to"), str) and o["vnc_bind_to"].strip():
        vnc_bind_to = o["vnc_bind_to"].strip()

    ssh_host_key = "/etc/ssh/ssh_host_rsa_key"
    if isinstance(o.get("ssh_host_key"), str) and o["ssh_host_key"].strip():
        ssh_host_key = o["ssh_host_key"].strip()

    def _p(key: str, default: str) -> str:
        v = o.get(key)
        return str(v).strip() if isinstance(v, str) and str(v).strip() else default

    network_mask = _p("network_mask", "255.255.255.0")
    network_net = _p("network_net", "10.0.0.0")
    network_gateway = _p("network_gateway", "10.0.0.1")
    network_self_ip = _p("network_self_ip", "10.0.0.2")
    network_if_name = _p("network_if_name", "anet-server")
    network_mtu = _p("network_mtu", "1400")

    quic_cert = _p("quic_cert", f"{install_dir}/quic.cert")
    quic_key = _p("quic_key", f"{install_dir}/quic.key")
    server_signing_key = _p("server_signing_key", f"{install_dir}/server_signing.key")
    auth_server_token = _p("auth_server_token", "CHANGE_ME")

    m: dict[str, str] = {
        "ssh_host": host,
        "anet_listen": quic_bind_to,
        "quic_bind_to": quic_bind_to,
        "ssh_bind_to": ssh_bind_to,
        "vnc_bind_to": vnc_bind_to,
        "ssh_host_key": ssh_host_key,
        "install_dir": install_dir,
        "binary_name": bin_name,
        "service_name": svc,
        "server_toml_remote_path": remote_toml,
        "network_mask": network_mask,
        "network_net": network_net,
        "network_gateway": network_gateway,
        "network_self_ip": network_self_ip,
        "network_if_name": network_if_name,
        "network_mtu": network_mtu,
        "quic_cert": quic_cert,
        "quic_key": quic_key,
        "server_signing_key": server_signing_key,
        "auth_server_token": auth_server_token,
    }
    ph = o.get("placeholders")
    if isinstance(ph, dict):
        for k, v in ph.items():
            if isinstance(k, str) and k.isidentifier() and isinstance(v, str):
                m[k] = v
    m.setdefault("quic_cert_pem", "")
    m.setdefault("quic_key_pem", "")
    m.setdefault("allowed_clients_toml", "[]")
    return m
