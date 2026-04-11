# -*- coding: utf-8 -*-
"""Безопасное добавление записи в servers[] в switcher.toml (tomllib + tomli_w)."""
from __future__ import annotations

import tomli_w

from config import get_switcher_config_path


def append_servers_entry(entry: str) -> dict:
    """
    Добавляет "host:port" в servers, если ещё нет.
    Перезаписывает файл (форматирование TOML может измениться).
    """
    entry = (entry or "").strip()
    if not entry:
        return {"ok": False, "error": "пустая запись servers"}

    path = get_switcher_config_path()
    if not path.is_file():
        return {"ok": False, "error": f"нет switcher.toml: {path}"}

    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        with open(path, "rb") as f:
            doc = tomllib.load(f)
    except Exception as e:
        return {"ok": False, "error": f"не удалось прочитать TOML: {e}"}

    if not isinstance(doc, dict):
        return {"ok": False, "error": "некорректная структура TOML"}

    servers = doc.get("servers")
    if servers is None:
        servers = []
    if not isinstance(servers, list):
        return {"ok": False, "error": "ключ servers не является массивом"}
    servers = [str(s).strip() for s in servers if s and str(s).strip()]
    if entry in servers:
        return {"ok": True, "skipped": True, "servers": servers}

    servers.append(entry)
    doc["servers"] = servers
    try:
        with open(path, "wb") as f:
            tomli_w.dump(doc, f)
    except Exception as e:
        return {"ok": False, "error": f"не удалось записать TOML: {e}"}

    return {"ok": True, "servers": servers}
