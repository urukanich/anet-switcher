"""ip_forward + NAT с WG subnet на ANet TUN."""

from __future__ import annotations

import ipaddress
import logging
import subprocess
from typing import Any

log = logging.getLogger("anet-switcher.double-vpn.routing")

_COMMENT = "anet-switcher-double-vpn"
_COMMENT_LAN = "anet-switcher-double-vpn-lan"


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
