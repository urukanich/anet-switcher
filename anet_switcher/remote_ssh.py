"""Удалённое выполнение команд по SSH (управление ANet-серверами)."""

from __future__ import annotations

import logging
import shlex
import time
from collections.abc import Callable
from pathlib import Path

import paramiko

from anet_switcher.checker import parse_address

log = logging.getLogger("anet-switcher.remote")


def hosts_from_servers(servers: list[str]) -> set[str]:
    """Множество host из записей `host:port` в конфиге."""
    out: set[str] = set()
    for s in servers or []:
        s = (s or "").strip()
        if not s:
            continue
        host, _ = parse_address(s)
        if host:
            out.add(host)
    return out


def host_allowed(host: str, servers: list[str]) -> bool:
    h = (host or "").strip()
    return bool(h) and h in hosts_from_servers(servers)


def command_to_shell_string(command: str | list[str]) -> str:
    """Строка для удалённого shell: список — через shlex.join, строка — как есть."""
    if isinstance(command, list):
        if not command:
            return ""
        return shlex.join([str(x) for x in command])
    return str(command).strip()


def exec_allowed(command: str | list[str], prefixes: list[str]) -> bool:
    """Если prefixes пуст — разрешено всё; иначе команда точно равна префиксу или начинается с «префикс + пробел»."""
    if not prefixes:
        return True
    sig = command_to_shell_string(command).strip()
    if not sig:
        return False
    for p in prefixes:
        p = (p or "").strip()
        if not p:
            continue
        if sig == p or sig.startswith(p + " ") or sig.startswith(p + "\t"):
            return True
    return False


def run_remote_command(
    host: str,
    port: int,
    username: str,
    key_path: str | None,
    command: str | list[str],
    timeout: float,
) -> tuple[int, str, str]:
    """
    Выполняет команду по SSH. Возвращает (exit_code, stdout, stderr).
    Бросает исключение при ошибке подключения или таймауте.
    """
    cmd = command_to_shell_string(command)
    if not cmd:
        raise ValueError("пустая команда")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.load_system_host_keys()
    except OSError:
        pass

    connect_kw: dict = {
        "hostname": host,
        "port": port,
        "username": username,
        "timeout": min(30.0, float(timeout)),
        "allow_agent": True,
        "look_for_keys": True,
    }
    if key_path:
        p = Path(key_path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"SSH-ключ не найден: {p}")
        connect_kw["key_filename"] = str(p)

    client.connect(**connect_kw)
    try:
        stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
        stdin.close()
        out_b = stdout.read()
        err_b = stderr.read()
        exit_code = stdout.channel.recv_exit_status()
        return (
            int(exit_code),
            out_b.decode("utf-8", errors="replace"),
            err_b.decode("utf-8", errors="replace"),
        )
    finally:
        client.close()


def run_remote_command_bytes(
    host: str,
    port: int,
    username: str,
    key_path: str | None,
    command: str | list[str],
    timeout: float,
    *,
    via_iface: str | None = None,
) -> tuple[int, bytes, bytes]:
    """Как run_remote_command, но stdout/stderr без декодирования (для бинарного потока)."""
    from anet_switcher.checker import normalize_probe_via_iface, open_tcp_via_iface

    cmd = command_to_shell_string(command)
    if not cmd:
        raise ValueError("пустая команда")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.load_system_host_keys()
    except OSError:
        pass

    connect_timeout = min(30.0, float(timeout))
    connect_kw: dict = {
        "hostname": host,
        "port": port,
        "username": username,
        "timeout": connect_timeout,
        "allow_agent": True,
        "look_for_keys": True,
    }
    if key_path:
        p = Path(key_path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"SSH-ключ не найден: {p}")
        connect_kw["key_filename"] = str(p)

    sock = None
    iface = normalize_probe_via_iface(via_iface)
    if iface:
        sock = open_tcp_via_iface(host, port, timeout=connect_timeout, via_iface=iface)
        connect_kw["sock"] = sock
        connect_kw["timeout"] = connect_timeout

    try:
        client.connect(**connect_kw)
        try:
            stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
            stdin.close()
            out_b = stdout.read()
            err_b = stderr.read()
            exit_code = stdout.channel.recv_exit_status()
            return (int(exit_code), out_b, err_b)
        finally:
            client.close()
    except Exception:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        raise


