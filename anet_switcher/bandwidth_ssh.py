"""Тяжёлый замер полосы до ноды по SSH (поток нулей с удалённой стороны) — только при явном включении в конфиге."""

from __future__ import annotations

import time
from typing import Any

from anet_switcher.checker import parse_address, resolve_probe_via_iface
from anet_switcher.remote_ssh import run_remote_command_bytes


def bandwidth_probe_ssh(cfg: dict, host: str) -> dict[str, Any]:
    """
    Скачивание фиксированного объёма нулей с ноды по SSH (dd → stdout).
    Требует remote_management_enabled и observability_bandwidth_probe_enabled.
    """
    host = (host or "").strip()
    if not host:
        return {"ok": False, "message": "пустой host"}

    if not cfg.get("remote_management_enabled"):
        return {"ok": None, "skipped": True, "message": "remote_management_enabled=false"}

    if not cfg.get("observability_bandwidth_probe_enabled"):
        return {"ok": None, "skipped": True, "message": "observability_bandwidth_probe_enabled=false"}

    mb = int(cfg.get("observability_bandwidth_probe_megabytes") or 4)
    mb = max(1, min(mb, 32))

    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(15.0, cfg.get("observability_bandwidth_ssh_timeout_sec") or 120.0))
    probe_via = resolve_probe_via_iface(cfg)

    # Фиксированная команда (MiB * 1048576 байт на блок)
    cmd = f"dd if=/dev/zero bs=1048576 count={mb} status=none 2>/dev/null"
    expected = mb * 1048576

    t0 = time.perf_counter()
    try:
        code, out_b, err_b = run_remote_command_bytes(
            host, ssh_port, user, key_path, cmd, timeout, via_iface=probe_via
        )
    except Exception as e:
        return {"ok": False, "message": str(e), "megabytes": mb, "expected_bytes": expected}

    elapsed = max(time.perf_counter() - t0, 1e-9)
    n = len(out_b)
    mbps = (n * 8.0) / (elapsed * 1e6)

    err_txt = err_b.decode("utf-8", errors="replace").strip()
    ok = code == 0 and n >= expected * 0.95
    msg = "OK" if ok else (err_txt or f"exit {code}, получено {n} из ~{expected} байт")

    return {
        "ok": ok,
        "message": msg,
        "megabytes_configured": mb,
        "bytes_received": n,
        "expected_bytes": expected,
        "seconds": round(elapsed, 3),
        "throughput_mbps": round(mbps, 3),
        "exit_code": code,
    }


def attach_bandwidth_to_server_rows(cfg: dict, rows: list[dict[str, Any]]) -> None:
    """Дополняет каждый элемент списка servers полем bandwidth_ssh (на месте)."""
    for row in rows:
        addr = str(row.get("server") or "").strip()
        if not addr:
            row["bandwidth_ssh"] = {"ok": False, "message": "нет адреса"}
            continue
        h, _ = parse_address(addr)
        row["bandwidth_ssh"] = bandwidth_probe_ssh(cfg, h)
