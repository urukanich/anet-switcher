# -*- coding: utf-8 -*-
"""Одноразовая выдача SSH-ключа на ноду по паролю (аналог ssh-copy-id)."""
from __future__ import annotations

import logging
import posixpath
from pathlib import Path

import paramiko

log = logging.getLogger("anet-switcher.ssh-password")


def append_pubkey_to_authorized_keys(
    host: str,
    port: int,
    username: str,
    password: str,
    pubkey_line: str,
    timeout: float = 60.0,
) -> None:
    """Добавляет одну строку openssh authorized_keys на удалённом хосте (создаёт ~/.ssh при необходимости)."""
    h = (host or "").strip()
    u = (username or "").strip() or "root"
    pw = password or ""
    if not h or not pw:
        raise ValueError("host и password обязательны")
    pub = (pubkey_line or "").strip()
    if not pub:
        raise ValueError("пустой публичный ключ")
    if not pub.endswith("\n"):
        pub = pub + "\n"

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    tmo = min(float(max(10, timeout)), 120.0)
    client.connect(
        hostname=h,
        port=int(port),
        username=u,
        password=pw,
        timeout=min(30.0, tmo),
        allow_agent=False,
        look_for_keys=False,
        banner_timeout=15,
    )
    try:
        stdin, stdout, stderr = client.exec_command("printf %s \"$HOME\"", timeout=15)
        home = (stdout.read().decode("utf-8", errors="replace") or "").strip() or (
            "/root" if u == "root" else f"/home/{u}"
        )
        ak = posixpath.join(home, ".ssh", "authorized_keys")
        sftp = client.open_sftp()
        try:
            try:
                with sftp.open(ak, "r") as rf:
                    existing = rf.read().decode("utf-8", errors="replace")
            except (IOError, OSError, FileNotFoundError):
                existing = ""
            lines = [ln.strip() for ln in existing.splitlines() if ln.strip()]
            new_line = pub.rstrip("\n")
            if any(ln == new_line for ln in lines):
                return
            for cmd in (
                f"mkdir -p {posixpath.join(home, '.ssh')}",
                f"chmod 700 {posixpath.join(home, '.ssh')}",
            ):
                stdin, stdout, stderr = client.exec_command(cmd, timeout=30)
                if stdout.channel.recv_exit_status() != 0:
                    err = stderr.read().decode("utf-8", errors="replace")
                    raise RuntimeError(f"ssh setup: {cmd!r}: {err}")
            with sftp.open(ak, "a") as wf:
                wf.write(pub if pub.endswith("\n") else pub + "\n")
            stdin, stdout, stderr = client.exec_command(f"chmod 600 {ak}", timeout=15)
            if stdout.channel.recv_exit_status() != 0:
                err = stderr.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"chmod authorized_keys: {err}")
        finally:
            try:
                sftp.close()
            except Exception:
                pass
    finally:
        client.close()


def load_ssh_pubkey_line(cfg: dict) -> str:
    """Содержимое .pub для ssh_key_path из конфига."""
    kp = (cfg.get("ssh_key_path") or "").strip()
    if not kp:
        raise ValueError("не задан ssh_key_path — нужен ключ для копирования на сервер")
    key_path = Path(kp).expanduser()
    pub_path = key_path.with_name(key_path.name + ".pub")
    if not pub_path.is_file():
        raise FileNotFoundError(f"нет файла публичного ключа: {pub_path}")
    line = pub_path.read_text(encoding="utf-8", errors="replace").strip()
    if not line or line.startswith("#"):
        raise ValueError(f"пустой или некорректный pubkey: {pub_path}")
    return line + "\n" if not line.endswith("\n") else line