def systemd_remote_action(
    host: str,
    port: int,
    username: str,
    key_path: str | None,
    service_name: str,
    action: str,
    timeout: float,
) -> tuple[int, str, str]:
    """action: start | stop | restart"""
    action = (action or "").strip().lower()
    if action not in ("start", "stop", "restart"):
        raise ValueError("action должен быть start, stop или restart")
    svc = (service_name or "").strip()
    if not svc:
        raise ValueError("пустое имя сервиса")
    cmd = f"systemctl {action} {shlex.quote(svc)}"
    log.info("SSH %s: %s", host, cmd)
    return run_remote_command(host, port, username, key_path, cmd, timeout)


def _ssh_client_connect(
    host: str,
    port: int,
    username: str,
    key_path: str | None,
    timeout: float,
) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.load_system_host_keys()
    except OSError:
        pass
    connect_kw: dict = {
        "hostname": host,
        "port": port,
        "username": username,
        "timeout": min(30.0, float(timeout)),
        "allow_agent": True,
        "look_for_keys": True,
    }
    if key_path:
        p = Path(key_path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"SSH-ключ не найден: {p}")
        connect_kw["key_filename"] = str(p)
    client.connect(**connect_kw)
    return client


def _sftp_put_callback(
    host: str,
    remote_path: str,
    total: int,
    progress_hook: Callable[[int, int], None] | None = None,
):
    """Лог раз в ~30 с + опциональный hook для API статуса (не чаще ~1 с)."""
    last_log = [0.0]
    last_hook = [0.0]

    def cb(transferred: int, t: int) -> None:
        now = time.monotonic()
        denom = t if t > 0 else total
        if now - last_log[0] >= 30.0:
            pct = f"{100 * transferred // denom}%" if denom else "?"
            log.info(
                "SFTP %s:%s прогресс %s / %s байт (%s)",
                host,
                remote_path,
                transferred,
                denom or total,
                pct,
            )
            last_log[0] = now
        if progress_hook is not None:
            done = bool(denom and transferred >= denom)
            if done or now - last_hook[0] >= 1.0:
                progress_hook(transferred, denom or total)
                last_hook[0] = now

    return cb


def sftp_put_file(
    host: str,
    port: int,
    username: str,
    key_path: str | None,
    local_path: Path,
    remote_path: str,
    timeout: float,
    mode: int = 0o755,
    progress_hook: Callable[[int, int], None] | None = None,
) -> None:
    """Загрузка файла по SFTP. Создаёт родительские каталоги на удалённой стороне при необходимости."""
    client = _ssh_client_connect(host, port, username, key_path, timeout)
    try:
        sftp = client.open_sftp()
        try:
            parent = str(Path(remote_path).parent)
            if parent and parent != ".":
                parts = parent.strip("/").split("/")
                cur = ""
                for part in parts:
                    if not part:
                        continue
                    cur = f"{cur}/{part}" if cur else f"/{part}"
                    try:
                        sftp.stat(cur)
                    except OSError:
                        try:
                            sftp.mkdir(cur)
                        except OSError:
                            pass
            sz = local_path.stat().st_size
            log.info("SFTP начало %s -> %s:%s (%s байт)", local_path, host, remote_path, sz)
            sftp.put(
                str(local_path),
                remote_path,
                callback=_sftp_put_callback(host, remote_path, sz, progress_hook),
            )
            sftp.chmod(remote_path, mode)
        finally:
            sftp.close()
    finally:
        client.close()
    log.info("SFTP put %s -> %s:%s", local_path, host, remote_path)
