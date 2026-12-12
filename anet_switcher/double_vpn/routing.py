"""ip_forward + NAT с WG subnet на ANet TUN."""

from __future__ import annotations

import ipaddress
import logging
import subprocess
from typing import Any

log = logging.getLogger("anet-switcher.double-vpn.routing")

_COMMENT = "anet-switcher-double-vpn"
_COMMENT_LAN = "anet-switcher-double-vpn-lan"
_COMMENT_ALTPORT = "anet-switcher-double-vpn-altport"


def resolve_anet_iface(cfg: dict) -> str:
    for key in ("double_vpn_anet_iface", "client_stats_network_iface"):
        v = (cfg.get(key) or "").strip()
        if v:
            return v
    return "anet-client"


def resolve_lan_iface(cfg: dict) -> str:
    """Физический/LAN iface для exclude_route_for (мимо ANet): иначе WG→eth0 без SNAT ломается."""
    v = (cfg.get("double_vpn_lan_iface") or "").strip()
    if v:
        return v
    return "eth0"


def resolve_lan_gateway(cfg: dict) -> str | None:
    """IPv4 gateway на LAN iface (dhcp default), даже если default через ANet перекрыт /1."""
    lan = resolve_lan_iface(cfg)
    _code, out, _err = _run(["ip", "-4", "route", "show", "dev", lan])
    for line in (out or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "default" and "via" in parts:
            return parts[parts.index("via") + 1]
    _code, out, _err = _run(["ip", "-4", "route", "show", "default"])
    for line in (out or "").splitlines():
        if f"dev {lan}" in line and "via" in line:
            parts = line.split()
            return parts[parts.index("via") + 1]
    return None


def _fwmark(cfg: dict) -> int:
    try:
        return int(cfg.get("double_vpn_fwmark") or 51820)
    except (TypeError, ValueError):
        return 51820


def _fwmark_rule_present(rules: str, mark: int, table: str) -> bool:
    """ip rule show содержит lookup нашей fwmark-table."""
    s = rules or ""
    needles = (
        f"fwmark {hex(mark)}",
        f"fwmark 0x{mark:x}",
        f"fwmark {mark}",
    )
    low = s.lower()
    for line in s.splitlines():
        ll = line.lower()
        has_mark = any(n.lower() in ll for n in needles) or f"0x{mark:x}" in ll
        if not has_mark:
            continue
        if str(table) in line:
            return True
    has_mark = any(n.lower() in low for n in needles) or f"0x{mark:x}" in low
    return has_mark and str(table) in s


def _parse_wg_fwmark(raw: str) -> int | None:
    """`wg show iface fwmark` → int; off/empty → None; '0' → 0."""
    t = (raw or "").strip().lower()
    if not t or t == "off":
        return None
    try:
        if t.startswith("0x"):
            return int(t, 16)
        return int(t)
    except ValueError:
        return None


def _iface_link_up(iface: str) -> bool:
    _c, out, _ = _run(["ip", "-br", "link", "show", "dev", iface])
    if _c != 0:
        return False
    u = (out or "").upper()
    # WireGuard часто UNKNOWN при UP flags
    return "UP" in u or "UNKNOWN" in u


def wg_endpoint_routing_status(cfg: dict) -> dict[str, Any]:
    """
    Диагностика return-path WG→LAN (fwmark).

    Типичный сбой (LTE/phone1 мёртв, LAN/phone2 жив): mark на wg0 есть, а ip rule / table
    пропали — ответы на публичный endpoint уходят в ANet TUN.
    """
    enabled = bool(cfg.get("double_vpn_enabled"))
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    lan = resolve_lan_iface(cfg)
    anet = resolve_anet_iface(cfg)
    mark = _fwmark(cfg)
    table = str(mark)
    _ce, _, _ = _run(["ip", "link", "show", "dev", wg])
    exists = _ce == 0
    up = exists and _iface_link_up(wg)

    mark_live: int | None = None
    if exists:
        _cm, mo, _ = _run(["wg", "show", wg, "fwmark"])
        mark_live = _parse_wg_fwmark(mo) if _cm == 0 else None
    has_mark = mark_live == mark

    _cr, rules, _ = _run(["ip", "rule", "show"])
    has_rule = _fwmark_rule_present(rules or "", mark, table)

    _ct, table_out, _ = _run(["ip", "-4", "route", "show", "table", table])
    table_s = (table_out or "").strip()
    table_has_default = False
    for line in table_s.splitlines():
        if not line.startswith("default"):
            continue
        if lan in line and anet not in line:
            table_has_default = True
            break

    cv, ov, _ev = _run(["ip", "route", "get", "1.1.1.1", "mark", str(mark)])
    route_get = (ov or "").strip()
    via_lan = cv == 0 and lan in route_get and anet not in route_get

    relevant = enabled and up
    pieces_ok = has_mark and has_rule and table_has_default and via_lan
    ok = (not relevant) or pieces_ok
    needs_reapply = relevant and not pieces_ok

    reason = None
    if needs_reapply:
        missing: list[str] = []
        if not has_mark:
            missing.append("fwmark")
        if not has_rule:
            missing.append("ip_rule")
        if not table_has_default:
            missing.append("table_default")
        if not via_lan:
            missing.append("verify_via_lan")
        reason = "missing:" + ",".join(missing)

    return {
        "enabled": enabled,
        "ok": ok,
        "needs_reapply": needs_reapply,
        "reason": reason,
        "wg_iface": wg,
        "lan_iface": lan,
        "anet_iface": anet,
        "fwmark": mark,
        "fwmark_live": mark_live,
        "has_fwmark": has_mark,
        "has_rule": has_rule,
        "table": table,
        "table_has_default": table_has_default,
        "table_routes": table_s or None,
        "via_lan": via_lan,
        "route_get": route_get or None,
        "iface_up": up,
    }


def apply_wg_endpoint_routing(cfg: dict) -> dict[str, Any]:
    """
    Ответы WireGuard пирам (LTE и т.п.) не должны уходить в ANet TUN.

    anet-client ставит 0.0.0.0/1+128/1 → без fwmark reply на 178.x идёт в VPN и handshake срывается.
    Как у wg-quick: mark на wg0 + отдельная table с default через LAN gateway.
    """
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    lan = resolve_lan_iface(cfg)
    gw = resolve_lan_gateway(cfg)
    mark = _fwmark(cfg)
    table = str(mark)
    steps: list[dict[str, Any]] = []

    c, o, e = _run(["wg", "set", wg, "fwmark", str(mark)])
    steps.append({"step": "wg_fwmark", "ok": c == 0, "stderr": e, "stdout": o, "mark": mark})
    if c != 0:
        return {"ok": False, "error": e or o or "wg set fwmark failed", "steps": steps}

    if gw:
        c, o, e = _run(["ip", "route", "replace", "default", "via", gw, "dev", lan, "table", table])
    else:
        c, o, e = _run(["ip", "route", "replace", "default", "dev", lan, "table", table])
    steps.append({"step": "route_default_table", "ok": c == 0, "stderr": e, "gateway": gw, "lan": lan})

    # LAN connected route in the same table (return to LAN peers / hairpin)
    _c2, lan_routes, _ = _run(["ip", "-4", "route", "show", "dev", lan, "scope", "link"])
    for line in (lan_routes or "").splitlines():
        parts = line.split()
        if not parts or parts[0] == "default":
            continue
        # e.g. 192.168.1.0/24 proto kernel scope link src ...
        dest = parts[0]
        if "/" in dest or dest.replace(".", "").isdigit():
            c3, _, e3 = _run(["ip", "route", "replace", dest, "dev", lan, "table", table])
            steps.append({"step": f"route_link {dest}", "ok": c3 == 0, "stderr": e3})

    _cr, rules, _ = _run(["ip", "rule", "show"])
    if not _fwmark_rule_present(rules or "", mark, table):
        c, o, e = _run(["ip", "rule", "add", "fwmark", str(mark), "lookup", table, "priority", "100"])
        steps.append({"step": "ip_rule_fwmark", "ok": c == 0 or "File exists" in (e or ""), "stderr": e})
    else:
        steps.append({"step": "ip_rule_fwmark", "ok": True, "skipped": True})

    # Optional: WAN UDP alt port → WG listen (carriers often allow 443, drop 64229).
    alt = apply_wg_alt_port_redirect(cfg)
    steps.append({"step": "alt_port_redirect", "ok": alt.get("ok", True), "detail": alt})

    # verify
    probe_ip = "1.1.1.1"
    anet = resolve_anet_iface(cfg)
    cv, ov, ev = _run(["ip", "route", "get", probe_ip, "mark", str(mark)])
    via_lan = lan in (ov or "") and anet not in (ov or "")
    steps.append({"step": "verify_mark_route", "ok": cv == 0 and via_lan, "stdout": ov, "stderr": ev})

    ok = all(s.get("ok", True) for s in steps)
    return {
        "ok": ok,
        "fwmark": mark,
        "table": table,
        "lan_iface": lan,
        "gateway": gw,
        "steps": steps,
        "status": wg_endpoint_routing_status(cfg),
    }


def maybe_reapply_wg_endpoint_routing(cfg: dict) -> dict[str, Any] | None:
    """Если Double VPN up и fwmark→LAN сломан — починить. Иначе None / skipped."""
    if not cfg.get("double_vpn_enabled"):
        return None
    st = wg_endpoint_routing_status(cfg)
    if not st.get("iface_up"):
        return {"ok": True, "skipped": True, "reason": "iface_down", "status": st}
    if st.get("needs_reapply"):
        out = apply_wg_endpoint_routing(cfg)
        out["reapplied"] = True
        out["before"] = st
        return out
    return {"ok": True, "skipped": True, "status": st}


def _listen_port(cfg: dict) -> int:
    try:
        return int(cfg.get("double_vpn_listen_port") or 51820)
    except (TypeError, ValueError):
        return 51820


def _alt_ports(cfg: dict) -> list[int]:
    """Extra UDP ports redirected to WG listen (e.g. 443 for restrictive LTE)."""
    raw = cfg.get("double_vpn_alt_ports")
    if raw is None or raw == "":
        raw = "443"
    if isinstance(raw, int):
        return [raw]
    ports: list[int] = []
    for part in str(raw).replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            p = int(part)
        except ValueError:
            continue
        if 1 <= p <= 65535:
            ports.append(p)
    listen = _listen_port(cfg)
    return [p for p in ports if p != listen]


def apply_wg_alt_port_redirect(cfg: dict) -> dict[str, Any]:
    """iptables DNAT/REDIRECT: UDP alt_port → listen_port (same host, for ASUS WAN forward)."""
    listen = _listen_port(cfg)
    ports = _alt_ports(cfg)
    steps: list[dict[str, Any]] = []
    if not ports:
        return {"ok": True, "skipped": True, "listen": listen, "ports": []}
    for port in ports:
        # idempotent: delete our comment rule then add
        _run(
            [
                "iptables",
                "-t",
                "nat",
                "-D",
                "PREROUTING",
                "-p",
                "udp",
                "--dport",
                str(port),
                "-j",
                "REDIRECT",
                "--to-ports",
                str(listen),
                "-m",
                "comment",
                "--comment",
                _COMMENT_ALTPORT,
            ]
        )
        c, o, e = _run(
            [
                "iptables",
                "-t",
                "nat",
                "-A",
                "PREROUTING",
                "-p",
                "udp",
                "--dport",
                str(port),
                "-j",
                "REDIRECT",
                "--to-ports",
                str(listen),
                "-m",
                "comment",
                "--comment",
                _COMMENT_ALTPORT,
            ]
        )
        steps.append({"step": f"redirect {port}->{listen}", "ok": c == 0, "stderr": e})
    return {"ok": all(s.get("ok") for s in steps), "listen": listen, "ports": ports, "steps": steps}


def remove_wg_alt_port_redirect(cfg: dict) -> dict[str, Any]:
    listen = _listen_port(cfg)
    ports = _alt_ports(cfg)
    steps: list[dict[str, Any]] = []
    for port in ports:
        c, o, e = _run(
            [
                "iptables",
                "-t",
                "nat",
                "-D",
                "PREROUTING",
                "-p",
                "udp",
                "--dport",
                str(port),
                "-j",
                "REDIRECT",
                "--to-ports",
                str(listen),
                "-m",
                "comment",
                "--comment",
                _COMMENT_ALTPORT,
            ]
        )
        steps.append(
            {
                "step": f"del redirect {port}",
                "ok": c == 0 or "No chain" in (e or "") or "does a matching" in (e or ""),
                "stderr": e,
            }
        )
    return {"ok": True, "steps": steps}


def remove_wg_endpoint_routing(cfg: dict) -> dict[str, Any]:
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    mark = _fwmark(cfg)
    table = str(mark)
    steps: list[dict[str, Any]] = []
    alt = remove_wg_alt_port_redirect(cfg)
    steps.append({"step": "alt_port_redirect_remove", "ok": True, "detail": alt})
    for args in (
        ["ip", "rule", "del", "fwmark", str(mark), "lookup", table],
        ["ip", "route", "flush", "table", table],
        ["wg", "set", wg, "fwmark", "0"],
    ):
        c, o, e = _run(args)
        steps.append(
            {
                "step": " ".join(args),
                "ok": c == 0 or "No such" in (e or "") or "Cannot" in (e or ""),
                "rc": c,
                "stderr": e,
            }
        )
    return {"ok": True, "steps": steps, "fwmark": mark}


def _run(cmd: list[str], check: bool = False) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        if check and p.returncode != 0:
            raise RuntimeError(err or out or f"exit {p.returncode}: {' '.join(cmd)}")
        return p.returncode, out, err
    except FileNotFoundError:
        return 127, "", f"команда не найдена: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def enable_ip_forward() -> dict[str, Any]:
    """
    Включить IPv4 forwarding.
    В slim-контейнерах часто нет `sysctl` — пишем в /proc/sys напрямую.
    """
    path = "/proc/sys/net/ipv4/ip_forward"
    try:
        with open(path, encoding="utf-8") as f:
            cur = f.read().strip()
        if cur == "1":
            return {"ok": True, "stdout": "already 1", "stderr": "", "rc": 0, "via": "proc"}
    except OSError as e:
        cur_err = str(e)
    else:
        cur_err = ""

    code, out, err = _run(["sysctl", "-w", "net.ipv4.ip_forward=1"])
    if code == 0:
        return {"ok": True, "stdout": out, "stderr": err, "rc": code, "via": "sysctl"}

    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("1\n")
        with open(path, encoding="utf-8") as f:
            got = f.read().strip()
        ok = got == "1"
        return {
            "ok": ok,
            "stdout": f"wrote {path} -> {got}",
            "stderr": err or cur_err,
            "rc": 0 if ok else 1,
            "via": "proc",
        }
    except OSError as e:
        return {
            "ok": False,
            "stdout": out,
            "stderr": f"{err or cur_err}; proc write: {e}".strip("; "),
            "rc": code if code else 1,
            "via": "failed",
        }


def _subnet_cidr(server_address: str) -> str:
    """10.66.0.1/24 или CSV с IPv6 → IPv4 сеть 10.66.0.0/24 для MASQUERADE -s."""
    for part in (server_address or "").split(","):
        p = part.strip()
        if not p:
            continue
        iface = ipaddress.ip_interface(p)
        if iface.version == 4:
            return str(iface.network)
    raise ValueError(f"нет IPv4 Address в {server_address!r}")


def _ensure_iptables_rule(check_args: list[str]) -> dict[str, Any]:
    """Идемпотентно: если ``iptables -C`` не находит правило — ``-A``."""
    code, _, _ = _run(check_args)
    if code == 0:
        return {"step": " ".join(check_args[1:6]), "ok": True, "skipped": True}
    add = list(check_args)
    if "-C" in add:
        add[add.index("-C")] = "-A"
    code2, out2, err2 = _run(add)
    return {"step": " ".join(add), "ok": code2 == 0, "stdout": out2, "stderr": err2, "rc": code2}


def apply_nat(cfg: dict) -> dict[str, Any]:
    """MASQUERADE + FORWARD (идемпотентно через comment / проверку).

    Помимо WG→ANet нужен WG→LAN (eth0): anet ``exclude_route_for`` уводит трафик
    с bridge на eth0, и без SNAT пакеты уходят с src 10.66.66.x → timeout у клиентов.
    """
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    anet = resolve_anet_iface(cfg)
    lan = resolve_lan_iface(cfg)
    addr = (cfg.get("double_vpn_address") or "10.66.0.1/24").strip()
    subnet = _subnet_cidr(addr)
    steps: list[dict[str, Any]] = []

    fw = enable_ip_forward()
    steps.append({"step": "ip_forward", **fw})

    rules: list[list[str]] = [
        ["iptables", "-C", "FORWARD", "-i", wg, "-o", anet, "-j", "ACCEPT"],
        [
            "iptables",
            "-C",
            "FORWARD",
            "-i",
            anet,
            "-o",
            wg,
            "-m",
            "state",
            "--state",
            "RELATED,ESTABLISHED",
            "-j",
            "ACCEPT",
        ],
        [
            "iptables",
            "-t",
            "nat",
            "-C",
            "POSTROUTING",
            "-s",
            subnet,
            "-o",
            anet,
            "-m",
            "comment",
            "--comment",
            _COMMENT,
            "-j",
            "MASQUERADE",
        ],
    ]
    if lan and lan not in (wg, anet):
        rules.extend(
            [
                ["iptables", "-C", "FORWARD", "-i", wg, "-o", lan, "-j", "ACCEPT"],
                [
                    "iptables",
                    "-C",
                    "FORWARD",
                    "-i",
                    lan,
                    "-o",
                    wg,
                    "-m",
                    "state",
                    "--state",
                    "RELATED,ESTABLISHED",
                    "-j",
                    "ACCEPT",
                ],
                [
                    "iptables",
                    "-t",
                    "nat",
                    "-C",
                    "POSTROUTING",
                    "-s",
                    subnet,
                    "-o",
                    lan,
                    "-m",
                    "comment",
                    "--comment",
                    _COMMENT_LAN,
                    "-j",
                    "MASQUERADE",
                ],
            ]
        )

    for args in rules:
        steps.append(_ensure_iptables_rule(args))

    ok = all(s.get("ok", True) for s in steps)
    return {
        "ok": ok,
        "wg_iface": wg,
        "anet_iface": anet,
        "lan_iface": lan,
        "subnet": subnet,
        "steps": steps,
    }


def remove_nat(cfg: dict) -> dict[str, Any]:
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    anet = resolve_anet_iface(cfg)
    lan = resolve_lan_iface(cfg)
    addr = (cfg.get("double_vpn_address") or "10.66.0.1/24").strip()
    subnet = _subnet_cidr(addr)
    steps: list[dict[str, Any]] = []
    rules: list[list[str]] = [
        ["iptables", "-D", "FORWARD", "-i", wg, "-o", anet, "-j", "ACCEPT"],
        [
            "iptables",
            "-D",
            "FORWARD",
            "-i",
            anet,
            "-o",
            wg,
            "-m",
            "state",
            "--state",
            "RELATED,ESTABLISHED",
            "-j",
            "ACCEPT",
        ],
        [
            "iptables",
            "-t",
            "nat",
            "-D",
            "POSTROUTING",
            "-s",
            subnet,
            "-o",
            anet,
            "-m",
            "comment",
            "--comment",
            _COMMENT,
            "-j",
            "MASQUERADE",
        ],
    ]
    if lan and lan not in (wg, anet):
        rules.extend(
            [
                ["iptables", "-D", "FORWARD", "-i", wg, "-o", lan, "-j", "ACCEPT"],
                [
                    "iptables",
                    "-D",
                    "FORWARD",
                    "-i",
                    lan,
                    "-o",
                    wg,
                    "-m",
                    "state",
                    "--state",
                    "RELATED,ESTABLISHED",
                    "-j",
                    "ACCEPT",
                ],
                [
                    "iptables",
                    "-t",
                    "nat",
                    "-D",
                    "POSTROUTING",
                    "-s",
                    subnet,
                    "-o",
                    lan,
                    "-m",
                    "comment",
                    "--comment",
                    _COMMENT_LAN,
                    "-j",
                    "MASQUERADE",
                ],
            ]
        )
    for args in rules:
        code, out, err = _run(args)
        steps.append(
            {
                "step": " ".join(args),
                "ok": code == 0 or "No chain" in err or "does a matching rule" in err.lower(),
                "rc": code,
                "stderr": err,
            }
        )
    return {
        "ok": True,
        "steps": steps,
        "wg_iface": wg,
        "anet_iface": anet,
        "lan_iface": lan,
    }


def _anet_table(cfg: dict) -> int:
    try:
        return int(cfg.get("double_vpn_anet_table") or 51821)
    except (TypeError, ValueError):
        return 51821


def host_on_wan_enabled(cfg: dict) -> bool:
    return bool(cfg.get("double_vpn_enabled")) and bool(cfg.get("double_vpn_host_on_wan"))


def _wg_subnet(cfg: dict) -> str | None:
    addr = (cfg.get("double_vpn_address") or "10.66.0.1/24").strip()
    try:
        return _subnet_cidr(addr)
    except ValueError:
        return None


def _list_main_anet_fulltunnel(anet: str) -> list[str]:
    """Префиксы full-tunnel ANet на main (обычно 0.0.0.0/1 и 128.0.0.0/1)."""
    _c, out, _e = _run(["ip", "-4", "route", "show", "table", "main"])
    found: list[str] = []
    for line in (out or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        if f"dev {anet}" not in line:
            continue
        dest = parts[0]
        if dest in ("0.0.0.0/1", "128.0.0.0/1") or dest == "default":
            found.append(dest)
    return found


def _rule_present(rules: str, needle: str) -> bool:
    return needle in (rules or "")


def host_on_wan_status(cfg: dict) -> dict[str, Any]:
    """Диагностика: main underlay, anet-table, rules; needs_reapply если /1 снова на main."""
    enabled = host_on_wan_enabled(cfg)
    anet = resolve_anet_iface(cfg)
    lan = resolve_lan_iface(cfg)
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    table = _anet_table(cfg)
    subnet = _wg_subnet(cfg)
    main_anet = _list_main_anet_fulltunnel(anet) if enabled else []
    _c, table_out, _ = _run(["ip", "-4", "route", "show", "table", str(table)])
    table_has = bool(table_out and anet in (table_out or ""))
    _cr, rules, _ = _run(["ip", "rule", "show"])
    rules_s = rules or ""
    has_iif = _rule_present(rules_s, f"iif {wg}") and str(table) in rules_s
    has_from = bool(subnet) and _rule_present(rules_s, f"from {subnet}") and str(table) in rules_s
    _cd, def_out, _ = _run(["ip", "-4", "route", "show", "default", "table", "main"])
    main_via_lan = lan in (def_out or "") and anet not in (def_out or "")
    # Пустая ANet-table / нет from <subnet> тоже требуют heal (раньше needs_reapply=false при ok=false).
    needs_reapply = enabled and (
        bool(main_anet) or not main_via_lan or not has_iif or not table_has or (bool(subnet) and not has_from)
    )
    ok = (not enabled) or (not main_anet and main_via_lan and has_iif and (has_from or not subnet) and table_has)
    return {
        "enabled": enabled,
        "ok": ok,
        "needs_reapply": needs_reapply,
        "anet_iface": anet,
        "lan_iface": lan,
        "wg_iface": wg,
        "anet_table": table,
        "wg_subnet": subnet,
        "main_anet_routes": main_anet,
        "main_default": (def_out or "").strip() or None,
        "main_via_lan": main_via_lan,
        "anet_table_routes": (table_out or "").strip() or None,
        "rule_iif_wg": has_iif,
        "rule_from_subnet": has_from,
    }


def apply_host_on_wan_routing(cfg: dict) -> dict[str, Any]:
    """
    Хост → underlay main; гости (iif wg0 / from WG subnet) → table ANet с full-tunnel.
    Не трогает fwmark/LTE table.
    """
    if not host_on_wan_enabled(cfg):
        return {"ok": True, "skipped": True, "reason": "double_vpn_host_on_wan=false"}
    anet = resolve_anet_iface(cfg)
    lan = resolve_lan_iface(cfg)
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    table = str(_anet_table(cfg))
    subnet = _wg_subnet(cfg)
    gw = resolve_lan_gateway(cfg)
    steps: list[dict[str, Any]] = []

    # 1) Перенести full-tunnel с main в anet table (или создать, если уже в table).
    main_anet = _list_main_anet_fulltunnel(anet)
    prefixes = main_anet or ["0.0.0.0/1", "128.0.0.0/1"]
    for dest in prefixes:
        if dest == "default":
            # default via anet → два /1 эквивалента
            for pfx in ("0.0.0.0/1", "128.0.0.0/1"):
                c, o, e = _run(["ip", "route", "replace", pfx, "dev", anet, "table", table])
                steps.append({"step": f"table {pfx}", "ok": c == 0, "stderr": e})
            c2, _, e2 = _run(["ip", "route", "del", "default", "dev", anet, "table", "main"])
            steps.append(
                {
                    "step": "del main default via anet",
                    "ok": c2 == 0 or "No such" in (e2 or "") or "Cannot" in (e2 or ""),
                    "stderr": e2,
                }
            )
            continue
        c, o, e = _run(["ip", "route", "replace", dest, "dev", anet, "table", table])
        steps.append({"step": f"table {dest}", "ok": c == 0, "stderr": e})
        c2, _, e2 = _run(["ip", "route", "del", dest, "dev", anet, "table", "main"])
        steps.append(
            {
                "step": f"del main {dest}",
                "ok": c2 == 0 or "No such" in (e2 or "") or "Cannot" in (e2 or ""),
                "stderr": e2,
            }
        )

    # 2) Underlay default на main
    if gw:
        c, o, e = _run(["ip", "route", "replace", "default", "via", gw, "dev", lan, "table", "main"])
    else:
        c, o, e = _run(["ip", "route", "replace", "default", "dev", lan, "table", "main"])
    steps.append({"step": "main underlay default", "ok": c == 0, "stderr": e, "gateway": gw, "lan": lan})

    # 3) Rules
    _cr, rules, _ = _run(["ip", "rule", "show"])
    rules_s = rules or ""
    if not (_rule_present(rules_s, f"iif {wg}") and table in rules_s):
        c, o, e = _run(["ip", "rule", "add", "iif", wg, "lookup", table, "priority", "150"])
        steps.append({"step": "rule iif wg", "ok": c == 0 or "File exists" in (e or ""), "stderr": e})
    else:
        steps.append({"step": "rule iif wg", "ok": True, "skipped": True})
    if subnet:
        if not (_rule_present(rules_s, f"from {subnet}") and table in rules_s):
            c, o, e = _run(["ip", "rule", "add", "from", subnet, "lookup", table, "priority", "151"])
            steps.append({"step": "rule from subnet", "ok": c == 0 or "File exists" in (e or ""), "stderr": e})
        else:
            steps.append({"step": "rule from subnet", "ok": True, "skipped": True})

    st = host_on_wan_status(cfg)
    ok = all(s.get("ok", True) for s in steps) and not bool(st.get("main_anet_routes"))
    return {
        "ok": ok,
        "anet_table": int(table),
        "steps": steps,
        "status": st,
    }


def remove_host_on_wan_routing(cfg: dict) -> dict[str, Any]:
    """Снять rules и flush anet table (full-tunnel снова поставит anet-client)."""
    wg = (cfg.get("double_vpn_iface") or "wg0").strip()
    table = str(_anet_table(cfg))
    subnet = _wg_subnet(cfg)
    steps: list[dict[str, Any]] = []
    cmds: list[list[str]] = [
        ["ip", "rule", "del", "iif", wg, "lookup", table],
    ]
    if subnet:
        cmds.append(["ip", "rule", "del", "from", subnet, "lookup", table])
    cmds.append(["ip", "route", "flush", "table", table])
    for args in cmds:
        c, o, e = _run(args)
        steps.append(
            {
                "step": " ".join(args),
                "ok": c == 0 or "No such" in (e or "") or "Cannot" in (e or ""),
                "rc": c,
                "stderr": e,
            }
        )
    return {"ok": True, "steps": steps, "anet_table": int(table)}


def maybe_reapply_host_on_wan(cfg: dict) -> dict[str, Any] | None:
    """Если флаг включён и /1 снова на main — применить заново. Иначе None / status."""
    if not host_on_wan_enabled(cfg):
        return None
    st = host_on_wan_status(cfg)
    if st.get("needs_reapply"):
        return apply_host_on_wan_routing(cfg)
    return {"ok": True, "skipped": True, "status": st}
