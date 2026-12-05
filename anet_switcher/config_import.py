"""Импорт существующих server.toml / client.toml в SQLite (пайплайн «из инфраструктуры»)."""

from __future__ import annotations

import logging
import shlex
from pathlib import Path

import anet_switcher.server_config_db as db
from anet_switcher.remote_ssh import hosts_from_servers, run_remote_command

log = logging.getLogger("anet-switcher.config_import")


def import_server_toml_from_host(
    cfg: dict,
    host: str,
    template_name: str | None,
    remote_path: str | None,
) -> dict:
    """SSH cat удалённого server.toml → server_templates."""
    h = (host or "").strip()
    allowed = hosts_from_servers(list(cfg.get("servers") or []))
    if h not in allowed:
        return {"ok": False, "error": "host не из servers", "error_code": "host_not_in_servers"}

    install_dir = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    toml_name = (cfg.get("anet_server_bootstrap_server_toml_name") or "server.toml").strip()
    rpath = (remote_path or "").strip() or f"{install_dir}/{toml_name}"

    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    tmo = min(timeout, 120.0)

    cmd = f"cat {shlex.quote(rpath)}"
    try:
        code, out, err = run_remote_command(h, ssh_port, user, key_path, cmd, tmo)
    except Exception as e:
        log.warning("import server toml %s: %s", h, e)
        return {"ok": False, "error": str(e)}
    if code != 0:
        return {"ok": False, "error": (err or out or f"cat exit {code}").strip()}
    body = (out or "").strip()
    if not body:
        return {"ok": False, "error": "пустой ответ cat"}

    name = (template_name or "").strip() or f"imported-server-{h.replace('.', '-')}"
    meta = db.upsert_template(cfg, name, body)
    return {"ok": True, "remote_path": rpath, "template_name": name, **meta}


def import_client_toml_from_path(
    cfg: dict,
    template_name: str | None,
    local_path: str | None,
) -> dict:
    """Чтение локального client.toml → client_templates."""
    raw = (local_path or cfg.get("client_toml_path") or "").strip()
    if not raw:
        return {"ok": False, "error": "не задан path и client_toml_path в конфиге"}
    path = Path(raw).expanduser()
    if not path.is_file():
        return {"ok": False, "error": f"файл не найден: {path}"}
    body = path.read_text(encoding="utf-8", errors="replace")
    name = (template_name or "").strip() or "imported-client"
    meta = db.upsert_client_template(cfg, name, body)
    from anet_switcher.checker import analyze_client_toml_text

    fmt = analyze_client_toml_text(body)
    return {
        "ok": True,
        "source_path": str(path),
        "template_name": name,
        "client_toml_format": fmt,
        **meta,
    }
