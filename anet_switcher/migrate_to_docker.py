"""Миграция удалённого anet-server с systemd на Docker Compose."""

from __future__ import annotations

import logging
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any

from anet_switcher.remote_ssh import hosts_from_servers, run_remote_command, sftp_put_file
from anet_switcher.server_config_db import set_host_runtime
from anet_switcher.server_runtime import (
    builtin_compose_yml,
    compose_config_dir,
    compose_dir,
    docker_compose_cmd,
    host_server_runtime,
)

log = logging.getLogger("anet-switcher.migrate-docker")

# Ubuntu/Debian only. Opt-in через install_docker=true (apt + Docker apt repo).
_INSTALL_DOCKER_SCRIPT = r"""#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

need_docker=0
need_compose=0
command -v docker >/dev/null 2>&1 || need_docker=1
if command -v docker >/dev/null 2>&1; then
  docker compose version >/dev/null 2>&1 || need_compose=1
else
  need_compose=1
fi

if [[ "$need_docker" -eq 0 && "$need_compose" -eq 0 ]]; then
  echo "DOCKER_COMPOSE_OK"
  docker --version || true
  docker compose version || true
  exit 0
fi

if [[ ! -f /etc/os-release ]]; then
  echo "UNSUPPORTED_OS: no /etc/os-release" >&2
  exit 1
fi
# shellcheck disable=SC1091
. /etc/os-release
case "${ID:-}" in
  ubuntu|debian) ;;
  *)
    echo "UNSUPPORTED_OS: ${ID:-unknown} (only ubuntu/debian)" >&2
    exit 1
    ;;
esac

apt-get update -qq
apt-get install -y -qq ca-certificates curl

install_compose_from_apt() {
  if apt-cache show docker-compose-v2 >/dev/null 2>&1; then
    apt-get install -y -qq docker-compose-v2
    return 0
  fi
  if apt-cache show docker-compose-plugin >/dev/null 2>&1; then
    apt-get install -y -qq docker-compose-plugin
    return 0
  fi
  return 1
}

if [[ "$need_compose" -eq 1 && "$need_docker" -eq 0 ]]; then
  if install_compose_from_apt; then
    need_compose=0
  fi
fi

if [[ "$need_docker" -eq 1 ]]; then
  install -m 0755 -d /etc/apt/keyrings
  if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
    curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
  fi
  ARCH=$(dpkg --print-architecture)
  CODENAME="${VERSION_CODENAME:-}"
  if [[ -z "$CODENAME" ]]; then
    echo "UNSUPPORTED_OS: empty VERSION_CODENAME" >&2
    exit 1
  fi
  echo "deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  systemctl enable --now docker
  need_compose=0
fi

if ! docker compose version >/dev/null 2>&1; then
  if ! install_compose_from_apt; then
    echo "COMPOSE_INSTALL_FAILED" >&2
    exit 1
  fi
fi

docker --version
docker compose version
echo INSTALL_OK
"""


def _parse_probe(text: str) -> dict[str, bool]:
    t = text or ""
    return {
        "docker": "DOCKER=1" in t,
        "compose": "COMPOSE=1" in t,
        "bin": "BIN=1" in t,
        "toml": "TOML=1" in t,
    }


def _probe_cmd(remote_bin: str, remote_toml: str) -> str:
    return (
        f"command -v docker >/dev/null && echo DOCKER=1 || echo DOCKER=0; "
        f"docker compose version >/dev/null 2>&1 && echo COMPOSE=1 || echo COMPOSE=0; "
        f"test -f {shlex.quote(remote_bin)} && echo BIN=1 || echo BIN=0; "
        f"test -f {shlex.quote(remote_toml)} && echo TOML=1 || echo TOML=0"
    )


