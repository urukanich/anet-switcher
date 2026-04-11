# -*- coding: utf-8 -*-
"""
Встроенный server.toml для POST /servers/bootstrap (формат как contrib/config/server.toml).
Плейсхолдеры: сеть, bind, PEM QUIC, server_signing_key, allowed_clients_toml, auth_server_token.
"""
from __future__ import annotations

from textwrap import dedent

from anet_server_placeholders import ANET_UPSTREAM_CONFIG_REF


def default_server_toml_bootstrap_template() -> str:
    head = dedent(
        f"""
        # Сгенерировано anet-switcher (bootstrap, крипто + TLS). Схема: {ANET_UPSTREAM_CONFIG_REF}
        # Документация: https://github.com/ZeroTworu/anet/blob/master/contrib/docs/anet.ru.md

        [network]
        net = "{{network_net}}"
        mask = "{{network_mask}}"
        gateway = "{{network_gateway}}"
        self_ip = "{{network_self_ip}}"
        if_name = "{{network_if_name}}"
        mtu = {{network_mtu}}

        [server]
        quic_bind_to = "{{quic_bind_to}}"
        ssh_bind_to = "{{ssh_bind_to}}"
        vnc_bind_to = "{{vnc_bind_to}}"
        ssh_host_key = "{{ssh_host_key}}"

        [authentication]
        allowed_clients = {{allowed_clients_toml}}
        auth_servers = []
        auth_server_token = "{{auth_server_token}}"

        [crypto]
        quic_cert = \"\"\"
        """
    ).strip()
    between_close_open = dedent(
        '''
        """
        quic_key = """
        '''
    ).strip()
    tail = dedent(
        '''
        """
        server_signing_key = "{server_signing_key}"

        [stats]
        enabled = true
        interval_minutes = 1

        [stealth]
        padding_step = 64
        min_jitter_ns = 1000000
        max_jitter_ns = 5000000

        [quic_transport]
        algorithm = "bbr"
        expected_rtt_ms = 60
        bandwidth_down_mbps = 1000
        bandwidth_up_mbps = 1000
        enable_gso = true
        idle_timeout_seconds = 21600
        max_mtu = 1500
        '''
    ).strip()
    return (
        head
        + "\n{quic_cert_pem}\n"
        + between_close_open
        + "\n{quic_key_pem}\n"
        + tail
    )
