"""
Полный bootstrap «с нуля»: локальный клиент (при необходимости), ключ по паролю на ноду,
запись servers в switcher.toml, затем POST /servers/bootstrap (run_bootstrap).
"""

from __future__ import annotations

import logging
from typing import Any

from anet_switcher.checker import local_anet_client_install_report
from anet_switcher.config import load_config
from anet_switcher.ssh_password_auth import append_pubkey_to_authorized_keys, load_ssh_pubkey_line
from anet_switcher.switcher_toml_edit import append_servers_entry
from anet_switcher.updates import normalize_tag
from anet_switcher.updates_apply import (
    fetch_github_release_json,
    install_local_client_from_release_for_bootstrap,
)

log = logging.getLogger("anet-switcher.bootstrap-stack")


def _anet_listen_port(anet_listen: str) -> int:
    s = (anet_listen or "").strip()
    if ":" in s:
        try:
            return int(s.rsplit(":", 1)[-1])
        except ValueError:
            pass
    return 8443


def run_bootstrap_stack(
    cfg: dict,
    *,
    ssh_host: str,
    ssh_port: int,
    ssh_user: str,
    ssh_password: str | None,
    anet_listen: str,
    servers_entry: str | None,
    version: str,
    if_present: str,
    dry_run: bool,
    install_local_client: bool,
    force_local_client_reinstall: bool,
    install_pubkey_with_password: bool,
    append_servers_entry_flag: bool,
    write_client_toml: bool,
    client_address: str | None,
    bootstrap_server_template_name: str | None,
    bootstrap_client_template_name: str | None,
    run_bootstrap_fn,
) -> dict[str, Any]:
    """
    run_bootstrap_fn: (cfg, hosts, version, anet_listen, if_present, dry_run, ...) -> dict
    """
    steps: list[dict[str, Any]] = []
    host = (ssh_host or "").strip()
    if not host:
        return {"ok": False, "error": "пустой ssh_host", "steps": steps}

    rep0 = local_anet_client_install_report(cfg)
    if dry_run:
        se = (servers_entry or "").strip() or f"{host}:{_anet_listen_port(anet_listen)}"
        return {
            "ok": True,
            "dry_run": True,
            "local_anet_client": rep0,
            "would_servers_entry": se,
            "would_install_local_client": bool(
                install_local_client and (rep0.get("needs_local_client_setup") or force_local_client_reinstall)
            ),
            "would_install_pubkey": bool(install_pubkey_with_password and (ssh_password or "").strip()),
            "would_append_servers": append_servers_entry_flag,
            "steps": steps,
        }

    if install_local_client and (rep0.get("needs_local_client_setup") or force_local_client_reinstall):
        repo = (cfg.get("anet_github_repo") or "ZeroTworu/anet").strip()
        api_timeout = float(max(5, cfg.get("github_api_timeout_sec", 30)))
        token = (cfg.get("github_token") or "").strip() or None
        release, err = fetch_github_release_json(repo, version, token, api_timeout)
        if err or not release:
            return {"ok": False, "error": err or "нет данных релиза для клиента", "steps": steps}
        tag_name = (release.get("tag_name") or "").strip()
        if not tag_name:
            return {"ok": False, "error": "пустой tag_name в релизе", "steps": steps}
        ver_flat = normalize_tag(tag_name)
        cr = install_local_client_from_release_for_bootstrap(cfg, release, tag_name, ver_flat)
        steps.append({"step": "install_local_client", "ok": cr.get("ok"), "detail": cr})
        if not cr.get("ok"):
            return {"ok": False, "error": cr.get("error") or "установка клиента", "steps": steps}

    if install_pubkey_with_password and (ssh_password or "").strip():
        try:
            pub = load_ssh_pubkey_line(cfg)
            append_pubkey_to_authorized_keys(
                host,
                int(ssh_port),
                (ssh_user or "root").strip() or "root",
                (ssh_password or "").strip(),
                pub,
                timeout=float(max(30, cfg.get("ssh_exec_timeout_sec", 120))),
            )
            steps.append({"step": "install_ssh_pubkey", "ok": True, "detail": None})
        except Exception as e:
            log.warning("bootstrap stack pubkey: %s", e)
            steps.append({"step": "install_ssh_pubkey", "ok": False, "detail": str(e)})
            return {"ok": False, "error": f"ssh pubkey: {e}", "steps": steps}

    if append_servers_entry_flag:
        se = (servers_entry or "").strip() or f"{host}:{_anet_listen_port(anet_listen)}"
        ar = append_servers_entry(se)
        steps.append({"step": "append_servers_toml", "ok": ar.get("ok"), "detail": ar})
        if not ar.get("ok"):
            return {"ok": False, "error": ar.get("error") or "switcher.toml", "steps": steps}

    cfg2 = load_config()
    out = run_bootstrap_fn(
        cfg2,
        [host],
        version,
        anet_listen,
        if_present,
        dry_run,
        write_client_toml=write_client_toml,
        client_address=client_address,
        bootstrap_server_template_name=bootstrap_server_template_name,
        bootstrap_client_template_name=bootstrap_client_template_name,
    )
    steps.append(
        {
            "step": "bootstrap_server",
            "ok": out.get("ok"),
            "detail": {"tag": out.get("tag"), "results": out.get("results")},
        }
    )
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or "bootstrap сервера", "steps": steps, "bootstrap": out}
    return {"ok": True, "steps": steps, "bootstrap": out}
