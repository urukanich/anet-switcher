"""LAN return-path внутри Docker bridge.

anet-client ставит 0.0.0.0/1 + 128.0.0.0/1. На хосте LAN on-link и выигрывает у /1.
В контейнере on-link только docker-сеть, поэтому ответы published API/UI на LAN
уходят в TUN. Держим RFC1918 (или docker_lan_cidrs) через underlay gateway.
"""

from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
from typing import Any

from anet_switcher.double_vpn.routing import _run, resolve_lan_gateway, resolve_lan_iface

log = logging.getLogger("anet-switcher.docker-lan")

DEFAULT_LAN_CIDRS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def running_in_docker() -> bool:
    if os.environ.get("ANET_IN_DOCKER", "").lower() in ("1", "true", "yes"):
        return True
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def docker_lan_enabled(cfg: dict) -> bool:
    raw = cfg.get("docker_lan_routes", True)
    if isinstance(raw, str) and raw.strip().lower() in ("0", "off", "false", "no", "-"):
        return False
    if raw is False:
        return False
    return running_in_docker()


def _parse_cidrs(raw: Any) -> list[str]:
    if raw is None or raw == "":
        parts = list(DEFAULT_LAN_CIDRS)
    elif isinstance(raw, (list, tuple)):
        parts = [str(x).strip() for x in raw if str(x).strip()]
    else:
        parts = [p.strip() for p in str(raw).replace(";", ",").split(",") if p.strip()]
    out: list[str] = []
    for part in parts:
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            log.warning("docker_lan_cidrs: skip invalid %s", part)
            continue
        if net.version != 4:
            continue
        cidr = str(net)
        if cidr not in out:
            out.append(cidr)
    return out


def docker_lan_cidrs(cfg: dict) -> list[str]:
    return _parse_cidrs(cfg.get("docker_lan_cidrs"))


def _onlink_networks(iface: str) -> list[ipaddress.IPv4Network]:
    _code, out, _err = _run(["ip", "-4", "route", "show", "dev", iface, "scope", "link"])
    nets: list[ipaddress.IPv4Network] = []
    for line in (out or "").splitlines():
        parts = line.split()
        if not parts or parts[0] == "default":
            continue
        try:
            net = ipaddress.ip_network(parts[0], strict=False)
        except ValueError:
            continue
        if isinstance(net, ipaddress.IPv4Network):
            nets.append(net)
    return nets


def _covered_by_onlink(cidr: str, onlink: list[ipaddress.IPv4Network]) -> bool:
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False
    if not isinstance(net, ipaddress.IPv4Network):
        return False
    return any(net.subnet_of(existing) for existing in onlink)


def _route_line_ok(route_show: str, iface: str, gw: str | None) -> bool:
    text = route_show or ""
    if iface not in text:
        return False
    if gw and f"via {gw}" not in text and "via " in text:
        return False
    return "via " in text or f"dev {iface}" in text


def docker_lan_status(cfg: dict) -> dict[str, Any]:
    enabled = docker_lan_enabled(cfg)
    iface = resolve_lan_iface(cfg)
    gw = resolve_lan_gateway(cfg) if enabled else None
    cidrs = docker_lan_cidrs(cfg) if enabled else []
    onlink = _onlink_networks(iface) if enabled else []
    missing: list[str] = []
    routes: dict[str, str] = {}
    if enabled:
        for cidr in cidrs:
            if _covered_by_onlink(cidr, onlink):
                continue
            _c, out, _e = _run(["ip", "-4", "route", "show", cidr])
            routes[cidr] = (out or "").strip()
            if not _route_line_ok(out or "", iface, gw):
                missing.append(cidr)
    needs = bool(enabled and missing)
    ok = (not enabled) or (bool(gw) and not missing)
    reason = None
    if enabled and not gw:
        reason = "no_underlay_gateway"
        ok = False
        needs = True
    elif needs:
        reason = "lan_via_tun"
    return {
        "enabled": enabled,
        "ok": ok,
        "needs_reapply": needs or (enabled and not ok),
        "reason": reason,
        "iface": iface,
        "gateway": gw,
        "cidrs": cidrs,
        "missing": missing,
        "routes": routes,
        "in_docker": running_in_docker(),
    }


def apply_docker_lan_routes(cfg: dict) -> dict[str, Any]:
    if not docker_lan_enabled(cfg):
        return {"ok": True, "skipped": True, "reason": "not_docker_or_disabled"}
    iface = resolve_lan_iface(cfg)
    gw = resolve_lan_gateway(cfg)
    if not gw:
        return {"ok": False, "error": "no underlay gateway", "iface": iface}
    onlink = _onlink_networks(iface)
    steps: list[dict[str, Any]] = []
    for cidr in docker_lan_cidrs(cfg):
        if _covered_by_onlink(cidr, onlink):
            steps.append({"step": f"skip_onlink {cidr}", "ok": True})
            continue
        code, out, err = _run(["ip", "route", "replace", cidr, "via", gw, "dev", iface])
        steps.append({"step": f"route {cidr}", "ok": code == 0, "stderr": err, "stdout": out})
    st = docker_lan_status(cfg)
    ok = all(s.get("ok", True) for s in steps) and bool(st.get("ok"))
    if ok:
        log.info("docker LAN routes via %s dev %s: %s", gw, iface, ",".join(docker_lan_cidrs(cfg)))
    return {"ok": ok, "iface": iface, "gateway": gw, "steps": steps, "status": st}


def maybe_reapply_docker_lan_routes(cfg: dict) -> dict[str, Any] | None:
    if not docker_lan_enabled(cfg):
        return {"ok": True, "skipped": True, "reason": "not_docker_or_disabled"}
    st = docker_lan_status(cfg)
    if st.get("needs_reapply") or not st.get("ok"):
        out = apply_docker_lan_routes(cfg)
        out["reapplied"] = True
        out["before"] = st
        return out
    return {"ok": True, "skipped": True, "status": st}
