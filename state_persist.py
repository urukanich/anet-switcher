# -*- coding: utf-8 -*-
"""Персистентность switches_count, last_switch_at и опциональной истории переключений (JSON)."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger("anet-switcher.state")


def state_file_path(cfg: dict) -> Path | None:
    p = (cfg.get("state_persistence_path") or "").strip()
    if not p:
        return None
    return Path(p).expanduser()


def load_persistent_state(cfg: dict) -> tuple[int, float | None, list[dict[str, Any]]]:
    path = state_file_path(cfg)
    if path is None or not path.is_file():
        return 0, None, []
    try:
        raw = path.read_text(encoding="utf-8")
        d = json.loads(raw)
        sc = int(d.get("switches_count") or 0)
        ls = d.get("last_switch_at")
        last_switch_at = float(ls) if ls is not None else None
        hist = d.get("switch_history")
        if not isinstance(hist, list):
            hist = []
        out: list[dict[str, Any]] = []
        for item in hist:
            if not isinstance(item, dict):
                continue
            out.append(
                {
                    "at": float(item.get("at", 0)),
                    "from": str(item.get("from") or ""),
                    "to": str(item.get("to") or ""),
                }
            )
        return max(0, sc), last_switch_at, out
    except Exception as e:
        log.warning("Не удалось прочитать state-файл: %s", e)
        return 0, None, []


def save_persistent_state(
    cfg: dict,
    switches_count: int,
    last_switch_at: float | None,
    switch_history: list[dict[str, Any]],
) -> None:
    path = state_file_path(cfg)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "switches_count": max(0, int(switches_count)),
            "last_switch_at": last_switch_at,
            "switch_history": switch_history,
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(
            prefix="anet-switcher-state-",
            suffix=".json",
            dir=str(path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as e:
        log.warning("Не удалось записать state-файл: %s", e)
