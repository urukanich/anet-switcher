# -*- coding: utf-8 -*-
"""Миграция удалённого anet-server с systemd на Docker Compose."""
from __future__ import annotations

import logging
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any

from remote_ssh import hosts_from_servers, run_remote_command, sftp_put_file
from server_config_db import set_host_runtime
from server_runtime import (
    builtin_compose_yml,
    compose_config_dir,
    compose_dir,
    docker_compose_cmd,
    host_server_runtime,
)

log = logging.getLogger("anet-switcher.migrate-docker")


def migrate_one_host(cfg: dict, host: str, *, dry_run: bool = False) -> dict[str, Any]:
    """
    systemd → docker на одной ноде:
    бэкап → stop unit → layout compose/config → up -d → disable unit → host_runtime=docker.
    При ошибке после stop: попытка отката (compose stop + systemctl start).
    """
    h = (host or "").strip()
    steps: list[dict[str, Any]] = []
    install_dir = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    bin_name = (cfg.get("anet_server_binary_name") or "anet-server").strip()
    svc = (cfg.get("anet_server_service_name") or "anet-server").strip()
    toml_name = (cfg.get("anet_server_bootstrap_server_toml_name") or "server.toml").strip()
    remote_toml = f"{install_dir}/{toml_name}"
    remote_bin = f"{install_dir}/{bin_name}"
    cdir = compose_dir(cfg)
    cfg_dir = compose_config_dir(cfg)
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    tmo = min(timeout, 300.0)
    backup_root = f"{install_dir}/.anet-migrate-backup-{int(time.time())}"

    def step(name: str, **kw: Any) -> None:
        steps.append({"step": name, **kw})

    if host_server_runtime(cfg, h) == "docker":
        return {
            "host": h,
            "ok": True,
            "skipped": True,
            "message": "уже server_runtime=docker",
            "steps": steps,
            "runtime": "docker",
        }

    probe_cmd = (
        f"command -v docker >/dev/null && echo DOCKER=1 || echo DOCKER=0; "
        f"test -f {shlex.quote(remote_bin)} && echo BIN=1 || echo BIN=0; "
        f"test -f {shlex.quote(remote_toml)} && echo TOML=1 || echo TOML=0"
    )
    try:
        code, out, err = run_remote_command(h, ssh_port, user, key_path, probe_cmd, tmo)
    except Exception as e:
        return {"host": h, "ok": False, "error": str(e), "steps": steps}
    text = (out or "") + "\n" + (err or "")
    step("probe", exit_code=code, output=text.strip()[:500])
    if "DOCKER=0" in text:
        return {"host": h, "ok": False, "error": "на ноде нет docker", "steps": steps}
    if "BIN=0" in text:
        return {"host": h, "ok": False, "error": f"нет бинарника {remote_bin}", "steps": steps}
    if "TOML=0" in text:
        return {"host": h, "ok": False, "error": f"нет {remote_toml}", "steps": steps}

    if dry_run:
        step("plan", backup=backup_root, compose_dir=cdir, config_dir=cfg_dir, disable_unit=svc)
        return {"host": h, "ok": True, "dry_run": True, "steps": steps, "runtime_after": "docker"}

    stopped_unit = False
    compose_up = False
    try:
        bak = (
            f"mkdir -p {shlex.quote(backup_root)} "
            f"&& cp -a {shlex.quote(remote_toml)} {shlex.quote(backup_root + '/')} "
            f"&& cp -a {shlex.quote(remote_bin)} {shlex.quote(backup_root + '/')} "
            f"&& UNIT=/etc/systemd/system/{svc}.service; "
            f"if [ -f \"$UNIT\" ]; then cp -a \"$UNIT\" {shlex.quote(backup_root + '/')}; fi"
        )
        code, out, err = run_remote_command(h, ssh_port, user, key_path, bak, tmo)
        step("backup", ok=code == 0, exit_code=code, path=backup_root)
        if code != 0:
            return {
                "host": h,
                "ok": False,
                "error": (err or out or "backup failed").strip(),
                "steps": steps,
            }

        code, out, err = run_remote_command(
            h, ssh_port, user, key_path, f"systemctl stop {shlex.quote(svc)}", tmo
        )
        step("stop_systemd", ok=code == 0, exit_code=code, stderr=(err or "")[:300])
        if code != 0:
            return {
                "host": h,
                "ok": False,
                "error": (err or out or f"systemctl stop exit {code}").strip(),
                "steps": steps,
            }
        stopped_unit = True

        prep = (
            f"mkdir -p {shlex.quote(cdir)} {shlex.quote(cfg_dir)} "
            f"&& cp -a {shlex.quote(remote_toml)} {shlex.quote(cfg_dir + '/' + toml_name)}"
        )
        code, out, err = run_remote_command(h, ssh_port, user, key_path, prep, tmo)
        step("layout", ok=code == 0, exit_code=code)
        if code != 0:
            raise RuntimeError((err or out or "layout failed").strip())

        compose_body = builtin_compose_yml(cfg)
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
            tf.write(compose_body)
            local_c = Path(tf.name)
        try:
            sftp_put_file(
                h, ssh_port, user, key_path, local_c, f"{cdir}/compose.yml", min(tmo, 120.0), mode=0o644
            )
        finally:
            local_c.unlink(missing_ok=True)
        step("compose_uploaded", path=f"{cdir}/compose.yml")

        up_cmd = docker_compose_cmd(cfg, "up", "-d", "--pull", "missing")
        code, out, err = run_remote_command(h, ssh_port, user, key_path, up_cmd, tmo)
        step("compose_up", ok=code == 0, exit_code=code, stderr=(err or "")[:400])
        if code != 0:
            raise RuntimeError((err or out or "docker compose up failed").strip())
        compose_up = True

        dis = (
            f"systemctl disable {shlex.quote(svc)} 2>/dev/null || true; "
            f"systemctl mask {shlex.quote(svc)} 2>/dev/null || true"
        )
        code, out, err = run_remote_command(h, ssh_port, user, key_path, dis, tmo)
        step("disable_unit", ok=True, exit_code=code)

        rt_set = set_host_runtime(cfg, h, "docker")
        step("set_runtime", runtime="docker", ok=bool(rt_set.get("ok")), error=rt_set.get("error"))
        if not rt_set.get("ok"):
            raise RuntimeError(
                f"compose поднят, но host_runtime не записан: {rt_set.get('error') or 'set_host_runtime failed'}"
            )

        return {
            "host": h,
            "ok": True,
            "steps": steps,
            "runtime": "docker",
            "backup": backup_root,
        }
    except Exception as e:
        log.exception("migrate %s: %s", h, e)
        rb_steps: list[dict[str, Any]] = []
        try:
            if compose_up:
                run_remote_command(h, ssh_port, user, key_path, docker_compose_cmd(cfg, "stop"), tmo)
                rb_steps.append({"step": "rollback_compose_stop"})
            if stopped_unit:
                run_remote_command(
                    h,
                    ssh_port,
                    user,
                    key_path,
                    f"systemctl unmask {shlex.quote(svc)} 2>/dev/null || true",
                    tmo,
                )
                code, out, err = run_remote_command(
                    h, ssh_port, user, key_path, f"systemctl start {shlex.quote(svc)}", tmo
                )
                rb_steps.append({"step": "rollback_systemd_start", "ok": code == 0})
            set_host_runtime(cfg, h, "systemd")
        except Exception as rb_e:
            rb_steps.append({"step": "rollback_error", "error": str(rb_e)})
        return {"host": h, "ok": False, "error": str(e), "steps": steps, "rollback": rb_steps}


def run_migrate_to_docker(
    cfg: dict,
    hosts: list[str] | None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """hosts=None — все хосты из servers; иначе список IP/имён (как в POST /servers/restart)."""
    allowed = sorted(hosts_from_servers(list(cfg.get("servers") or [])))
    if not allowed:
        return {"ok": False, "error": "список servers пуст", "results": []}
    if hosts is None:
        targets = allowed
    else:
        req = [h.strip() for h in hosts if h and str(h).strip()]
        if not req:
            return {"ok": False, "error": "список hosts пуст", "error_code": "hosts_empty", "results": []}
        bad = [h for h in req if h not in allowed]
        if bad:
            return {
                "ok": False,
                "error": f"хост не из конфига servers: {bad}",
                "error_code": "host_not_in_servers",
                "results": [],
            }
        targets = req

    results = [migrate_one_host(cfg, h, dry_run=dry_run) for h in targets]
    return {"ok": all(bool(r.get("ok")) for r in results), "dry_run": bool(dry_run), "results": results}