def _ensure_docker_compose(
    cfg: dict,
    host: str,
    *,
    ssh_port: int,
    user: str,
    key_path: str | None,
    timeout: float,
    install_docker: bool,
    dry_run: bool,
    steps: list[dict[str, Any]],
    probe: dict[str, bool],
) -> dict[str, Any] | None:
    """
    None — docker+compose готовы (или dry_run спланировал install).
    dict — ошибка для return из migrate_one_host.
    """
    if probe["docker"] and probe["compose"]:
        return None

    missing = []
    if not probe["docker"]:
        missing.append("docker")
    if not probe["compose"]:
        missing.append("docker compose")
    miss = "+".join(missing)

    if not install_docker:
        return {
            "host": host,
            "ok": False,
            "error": (
                f"на ноде нет {miss}. "
                "Передайте install_docker=true (Ubuntu/Debian: apt install CE/compose) "
                "или поставьте вручную, затем повторите migrate."
            ),
            "error_code": "docker_or_compose_missing",
            "steps": steps,
        }

    if dry_run:
        steps.append(
            {
                "step": "plan_install_docker",
                "missing": missing,
                "note": "при live-миграции будет remote apt install (ubuntu/debian)",
            }
        )
        return None

    remote_script = f"/tmp/anet-install-docker-{int(time.time())}.sh"
    with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
        tf.write(_INSTALL_DOCKER_SCRIPT)
        local_script = Path(tf.name)
    try:
        sftp_put_file(
            host,
            ssh_port,
            user,
            key_path,
            local_script,
            remote_script,
            min(timeout, 120.0),
            mode=0o700,
        )
    finally:
        local_script.unlink(missing_ok=True)

    install_tmo = max(timeout, 600.0)
    code, out, err = run_remote_command(
        host,
        ssh_port,
        user,
        key_path,
        f"bash {shlex.quote(remote_script)}; ec=$?; rm -f {shlex.quote(remote_script)}; exit $ec",
        install_tmo,
    )
    text = ((out or "") + "\n" + (err or "")).strip()
    steps.append(
        {
            "step": "install_docker",
            "ok": code == 0 and "INSTALL_OK" in text,
            "exit_code": code,
            "output": text[-800:],
        }
    )
    if code != 0 or "INSTALL_OK" not in text:
        return {
            "host": host,
            "ok": False,
            "error": (err or out or "install docker/compose failed").strip()[:500],
            "error_code": "docker_install_failed",
            "steps": steps,
        }
    return None


def migrate_one_host(
    cfg: dict,
    host: str,
    *,
    dry_run: bool = False,
    install_docker: bool = False,
) -> dict[str, Any]:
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

    probe_cmd = _probe_cmd(remote_bin, remote_toml)
    try:
        code, out, err = run_remote_command(h, ssh_port, user, key_path, probe_cmd, tmo)
    except Exception as e:
        return {"host": h, "ok": False, "error": str(e), "steps": steps}
    text = (out or "") + "\n" + (err or "")
    probe = _parse_probe(text)
    step("probe", exit_code=code, output=text.strip()[:500], **{f"has_{k}": v for k, v in probe.items()})

    ensure_err = _ensure_docker_compose(
        cfg,
        h,
        ssh_port=ssh_port,
        user=user,
        key_path=key_path,
        timeout=tmo,
        install_docker=bool(install_docker),
        dry_run=bool(dry_run),
        steps=steps,
        probe=probe,
    )
    if ensure_err:
        return ensure_err

    if not dry_run and install_docker and (not probe["docker"] or not probe["compose"]):
        code2, out2, err2 = run_remote_command(h, ssh_port, user, key_path, probe_cmd, tmo)
        text2 = (out2 or "") + "\n" + (err2 or "")
        probe = _parse_probe(text2)
        step(
            "probe_after_install",
            exit_code=code2,
            output=text2.strip()[:500],
            **{f"has_{k}": v for k, v in probe.items()},
        )
        if not probe["docker"] or not probe["compose"]:
            return {
                "host": h,
                "ok": False,
                "error": "после install_docker всё ещё нет docker и/или docker compose",
                "error_code": "docker_or_compose_missing",
                "steps": steps,
            }

    if not probe["bin"]:
        return {"host": h, "ok": False, "error": f"нет бинарника {remote_bin}", "steps": steps}
    if not probe["toml"]:
        return {"host": h, "ok": False, "error": f"нет {remote_toml}", "steps": steps}

    if dry_run:
        step(
            "plan",
            backup=backup_root,
            compose_dir=cdir,
            config_dir=cfg_dir,
            disable_unit=svc,
            install_docker=bool(install_docker),
        )
        return {"host": h, "ok": True, "dry_run": True, "steps": steps, "runtime_after": "docker"}

    # Live path: require bin/toml (already checked)
    stopped_unit = False
    compose_up = False
    try:
        bak = (
            f"mkdir -p {shlex.quote(backup_root)} "
            f"&& cp -a {shlex.quote(remote_toml)} {shlex.quote(backup_root + '/')} "
            f"&& cp -a {shlex.quote(remote_bin)} {shlex.quote(backup_root + '/')} "
            f"&& UNIT=/etc/systemd/system/{svc}.service; "
            f'if [ -f "$UNIT" ]; then cp -a "$UNIT" {shlex.quote(backup_root + "/")}; fi'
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

        code, out, err = run_remote_command(h, ssh_port, user, key_path, f"systemctl stop {shlex.quote(svc)}", tmo)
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
            sftp_put_file(h, ssh_port, user, key_path, local_c, f"{cdir}/compose.yml", min(tmo, 120.0), mode=0o644)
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
    install_docker: bool = False,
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

    results = [migrate_one_host(cfg, h, dry_run=dry_run, install_docker=install_docker) for h in targets]
    return {
        "ok": all(bool(r.get("ok")) for r in results),
        "dry_run": bool(dry_run),
        "install_docker": bool(install_docker),
        "results": results,
    }
