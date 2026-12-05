"""Оркестрация Double VPN + feature gate."""

from __future__ import annotations

import io
import logging
from typing import Any

from anet_switcher.double_vpn.providers.base import DoubleVpnProvider
from anet_switcher.double_vpn.providers.wireguard import WireGuardProvider

log = logging.getLogger("anet-switcher.double-vpn")


def enabled(cfg: dict) -> bool:
    return bool(cfg.get("double_vpn_enabled"))


def get_provider(cfg: dict) -> DoubleVpnProvider:
    name = (cfg.get("double_vpn_provider") or "wireguard").strip().lower()
    if name in ("wireguard", "wg"):
        return WireGuardProvider()
    raise ValueError(f"неизвестный double_vpn_provider: {name!r} (v1: wireguard)")


def require_enabled(cfg: dict) -> dict[str, Any] | None:
    """None если ок; иначе dict для JSONResponse 403."""
    if enabled(cfg):
        return None
    return {
        "ok": False,
        "error": "double_vpn_enabled=false — включите в switcher.toml / ANET_DOUBLE_VPN",
        "error_code": "double_vpn_disabled",
    }


def status(cfg: dict) -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    try:
        return get_provider(cfg).status(cfg)
    except Exception as e:
        log.exception("double_vpn status: %s", e)
        return {"ok": False, "error": str(e)}


def start(cfg: dict) -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    return get_provider(cfg).start(cfg)


def stop(cfg: dict) -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    return get_provider(cfg).stop(cfg)


def list_peers(cfg: dict) -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    st = get_provider(cfg).status(cfg)
    return {"ok": True, "peers": st.get("peers") or []}


def create_peer(cfg: dict, name: str, address: str | None = None) -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    return get_provider(cfg).create_peer(cfg, name, address)


def delete_peer(cfg: dict, peer_id: int) -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    return get_provider(cfg).delete_peer(cfg, peer_id)


def peer_config_text(cfg: dict, peer_id: int, endpoint_profile: str = "lan") -> dict[str, Any]:
    gate = require_enabled(cfg)
    if gate:
        return gate
    try:
        from anet_switcher.double_vpn.providers.wireguard import normalize_endpoint_profile, resolve_client_endpoint

        prof = normalize_endpoint_profile(endpoint_profile)
        endpoint, prof = resolve_client_endpoint(cfg, prof)
        text = get_provider(cfg).render_client_config(cfg, peer_id, endpoint_profile=prof)
        return {
            "ok": True,
            "config": text,
            "content_type": "text/plain",
            "endpoint": endpoint,
            "endpoint_profile": prof,
        }
    except ValueError as e:
        return {"ok": False, "error": str(e)}


def peer_config_qr_png(cfg: dict, peer_id: int, endpoint_profile: str = "lan") -> dict[str, Any]:
    """PNG bytes в ключе png; или error."""
    conf = peer_config_text(cfg, peer_id, endpoint_profile=endpoint_profile)
    if not conf.get("ok"):
        return conf
    text = conf["config"]
    try:
        import qrcode

        img = qrcode.make(text)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return {
            "ok": True,
            "png": buf.getvalue(),
            "endpoint": conf.get("endpoint"),
            "endpoint_profile": conf.get("endpoint_profile"),
        }
    except Exception as e:
        log.warning("qrcode: %s", e)
        return {"ok": False, "error": f"не удалось построить QR (нужен пакет qrcode): {e}"}


def maybe_autostart(cfg: dict) -> None:
    """Вызвать из lifespan при ANET_DOUBLE_VPN_AUTOSTART / double_vpn_autostart."""
    if not enabled(cfg):
        return
    if not cfg.get("double_vpn_autostart"):
        return
    try:
        out = start(cfg)
        if out.get("ok"):
            log.info("double_vpn autostart ok iface=%s", out.get("iface"))
        else:
            log.warning("double_vpn autostart failed: %s", out.get("error") or out)
    except Exception as e:
        log.warning("double_vpn autostart: %s", e)


def import_wg_quick(
    cfg: dict,
    *,
    conf_text: str | None = None,
    conf_path: str | None = None,
    replace_peers: bool = False,
) -> dict[str, Any]:
    """Импорт из /etc/wireguard/wg0.conf — те же server pubkey / PSK / AllowedIPs → клиенты без смены .conf."""
    gate = require_enabled(cfg)
    if gate:
        return gate
    provider = get_provider(cfg)
    if not isinstance(provider, WireGuardProvider):
        return {"ok": False, "error": "import поддерживается только для wireguard"}
    try:
        return provider.import_wg_quick(
            cfg,
            conf_text=conf_text,
            conf_path=conf_path,
            replace_peers=replace_peers,
        )
    except Exception as e:
        log.exception("double_vpn import: %s", e)
        return {"ok": False, "error": str(e)}
