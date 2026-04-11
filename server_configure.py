# -*- coding: utf-8 -*-
"""Централизованная заливка server.toml по шаблонам из SQLite (POST /servers/configure);
локальная запись client.toml с хоста свитчера из SQLite (POST /servers/config/apply-client)."""
from __future__ import annotations

import json
import logging
import shlex
import tempfile
from pathlib import Path
from typing import Any

import server_config_db as db
from anet_client_placeholders import ANET_UPSTREAM_CLIENT_TOML_REF
from anet_server_placeholders import ANET_UPSTREAM_CONFIG_REF, build_server_toml_placeholder_map
from remote_ssh import run_remote_command, sftp_put_file, systemd_remote_action
from server_bootstrap import render_placeholders

log = logging.getLogger("anet-switcher.configure")


def _parse_overrides(raw: str | None) -> dict[str, Any]:
    if not raw or not str(raw).strip():
        return {}
    try:
        o = json.loads(raw)
        return o if isinstance(o, dict) else {}
    except json.JSONDecodeError:
        return {}


def _render_for_host(
    cfg: dict,
    host: str,
    template_body: str,
    binding_overrides_json: str | None,
) -> str:
    ov = _parse_overrides(binding_overrides_json)
    mapping = build_server_toml_placeholder_map(cfg, host, ov)
    return render_placeholders(template_body, mapping)


def run_configure(
    cfg: dict,
    hosts: list[str] | None,
    template_name: str | None,
    dry_run: bool,
    restart: bool,
    require_hosts_in_servers: bool = True,
) -> dict[str, Any]:
    """
    hosts: None — все хосты из привязок в БД; иначе подмножество (должны быть в servers и в bindings или template_name задан).
    template_name: для всех хостов этого запуска взять этот шаблон вместо привязки.
    require_hosts_in_servers: для POST /servers/configure — True; внутренний вызов из bootstrap — False, если нода ещё не в servers.
    """
    from remote_ssh import hosts_from_servers

    allowed = hosts_from_servers(list(cfg.get("servers") or []))
    if require_hosts_in_servers and not allowed:
        return {"ok": False, "error": "список servers пуст", "results": []}

    if hosts is None:
        target_hosts = db.hosts_with_bindings(cfg)
        if not target_hosts:
            return {"ok": False, "error": "нет привязок в БД (задайте hosts или POST .../bindings)", "results": []}
    else:
        target_hosts = [h.strip() for h in hosts if h and str(h).strip()]
        if not target_hosts:
            return {"ok": False, "error": "список hosts пуст", "results": []}

    if require_hosts_in_servers:
        bad = [h for h in target_hosts if h not in allowed]
        if bad:
            return {
                "ok": False,
                "error": f"хост не из конфига servers: {bad}",
                "error_code": "host_not_in_servers",
                "results": [],
            }

    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    tmo = min(timeout, 300.0)
    svc = (cfg.get("anet_server_service_name") or "anet-server").strip()

    results: list[dict[str, Any]] = []
    overall = True

    for host in target_hosts:
        row = None
        if template_name and str(template_name).strip():
            t = db.get_template(cfg, str(template_name).strip())
            if not t:
                results.append({"host": host, "ok": False, "error": f"шаблон не найден: {template_name!r}"})
                overall = False
                continue
            template_body = t["body"]
            b_ov = db.get_binding(cfg, host)
            overrides_json = b_ov["overrides_json"] if b_ov else None
        else:
            b = db.get_binding(cfg, host)
            if not b:
                results.append({"host": host, "ok": False, "error": "нет привязки для хоста (задайте template_name в теле)"})
                overall = False
                continue
            template_body = b["template_body"]
            overrides_json = b["overrides_json"]

        try:
            text = _render_for_host(cfg, host, template_body, overrides_json)
        except Exception as e:
            log.warning("configure render %s: %s", host, e)
            results.append({"host": host, "ok": False, "error": f"рендер: {e}"})
            overall = False
            continue

        remote_toml = build_server_toml_placeholder_map(cfg, host, _parse_overrides(overrides_json))[
            "server_toml_remote_path"
        ]

        if dry_run:
            preview = text if len(text) <= 6000 else text[:6000] + "\n… [обрезано]"
            results.append(
                {
                    "host": host,
                    "ok": True,
                    "dry_run": True,
                    "remote_server_toml": remote_toml,
                    "rendered_preview": preview,
                    "rendered_bytes": len(text.encode("utf-8")),
                }
            )
            continue

        try:
            with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
                tf.write(text)
                lpath = Path(tf.name)
            try:
                sftp_put_file(
                    host,
                    ssh_port,
                    user,
                    key_path,
                    lpath,
                    remote_toml + ".new",
                    tmo,
                    mode=0o644,
                )
            finally:
                lpath.unlink(missing_ok=True)

            code, out, err = run_remote_command(
                host,
                ssh_port,
                user,
                key_path,
                f"mv -f {shlex.quote(remote_toml + '.new')} {shlex.quote(remote_toml)}",
                tmo,
            )
        except Exception as e:
            log.warning("configure sftp %s: %s", host, e)
            results.append({"host": host, "ok": False, "error": str(e)})
            overall = False
            continue

        if code != 0:
            results.append(
                {"host": host, "ok": False, "error": (err or out or f"mv server.toml exit {code}").strip()}
            )
            overall = False
            continue

        if restart:
            code, out, err = systemd_remote_action(host, ssh_port, user, key_path, svc, "restart", tmo)
            if code != 0:
                results.append(
                    {
                        "host": host,
                        "ok": False,
                        "error": (err or out or f"restart exit {code}").strip(),
                        "server_toml_written": remote_toml,
                    }
                )
                overall = False
                continue

        results.append({"host": host, "ok": True, "server_toml": remote_toml, "restarted": restart})

    return {"ok": overall, "results": results}


