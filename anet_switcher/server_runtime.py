"""Runtime удалённого anet-server: systemd | docker (per-host + глобальный default)."""

from __future__ import annotations

import logging
import shlex
from typing import Any

from anet_switcher.remote_ssh import run_remote_command, systemd_remote_action

log = logging.getLogger("anet-switcher.server-runtime")


def normalize_server_runtime(raw: str | None) -> str:
    p = (raw or "systemd").strip().lower()
    if p not in ("systemd", "docker"):
        return "systemd"
    return p


def default_server_runtime(cfg: dict) -> str:
    return normalize_server_runtime(cfg.get("server_runtime"))


def host_server_runtime(cfg: dict, host: str) -> str:
    """Per-host из SQLite host_runtime, иначе глобальный server_runtime."""
    h = (host or "").strip()
    if h and (cfg.get("anet_server_config_db") or "").strip():
        try:
            from anet_switcher.server_config_db import get_host_runtime

            stored = get_host_runtime(cfg, h)
            if stored:
                return normalize_server_runtime(stored)
        except Exception as e:
            log.debug("host_runtime %s: %s", h, e)
    return default_server_runtime(cfg)


def compose_dir(cfg: dict) -> str:
    d = (cfg.get("anet_server_compose_dir") or "").strip()
    if d:
        return d.rstrip("/")
    install = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    return f"{install}/compose"


def compose_project(cfg: dict) -> str:
    return (cfg.get("anet_server_docker_project") or "anet-server").strip() or "anet-server"


def docker_compose_cmd(cfg: dict, *args: str) -> str:
    """Строка shell: docker compose -p … -f …/compose.yml …"""
    cdir = compose_dir(cfg)
    proj = compose_project(cfg)
    yml = f"{cdir}/compose.yml"
    return f"docker compose -p {shlex.quote(proj)} -f {shlex.quote(yml)} " + " ".join(shlex.quote(a) for a in args)


def remote_server_action(
    cfg: dict,
    host: str,
    action: str,
    *,
    ssh_port: int,
    user: str,
    key_path: str | None,
    timeout: float,
    runtime: str | None = None,
) -> tuple[int, str, str]:
    """start|stop|restart удалённого anet-server по runtime хоста."""
    action = (action or "").strip().lower()
    if action not in ("start", "stop", "restart"):
        raise ValueError("action: start, stop или restart")
    rt = normalize_server_runtime(runtime or host_server_runtime(cfg, host))
    if rt == "docker":
        if action == "start":
            cmd = docker_compose_cmd(cfg, "up", "-d")
        elif action == "stop":
            cmd = docker_compose_cmd(cfg, "stop")
        else:
            cmd = docker_compose_cmd(cfg, "restart")
        log.info("SSH %s docker: %s", host, cmd)
        return run_remote_command(host, ssh_port, user, key_path, cmd, timeout)
    svc = (cfg.get("anet_server_service_name") or "anet-server").strip()
    return systemd_remote_action(host, ssh_port, user, key_path, svc, action, timeout)


def remote_probe_docker(
    cfg: dict, host: str, ssh_port: int, user: str, key_path: str | None, timeout: float
) -> dict[str, Any]:
    """Проверка Docker + compose на ноде."""
    cdir = compose_dir(cfg)
    yml = f"{cdir}/compose.yml"
    proj = compose_project(cfg)
    script = (
        "command -v docker >/dev/null && echo DOCKER=1 || echo DOCKER=0; "
        f"test -f {shlex.quote(yml)} && echo COMPOSE=1 || echo COMPOSE=0; "
        f"docker compose -p {shlex.quote(proj)} -f {shlex.quote(yml)} ps -q 2>/dev/null | head -1 | "
        "grep -q . && echo RUNNING=1 || echo RUNNING=0"
    )
    try:
        code, out, err = run_remote_command(host, ssh_port, user, key_path, script, timeout)
        text = (out or "") + "\n" + (err or "")
        return {
            "ok": code == 0,
            "docker_ok": "DOCKER=1" in text,
            "compose_file": "COMPOSE=1" in text,
            "container_running": "RUNNING=1" in text,
            "runtime": host_server_runtime(cfg, host),
        }
    except Exception as e:
        return {
            "ok": False,
            "docker_ok": False,
            "compose_file": False,
            "container_running": False,
            "runtime": host_server_runtime(cfg, host),
            "error": str(e),
        }


def builtin_compose_yml(cfg: dict, image: str = "debian:bookworm-slim") -> str:
    """
    Compose на ноде: бинарь с хоста (install_dir/anet-server) + config/server.toml.
    Обновление = SFTP бинарника + docker compose restart (без rebuild образа).
    """
    bin_name = (cfg.get("anet_server_binary_name") or "anet-server").strip() or "anet-server"
    # Current anet-server reads server.toml from cwd (no --config). TUN needs NET_ADMIN + /dev/net/tun.
    return f"""services:
  anet-server:
    image: {image}
    container_name: anet-server
    restart: unless-stopped
    network_mode: host
    cap_add:
      - NET_ADMIN
    devices:
      - /dev/net/tun:/dev/net/tun
    working_dir: /etc/anet-server
    volumes:
      - ../config:/etc/anet-server:ro
      - ../{bin_name}:/usr/local/bin/anet-server:ro
    command: ["/usr/local/bin/anet-server"]
"""


def compose_config_dir(cfg: dict) -> str:
    """Каталог с server.toml на ноде (рядом с compose)."""
    install = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    # compose_dir default = install/compose → config = install/config
    cdir = compose_dir(cfg)
    parent = cdir.rsplit("/", 1)[0] if "/" in cdir else install
    return f"{parent}/config"


def server_toml_name(cfg: dict) -> str:
    name = (cfg.get("anet_server_bootstrap_server_toml_name") or "server.toml").strip() or "server.toml"
    return name


def docker_server_toml_path(cfg: dict) -> str:
    """Путь server.toml, который монтирует compose (config/)."""
    return f"{compose_config_dir(cfg).rstrip('/')}/{server_toml_name(cfg)}"


def sync_docker_server_toml_cmd(cfg: dict, source_toml: str) -> str:
    """
    После записи legacy install_dir/server.toml скопировать в config/ для контейнера.
    Не ломает systemd: на systemd-нодах команду не вызывают.
    """
    cfg_dir = compose_config_dir(cfg)
    dest = docker_server_toml_path(cfg)
    src = (source_toml or "").strip()
    return f"mkdir -p {shlex.quote(cfg_dir)} && cp -a {shlex.quote(src)} {shlex.quote(dest)}"
