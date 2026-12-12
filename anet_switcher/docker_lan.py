"""LAN return-path внутри Docker bridge.

anet-client ставит 0.0.0.0/1 + 128.0.0.0/1. На хосте LAN on-link и выигрывает у /1.
В контейнере on-link только docker-сеть, поэтому ответы published API/UI на LAN
уходят в TUN. Держим узкий LAN CIDR (из endpoint / docker_lan_cidrs) через underlay gateway.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
from pathlib import Path
from typing import Any

from anet_switcher.double_vpn.routing import _run, resolve_anet_iface, resolve_lan_gateway, resolve_lan_iface

log = logging.getLogger("anet-switcher.docker-lan")

# Fallback, если нет double_vpn_endpoint и docker_lan_cidrs не задан.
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


def _host_from_endpoint(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    # host:port или [v6]:port
    if s.startswith("["):
        m = re.match(r"^\[([^\]]+)\]", s)
        return m.group(1) if m else None
    if "://" in s:
        from urllib.parse import urlparse

        u = urlparse(s if "://" in s else f"//{s}", scheme="")
        return u.hostname
    if s.count(":") == 1:
        return s.rsplit(":", 1)[0].strip() or None
    return s


def cidr_from_double_vpn_endpoint(cfg: dict) -> str | None:
    """Узкий /24 (или префикс сети) из private IPv4 в double_vpn_endpoint."""
    host = _host_from_endpoint(cfg.get("double_vpn_endpoint"))
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if ip.version != 4 or not ip.is_private:
        return None
    # /24 домашнего LAN — достаточно для API/UI; не тащим весь RFC1918 в underlay.
    net = ipaddress.ip_network(f"{ip}/24", strict=False)
    return str(net)


def _parse_cidrs(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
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
    raw = cfg.get("docker_lan_cidrs")
    if raw is None or raw == "":
        hint = cidr_from_double_vpn_endpoint(cfg)
        if hint:
            return [hint]
        return list(DEFAULT_LAN_CIDRS)
    return _parse_cidrs(raw)


def suggested_lan_exclude_prefixes(cfg: dict) -> list[str]:
    """
    Префиксы для exclude_route_for / merge apply-client.
    Узкий LAN из endpoint, иначе docker_lan_cidrs (уже с auto-hint).
    """
    hint = cidr_from_double_vpn_endpoint(cfg)
    if hint:
        return [hint]
    if docker_lan_enabled(cfg) or cfg.get("docker_lan_cidrs"):
        return list(docker_lan_cidrs(cfg))
    return []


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


def _route_line_ok(route_show: str, iface: str, gw: str | None, anet: str | None = None) -> bool:
    text = route_show or ""
    if anet and anet in text and f"dev {anet}" in text:
        return False
    if iface not in text:
        return False
    if gw and f"via {gw}" not in text and "via " in text:
        return False
    return "via " in text or f"dev {iface}" in text


def anet_fulltunnel_present(cfg: dict | None = None) -> bool:
    """Есть ли ANet half-routes 0.0.0.0/1 или 128.0.0.0/1 на main."""
    anet = resolve_anet_iface(cfg or {})
    _c, out, _e = _run(["ip", "-4", "route", "show", "table", "main"])
    for line in (out or "").splitlines():
        if f"dev {anet}" not in line:
            continue
        dest = line.split()[0] if line.split() else ""
        if dest in ("0.0.0.0/1", "128.0.0.0/1"):
            return True
    return False


def docker_lan_status(cfg: dict) -> dict[str, Any]:
    enabled = docker_lan_enabled(cfg)
    iface = resolve_lan_iface(cfg)
    anet = resolve_anet_iface(cfg)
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
            if not _route_line_ok(out or "", iface, gw, anet=anet):
                missing.append(cidr)
    tunnel = anet_fulltunnel_present(cfg) if enabled else False
    needs = bool(enabled and missing)
    ok = (not enabled) or (bool(gw) and not missing)
    reason = None
    if enabled and not gw:
        reason = "no_underlay_gateway"
        ok = False
        needs = True
    elif needs:
        reason = "lan_via_tun"
    # После появления /1 без LAN-маршрутов — обязательно heal.
    if enabled and tunnel and missing:
        needs = True
        reason = reason or "lan_via_tun_after_fulltunnel"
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
        "anet_fulltunnel": tunnel,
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


def parse_exclude_route_for(text: str) -> list[str]:
    """Вытащить элементы exclude_route_for = [...] из текста client.toml."""
    m = re.search(
        r"(?m)^\s*exclude_route_for\s*=\s*\[(.*?)\]",
        text or "",
        re.DOTALL,
    )
    if not m:
        return []
    inner = m.group(1)
    return [x for x in re.findall(r'["\']([^"\']+)["\']', inner) if x.strip()]


def merge_exclude_route_for(text: str, prefixes: list[str]) -> tuple[str, list[str]]:
    """
    Дописать private/LAN префиксы в exclude_route_for, не дублируя.
    Возвращает (новый_текст, список_добавленных).
    """
    want = [p.strip() for p in prefixes if p and str(p).strip()]
    if not want:
        return text or "", []
    existing = parse_exclude_route_for(text or "")
    existing_norm = set(existing)
    added: list[str] = []
    for p in want:
        if p not in existing_norm:
            added.append(p)
            existing_norm.add(p)
    if not added:
        return text or "", []
    merged = existing + added
    rendered = "[" + ", ".join(f'"{p}"' for p in merged) + "]"
    if re.search(r"(?m)^\s*exclude_route_for\s*=", text or ""):
        new_text = re.sub(
            r"(?m)^\s*exclude_route_for\s*=\s*\[.*?\]",
            f"exclude_route_for = {rendered}",
            text or "",
            count=1,
            flags=re.DOTALL,
        )
        return new_text, added
    # Нет ключа — вставить в [main] после tun_name / в конец main.
    m_main = re.search(r"(?m)^\[main\]\s*$", text or "")
    line = f"exclude_route_for = {rendered}\n"
    if m_main:
        rest_start = m_main.end()
        m_next = re.search(r"(?m)^\[", (text or "")[rest_start:])
        at = rest_start + m_next.start() if m_next else len(text or "")
        return (text or "")[:at] + ("\n" if at and not (text or "")[:at].endswith("\n") else "") + line + (text or "")[
            at:
        ], added
    body = text or ""
    if body and not body.endswith("\n"):
        body += "\n"
    return body + f"[main]\n{line}", added
