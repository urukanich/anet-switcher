"""Smoke: fat-container compose — bridge, не network_mode: host."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_docker_compose_uses_bridge_not_host_network():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    # YAML key (не комментарий «без network_mode: host»)
    assert not any(
        line.lstrip().startswith("network_mode:") and "host" in line and not line.lstrip().startswith("#")
        for line in text.splitlines()
    )
    assert "ports:" in text
    assert "8765" in text
    assert "51820/udp" in text or "${ANET_DOUBLE_VPN_PORT:-51820}" in text
    assert "${ANET_DOUBLE_VPN_PORT:-51820}:${ANET_DOUBLE_VPN_PORT:-51820}/udp" in text
    assert "NET_ADMIN" in text
    assert "/dev/net/tun" in text
