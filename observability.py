# -*- coding: utf-8 -*-
"""Наблюдаемость без изменений upstream ANet: ICMP через системный ping; общий снимок по нодам."""
from __future__ import annotations

import platform
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from checker import (
    canonical_server_endpoint,
    check_anet_reachable,
    check_ssh_banner,
    get_server_ip,
    parse_address,
    read_client_toml,
)


def icmp_ping_probe(host: str, *, timeout_sec: float = 2.0) -> dict[str, Any]:
    """
    Один запрос ICMP через системный `ping`. Не требует ANet.
    `ok`: True/False; если `ping` нет в PATH — `ok`: null и пояснение в `message`.
    """
    ping_bin = shutil.which("ping")
    if not ping_bin:
        return {"ok": None, "ms": None, "message": "binary ping не найден в PATH"}

    host = (host or "").strip()
    if not host:
        return {"ok": False, "ms": None, "message": "пустой host"}

    to = max(0.5, min(float(timeout_sec), 10.0))
    system = platform.system().lower()
    if system == "darwin":
        cmd = [ping_bin, "-c", "1", host]
        sub_timeout = to + 1.0
    else:
        w = str(max(1, int(round(to))))
        cmd = [ping_bin, "-c", "1", "-W", w, host]
        sub_timeout = to + 1.5

    t0 = time.perf_counter()
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=sub_timeout,
        )
    except subprocess.TimeoutExpired:
        wall = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "ms": None, "message": "таймаут", "wall_clock_ms": wall}
    except (FileNotFoundError, OSError) as e:
        return {"ok": None, "ms": None, "message": str(e)}

    wall = int((time.perf_counter() - t0) * 1000)
    stdout = r.stdout or ""
    stderr = r.stderr or ""
    blob = (stdout + stderr).lower()

    if r.returncode == 0:
        m = re.search(r"time[=<](\d+(?:\.\d+)?)\s*ms", stdout, re.I)
        rtt = float(m.group(1)) if m else None
        return {
            "ok": True,
            "ms": int(round(rtt)) if rtt is not None else wall,
            "message": "OK",
            "wall_clock_ms": wall,
        }

    msg = "нет ответа"
    if "unknown host" in blob or "cannot resolve" in blob or "name or service not known" in blob:
        msg = "не удалось разрешить имя"
    elif "permission denied" in blob or "operation not permitted" in blob:
        msg = "нет прав на ICMP (часто нужен capabilities/root)"
    return {"ok": False, "ms": None, "message": msg, "wall_clock_ms": wall}


def collect_servers_status(
    cfg: dict,
    *,
    include_diagnostics: bool,
    include_icmp: bool,
    icmp_timeout_sec: float = 2.0,
) -> dict[str, Any]:
    """
    Статус всех серверов из конфига: ANet (handshake), SSH (баннер), опционально ICMP.
    Структура как у GET /servers/status.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    servers = list(cfg.get("servers") or [])
    client_toml = Path(cfg["client_toml_path"])
    ssh_port = int(cfg.get("ssh_port", 22))
    result: list[dict[str, Any]] = []
    _, keys = read_client_toml(client_toml)
    k = keys or {}

    def _probe_one(address: str) -> dict[str, Any]:
        raw = (address or "").strip()
        # API: поле server всегда host:port (DSN в switcher.toml тоже принимается)
        endpoint = canonical_server_endpoint(raw) or raw
        host, anet_port = parse_address(endpoint)

        t0 = time.perf_counter()
        anet_ok, anet_msg = check_anet_reachable(host, anet_port, keys) if keys else (False, "нет ключей")
        anet_ms = int((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        ssh_ok, ssh_msg, ssh_banner = check_ssh_banner(
            host, ssh_port, banner_preview=include_diagnostics
        )
        ssh_ms = int((time.perf_counter() - t0) * 1000)

        row: dict[str, Any] = {
            "server": endpoint,
            "anet": {"ok": anet_ok, "message": anet_msg, "ms": anet_ms},
            "ssh": {"ok": ssh_ok, "message": ssh_msg, "ms": ssh_ms},
        }
        if include_icmp:
            row["icmp"] = icmp_ping_probe(host, timeout_sec=icmp_timeout_sec)
        if include_diagnostics:
            d: dict[str, Any] = {
                "parsed_host": host,
                "anet_port": anet_port,
                "ssh_port": ssh_port,
                "resolved_ipv4": get_server_ip(host),
            }
            if ssh_banner:
                d["ssh_banner_preview"] = ssh_banner
            row["diagnostics"] = d
        return row

    addrs = [a.strip() for a in servers if a and str(a).strip()]
    if not addrs:
        out: dict[str, Any] = {"servers": []}
    else:
        # Параллельно: иначе N×10с таймаута handshake подряд подвешивают эндпоинт
        rows_by_addr: dict[str, dict[str, Any]] = {}
        workers = min(8, len(addrs))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_probe_one, a): a for a in addrs}
            for fut in as_completed(futs):
                addr = futs[fut]
                try:
                    rows_by_addr[addr] = fut.result()
                except Exception as e:
                    host, anet_port = parse_address(addr)
                    rows_by_addr[addr] = {
                        "server": addr,
                        "anet": {"ok": False, "message": str(e), "ms": 0},
                        "ssh": {"ok": False, "message": str(e), "ms": 0},
                    }
        result = [rows_by_addr[a] for a in addrs if a in rows_by_addr]
        out = {"servers": result}
    if include_diagnostics:
        out["diagnostics"] = {
            "client_toml_path": str(client_toml),
            "client_toml_keys": {
                "has_private_key": bool((k.get("private_key") or "").strip()),
                "has_server_pub_key": bool((k.get("server_pub_key") or "").strip()),
            },
        }
    return out
