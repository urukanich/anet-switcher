# -*- coding: utf-8 -*-
"""Статистика трафика клиента: JSON-файл и/или счётчики интерфейса через /proc/net/dev (Ubuntu Server)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

PROC_NET_DEV = Path("/proc/net/dev")


def read_iface_stats(iface: str) -> tuple[dict[str, Any] | None, str | None]:
    """
    Счётчики с момента загрузки ядра для интерфейса (как в `ip -s link` / /proc/net/dev).
    Формат строки: name: rx_bytes rx_packets rx_errs rx_drop ... | tx_bytes tx_packets ...
    """
    iface = (iface or "").strip()
    if not iface:
        return None, None
    if not PROC_NET_DEV.is_file():
        return None, "нет /proc/net/dev (ожидается Ubuntu / Linux-сервер)"
    try:
        text = PROC_NET_DEV.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return None, str(e)

    for line in text.splitlines():
        line = line.strip()
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        name = name.strip()
        if name != iface:
            continue
        parts = rest.split()
        if len(parts) < 10:
            return None, f"интерфейс {iface!r}: некорректная строка в /proc/net/dev"
        try:
            rx_bytes = int(parts[0])
            rx_packets = int(parts[1])
            tx_bytes = int(parts[8])
            tx_packets = int(parts[9])
            out: dict[str, Any] = {
                "rx_bytes": rx_bytes,
                "rx_packets": rx_packets,
                "tx_bytes": tx_bytes,
                "tx_packets": tx_packets,
            }
            if len(parts) >= 16:
                out["rx_errs"] = int(parts[2])
                out["rx_drop"] = int(parts[3])
                out["tx_errs"] = int(parts[10])
                out["tx_drop"] = int(parts[11])
            return out, None
        except ValueError:
            return None, f"интерфейс {iface!r}: ошибка разбора чисел в /proc/net/dev"

    return None, f"интерфейс {iface!r} не найден в /proc/net/dev"


def _normalize_file_stats(obj: dict[str, Any]) -> dict[str, Any]:
    """Поддерживаемые ключи JSON (гибкие алиасы)."""
    out: dict[str, Any] = {}

    def take_int(*keys: str, dst: str) -> None:
        for k in keys:
            if k in obj and dst not in out:
                v = obj[k]
                if isinstance(v, bool):
                    continue
                if isinstance(v, (int, float)):
                    out[dst] = int(v)
                return

    def take_float(*keys: str, dst: str) -> None:
        for k in keys:
            if k in obj and dst not in out:
                v = obj[k]
                if isinstance(v, (int, float)):
                    out[dst] = float(v)
                return

    take_int("rx_bytes", "bytes_in", "download_bytes", dst="rx_bytes")
    take_int("tx_bytes", "bytes_out", "upload_bytes", dst="tx_bytes")
    take_int("connections", "active_connections", dst="connections")
    take_float("uptime_seconds", "uptime", dst="uptime_seconds")

    return out


def read_stats_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        return None, str(e)
    except json.JSONDecodeError as e:
        return None, str(e)
    if not isinstance(raw, dict):
        return None, "ожидался JSON-объект"
    norm = _normalize_file_stats(raw)
    if not norm:
        return None, "нет полей rx_bytes/tx_bytes (или алиасов bytes_in/bytes_out и т.п.)"
    return norm, None


def build_client_stats_report(cfg: dict) -> dict[str, Any]:
    """
    Нужен хотя бы один источник: client_stats_file или client_stats_network_iface.
    """
    out: dict[str, Any] = {
        "ok": False,
        "collected_at": time.time(),
        "sources": {},
        "errors": [],
    }
    has_data = False

    fp = (cfg.get("client_stats_file") or "").strip()
    if fp:
        p = Path(fp).expanduser()
        if p.is_file():
            data, err = read_stats_file(p)
            if data:
                out["sources"]["file"] = {"path": str(p), **data}
                has_data = True
            else:
                out["errors"].append(f"файл статистики: {err}")
        else:
            out["errors"].append(f"файл статистики не найден: {p}")

    iface = (cfg.get("client_stats_network_iface") or "").strip()
    if iface:
        stats, err = read_iface_stats(iface)
        if stats:
            out["sources"]["network_iface"] = {
                "interface": iface,
                "source": "proc_net_dev",
                **stats,
            }
            has_data = True
        else:
            out["errors"].append(err or f"интерфейс {iface!r}")

    if has_data:
        out["ok"] = True
    elif not fp and not iface:
        out["errors"].append(
            "не заданы client_stats_file и client_stats_network_iface — см. docs/manual.md и switcher.example.toml"
        )

    return out
