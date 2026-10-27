# -*- coding: utf-8 -*-
"""
Ориентир для client.toml под upstream ANet (anet-client-core).

Схема: https://github.com/ZeroTworu/anet/blob/master/anet-client-core/src/config.rs
Актуальный клиент требует непустой [[servers]] с dsn (quic://host:port и т.д.).
Legacy [main] address оставляем для старых бинарников / двойной записи свитчером.
"""
from __future__ import annotations

ANET_UPSTREAM_CLIENT_TOML_REF = (
    "https://github.com/ZeroTworu/anet/blob/master/anet-client-core/src/config.rs"
)


def build_greenfield_client_toml(
    address: str,
    private_key_b64: str,
    server_pub_key_b64: str,
    tun_name: str = "anet-client",
) -> str:
    """
    client.toml в духе contrib/config/client.toml: [[servers]] + dsn, плюс legacy address.
    """
    addr = (address or "").strip()
    dsn = addr if "://" in addr else f"quic://{addr}"
    # host:port для legacy address (без зависимости от checker)
    if "://" in addr:
        from urllib.parse import urlparse

        u = urlparse(addr)
        if u.hostname:
            host = u.hostname
            port = u.port or 8443
            legacy = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        else:
            legacy = addr
    else:
        legacy = addr
    return (
        "# Сгенерировано anet-switcher (bootstrap). Схема: "
        + ANET_UPSTREAM_CLIENT_TOML_REF
        + "\n\n"
        + f"""[main]
# Legacy: старые anet-client читают address; новые (>= с [[servers]]) игнорируют поле.
address = "{legacy}"
tun_name = "{tun_name}"
manual_routing = false
route_for = []
exclude_route_for = []
dns_server_list = ["1.1.1.1", "8.8.8.8"]

[[servers]]
name = "primary"
dsn = "{dsn}"
timeout_secs = 10

[keys]
private_key = "{private_key_b64}"
server_pub_key = "{server_pub_key_b64}"

[stats]
enabled = true
interval_minutes = 1

[stealth]
padding_step = 64
min_jitter_ns = 1000000
max_jitter_ns = 5000000

[quic_transport]
algorithm = "bbr"
expected_rtt_ms = 80
bandwidth_down_mbps = 50
bandwidth_up_mbps = 30
enable_gso = true
idle_timeout_seconds = 21600
max_mtu = 1500
"""
    )


def default_client_toml_greenfield() -> str:
    """Минимальный каркас client.toml (секции как в CoreConfig), без секретов — только заготовка."""
    return (
        "# Пайплайн «с нуля»: заполните [[servers]].dsn и [keys]; схема: "
        + ANET_UPSTREAM_CLIENT_TOML_REF
        + "\n\n"
        + """[main]
# Legacy (опционально): address = "YOUR_SERVER_HOST:8443"
tun_name = "anet-client"
manual_routing = false

[[servers]]
name = "primary"
dsn = "quic://YOUR_SERVER_HOST:8443"
timeout_secs = 10

[keys]
private_key = "BASE64_PRIVATE_KEY"
server_pub_key = "BASE64_SERVER_PUBLIC_KEY"

[stats]
enabled = false
interval_minutes = 1

[stealth]
min_jitter_ns = 0
max_jitter_ns = 0
padding_step = 0
"""
    )