def apply_client_template(
    cfg: dict,
    template_name: str,
    *,
    dry_run: bool,
    restart: bool,
) -> dict[str, Any]:
    """
    Взять тело из client_templates по имени, записать в client_toml_path, опционально restart anet_service_name.
    """
    name = (template_name or "").strip()
    if not name:
        return {"ok": False, "error": "пустой template_name"}
    t = db.get_client_template(cfg, name)
    if not t:
        return {
            "ok": False,
            "error": f"шаблон клиента не найден: {name!r}",
            "error_code": "client_template_not_found",
        }
    body = t.get("body")
    if body is None or not str(body).strip():
        return {"ok": False, "error": "пустой body в шаблоне", "template_name": name}
    text = str(body)
    ct_path = Path((cfg.get("client_toml_path") or "")).expanduser()
    if not str(ct_path):
        return {"ok": False, "error": "не задан client_toml_path в конфиге"}
    if dry_run:
        preview = text if len(text) <= 6000 else text[:6000] + "\n… [обрезано]"
        return {
            "ok": True,
            "dry_run": True,
            "template_name": name,
            "client_toml_path": str(ct_path),
            "rendered_preview": preview,
            "rendered_bytes": len(text.encode("utf-8")),
        }
    try:
        ct_path.parent.mkdir(parents=True, exist_ok=True)
        ct_path.write_text(text, encoding="utf-8")
    except OSError as e:
        log.warning("apply_client_template write %s: %s", ct_path, e)
        return {"ok": False, "error": str(e), "client_toml_path": str(ct_path), "template_name": name}
    if not restart:
        return {
            "ok": True,
            "template_name": name,
            "client_toml_path": str(ct_path),
            "restarted": False,
        }
    from checker import restart_anet_client

    svc = (cfg.get("anet_service_name") or "anet-client").strip()
    ok, msg = restart_anet_client(svc)
    if not ok:
        return {
            "ok": False,
            "error": f"файл записан, но restart не удался: {msg}",
            "client_toml_path": str(ct_path),
            "template_name": name,
            "restarted": False,
        }
    return {
        "ok": True,
        "template_name": name,
        "client_toml_path": str(ct_path),
        "restarted": True,
        "restart_message": msg,
    }


def config_status(cfg: dict) -> dict[str, Any]:
    try:
        with db.connect(cfg) as conn:
            nt = conn.execute("SELECT COUNT(*) AS c FROM server_templates").fetchone()["c"]
            nb = conn.execute("SELECT COUNT(*) AS c FROM server_bindings").fetchone()["c"]
            row = conn.execute(
                "SELECT value FROM server_config_meta WHERE key = ?",
                ("anet_upstream_server_toml_ref",),
            ).fetchone()
            upstream_ref = str(row["value"]) if row else ANET_UPSTREAM_CONFIG_REF
            row_c = conn.execute(
                "SELECT value FROM server_config_meta WHERE key = ?",
                ("anet_upstream_client_toml_ref",),
            ).fetchone()
            upstream_client = str(row_c["value"]) if row_c else ANET_UPSTREAM_CLIENT_TOML_REF
            nc = conn.execute("SELECT COUNT(*) AS c FROM client_templates").fetchone()["c"]
        return {
            "ok": True,
            "db_path": (cfg.get("anet_server_config_db") or "").strip(),
            "templates": int(nt),
            "client_templates": int(nc),
            "bindings": int(nb),
            "anet_upstream_server_toml_ref": upstream_ref,
            "anet_upstream_client_toml_ref": upstream_client,
        }
    except ValueError as e:
        return {"ok": False, "error": str(e)}
