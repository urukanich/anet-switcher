"""Double VPN: outer access VPN (WireGuard v1) → traffic via ANet."""

from __future__ import annotations

from anet_switcher.double_vpn import service
from anet_switcher.double_vpn.service import get_provider

__all__ = ["get_provider", "service"]
