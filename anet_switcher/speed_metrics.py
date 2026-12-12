"""Скорость по туннелю (производная rx/tx) и опционально TCP-connect до серверов из конфига."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from anet_switcher.checker import parse_address, resolve_probe_via_iface
from anet_switcher.client_stats import read_iface_stats, read_stats_file

_lock = threading.Lock()
# ключ источника -> (time.time(), rx_bytes, tx_bytes)
_snapshots: dict[str, tuple[float, int, int]] = {}
_cached: dict[str, dict[str, Any]] = {}


def reset_speed_baseline() -> None:
    """Сброс при смене сервера / перезапуске клиента — счётчики «прыгают», старая база бессмысленна."""
    with _lock:
        _snapshots.clear()
        _cached.clear()


def _compute_delta(
    key: str,
    now: float,
    rx: int,
    tx: int,
    min_interval: float,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rx_bytes_per_sec": None,
        "tx_bytes_per_sec": None,
        "rx_mbps": None,
        "tx_mbps": None,
        "interval_sec": None,
        "ready": False,
    }
    with _lock:
        prev = _snapshots.get(key)
        if prev is None:
            _snapshots[key] = (now, rx, tx)
            out["detail"] = "первая выборка — повторите запрос через несколько секунд"
            return out

        pt, prx, ptx = prev
        dt = now - pt
        if dt < min_interval:
            c = _cached.get(key)
            if c:
                merged = {**c}
                merged["ready"] = True
                merged["note"] = f"кэш (прошло {dt:.1f} с < {min_interval} с)"
                return merged
            out["detail"] = f"интервал {dt:.1f} с меньше client_stats_speed_min_interval_sec={min_interval}"
            return out

        drx = rx - prx
        dtx = tx - ptx
        if drx < 0 or dtx < 0:
            _snapshots[key] = (now, rx, tx)
            out["detail"] = "счётчики уменьшились (сброс интерфейса/рестарт) — новая база"
            return out

        rx_bps = drx / dt
        tx_bps = dtx / dt
        out.update(
            {
                "rx_bytes_per_sec": round(rx_bps, 2),
                "tx_bytes_per_sec": round(tx_bps, 2),
                "rx_mbps": round(rx_bps * 8 / 1e6, 4),
                "tx_mbps": round(tx_bps * 8 / 1e6, 4),
                "interval_sec": round(dt, 3),
                "ready": True,
            }
        )
        _cached[key] = {k: out[k] for k in out if k != "detail"}
        _snapshots[key] = (now, rx, tx)
        return out


def _measure_tcp_connect_ms(
    host: str,
    port: int,
    timeout: float,
    *,
    via_iface: str | None = None,
) -> tuple[float | None, str | None]:
    from anet_switcher.checker import open_tcp_via_iface

    t0 = time.perf_counter()
    try:
        sock = open_tcp_via_iface(host, port, timeout=timeout, via_iface=via_iface)
        try:
            return (time.perf_counter() - t0) * 1000.0, None
        finally:
            sock.close()
    except Exception as e:
        return None, str(e)


def build_speed_report(cfg: dict) -> dict[str, Any]:
    min_iv = float(cfg.get("client_stats_speed_min_interval_sec") or 8)
    min_iv = max(2.0, min(min_iv, 120.0))

    out: dict[str, Any] = {
        "ok": False,
        "collected_at": time.time(),
        "speed_min_interval_sec": min_iv,
        "sources": {},
        "servers_tcp_ms": None,
        "errors": [],
    }
    now = time.time()
    has_speed_source = False

    iface = (cfg.get("client_stats_network_iface") or "").strip()
    if iface:
        stats, err = read_iface_stats(iface)
        if stats and "rx_bytes" in stats and "tx_bytes" in stats:
            has_speed_source = True
            key = f"iface:{iface}"
            delta = _compute_delta(key, now, int(stats["rx_bytes"]), int(stats["tx_bytes"]), min_iv)
            out["sources"]["network_iface"] = {
                "interface": iface,
                **delta,
            }
        elif err:
            out["errors"].append(f"интерфейс: {err}")

    fp = (cfg.get("client_stats_file") or "").strip()
    if fp:
        p = Path(fp).expanduser()
        if p.is_file():
            data, ferr = read_stats_file(p)
            if data and "rx_bytes" in data and "tx_bytes" in data:
                has_speed_source = True
                key = f"file:{p.resolve()}"
                delta = _compute_delta(key, now, int(data["rx_bytes"]), int(data["tx_bytes"]), min_iv)
                out["sources"]["file"] = {"path": str(p), **delta}
            elif ferr:
                out["errors"].append(f"файл статистики: {ferr}")
        else:
            out["errors"].append(f"файл статистики не найден: {p}")

    if has_speed_source:
        out["ok"] = True
    elif not iface and not fp:
        out["errors"].append("задайте client_stats_network_iface и/или client_stats_file (как для GET /client/stats)")

    if cfg.get("speed_include_server_tcp_rtt"):
        timeout = float(max(0.5, cfg.get("speed_tcp_connect_timeout_sec") or 2.0))
        probe_via = resolve_probe_via_iface(cfg)
        servers = list(cfg.get("servers") or [])
        rtt_list: list[dict[str, Any]] = []
        for addr in servers:
            host, port = parse_address(addr)
            ms, err = _measure_tcp_connect_ms(host, port, timeout, via_iface=probe_via)
            rtt_list.append(
                {
                    "address": addr,
                    "host": host,
                    "port": port,
                    "tcp_connect_ms": round(ms, 2) if ms is not None else None,
                    "error": err,
                }
            )
        out["servers_tcp_ms"] = rtt_list

    return out
