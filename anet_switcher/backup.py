"""Сбор локальных артефактов свитчера в zip (GET /backup, scripts/backup-switcher.sh)."""

from __future__ import annotations

import io
import logging
import time
import zipfile
from pathlib import Path
from typing import Any

from anet_switcher.config import get_switcher_config_path
from anet_switcher.state_persist import state_file_path

log = logging.getLogger("anet-switcher.backup")


def _safe_arcname(label: str, path: Path) -> str:
    return f"{label}/{path.name}"


def backup_candidates(cfg: dict, *, include_client_toml: bool = True) -> list[dict[str, Any]]:
    """Список файлов для архива (существующие и ожидаемые)."""
    items: list[dict[str, Any]] = []

    def add(label: str, p: Path | None, *, sensitive: bool = False) -> None:
        if p is None:
            return
        path = Path(p).expanduser()
        items.append(
            {
                "label": label,
                "path": str(path),
                "exists": path.is_file(),
                "size": path.stat().st_size if path.is_file() else None,
                "sensitive": sensitive,
                "arcname": _safe_arcname(label, path),
            }
        )

    try:
        add("switcher_toml", get_switcher_config_path(), sensitive=True)
    except Exception as e:
        log.debug("switcher path: %s", e)

    try:
        sp = state_file_path(cfg)
        if sp:
            add("state", Path(sp))
    except Exception as e:
        log.debug("state path: %s", e)

    dbp = (cfg.get("anet_server_config_db") or "").strip()
    if dbp:
        add("config_db", Path(dbp))

    if include_client_toml:
        ct = (cfg.get("client_toml_path") or "").strip()
        if ct:
            add("client_toml", Path(ct), sensitive=True)

    return items


def build_backup_zip(
    cfg: dict,
    *,
    include_client_toml: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Собрать zip в памяти. SSH-ключи намеренно не включаются."""
    candidates = backup_candidates(cfg, include_client_toml=include_client_toml)
    included: list[dict[str, Any]] = []
    missing: list[str] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        meta_lines = [
            f"anet-switcher backup at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
            "ssh private keys are NOT included — copy ssh_key_path separately",
            "",
        ]
        for c in candidates:
            p = Path(c["path"])
            if not p.is_file():
                missing.append(c["path"])
                meta_lines.append(f"MISSING {c['label']}: {c['path']}")
                continue
            zf.write(p, arcname=c["arcname"])
            included.append({k: c[k] for k in ("label", "path", "size", "arcname", "sensitive")})
            meta_lines.append(f"OK {c['label']}: {c['arcname']} ({c['size']} bytes)")
        zf.writestr("MANIFEST.txt", "\n".join(meta_lines) + "\n")
    meta = {
        "ok": True,
        "included": included,
        "missing": missing,
        "bytes": buf.tell(),
        "note": "ssh_key_path не входит в архив",
    }
    return buf.getvalue(), meta
