# -*- coding: utf-8 -*-
"""
Первичная установка anet-server на ноду по SSH: бинарник из GitHub, anet.tag, server.toml, systemd unit.
Не использует SQLite — шаблон server.toml задаётся файлом в конфиге или минимальный встроенный текст.
"""
from __future__ import annotations

import logging
import re
import shlex
import tempfile
from pathlib import Path
from typing import Any, Literal

from remote_ssh import run_remote_command, sftp_put_file, systemd_remote_action
from updates import invalidate_github_release_cache, normalize_tag
from updates_apply import (
    asset_browser_url,
    detect_linux_zip_arch,
    download_to_path,
    extract_zip_entry_named,
    fetch_github_release_json,
)

log = logging.getLogger("anet-switcher.bootstrap")

IfPresent = Literal["fail", "skip", "reinstall"]


def _render_placeholders(template: str, mapping: dict[str, str]) -> str:
    out = template
    for k, v in mapping.items():
        out = out.replace("{" + k + "}", v)
    return out


def _default_server_toml(anet_listen: str) -> str:
    import json

    return (
        "# Сгенерировано anet-switcher bootstrap — проверьте секреты и параметры.\n"
        "[main]\n"
        f"listen = {json.dumps((anet_listen or '').strip())}\n"
    )


def _builtin_unit_file(install_dir: str, binary_name: str, service_name: str) -> str:
    """Минимальный unit; пути без пробелов предпочтительны (иначе правьте unit-шаблон в конфиге)."""
    exe = f"{install_dir.rstrip('/')}/{binary_name}"
    return (
        "[Unit]\n"
        f"Description=ANet Server ({service_name})\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={install_dir}\n"
        f"ExecStart={exe}\n"
        "Restart=on-failure\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def _load_text_template(cfg: dict, key: str, default_fn) -> str:
    path = (cfg.get(key) or "").strip()
    if not path:
        return default_fn()
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"файл шаблона не найден: {p}")
    return p.read_text(encoding="utf-8", errors="replace")


def _listen_port(anet_listen: str) -> int:
    s = (anet_listen or "").strip()
    if ":" in s:
        try:
            return int(s.rsplit(":", 1)[-1])
        except ValueError:
            pass
    return 8443


def _suggest_servers_entry(ssh_host: str, anet_listen: str) -> str:
    return f"{ssh_host}:{_listen_port(anet_listen)}"


def _systemd_unit_path(service_name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9@._-]+", service_name or ""):
        raise ValueError(f"недопустимое имя systemd-сервиса: {service_name!r}")
    return f"/etc/systemd/system/{service_name}.service"


def remote_probe_installed(
    host: str,
    ssh_port: int,
    user: str,
    key_path: str | None,
    install_dir: str,
    bin_name: str,
    service_name: str,
    timeout: float,
) -> dict[str, bool]:
    """По SSH: есть ли бинарник и unit-файл."""
    bin_path = f"{install_dir.rstrip('/')}/{bin_name}"
    unit = _systemd_unit_path(service_name)
    cmd = (
        f"test -f {shlex.quote(bin_path)} && echo BIN=1 || echo BIN=0; "
        f"test -f {shlex.quote(unit)} && echo UNIT=1 || echo UNIT=0"
    )
    code, out, err = run_remote_command(host, ssh_port, user, key_path, cmd, timeout)
    text = f"{out}\n{err}"
    has_bin = "BIN=1" in text
    has_unit = "UNIT=1" in text
    return {"has_binary": has_bin, "has_unit": has_unit, "probe_ok": code == 0}


def _bootstrap_host_allowlisted(cfg: dict, host: str, servers: list[str]) -> bool:
    from remote_ssh import hosts_from_servers

    h = (host or "").strip()
    allow = [str(x).strip() for x in (cfg.get("anet_server_bootstrap_host_allowlist") or []) if str(x).strip()]
    if not allow:
        return True
    if h in allow:
        return True
    if h in hosts_from_servers(servers):
        return True
    return False


def bootstrap_one_host(
    cfg: dict,
    host: str,
    tag_name: str,
    ver_flat: str,
    local_server_binary: Path,
    anet_listen: str,
    if_present: IfPresent,
    dry_run: bool,
) -> dict[str, Any]:
    install_dir = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    bin_name = (cfg.get("anet_server_binary_name") or "anet-server").strip()
    svc = (cfg.get("anet_server_service_name") or "anet-server").strip()
    tag_file = (cfg.get("anet_server_version_file") or "").strip() or str(Path(install_dir) / "anet.tag")
    server_toml_name = (cfg.get("anet_server_bootstrap_server_toml_name") or "server.toml").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", server_toml_name):
        return {
            "host": host,
            "ok": False,
            "error": f"недопустимое имя server.toml: {server_toml_name!r}",
        }
    remote_toml = f"{install_dir.rstrip('/')}/{server_toml_name}"
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    tmo = min(timeout, 300.0)

    mapping = {
        "ssh_host": host,
        "anet_listen": anet_listen,
        "install_dir": install_dir,
        "binary_name": bin_name,
        "service_name": svc,
        "server_toml_remote_path": remote_toml,
    }

    try:
        server_tmpl = _load_text_template(
            cfg,
            "anet_server_bootstrap_server_toml_template",
            lambda: _default_server_toml(anet_listen),
        )
    except FileNotFoundError as e:
        return {"host": host, "ok": False, "error": str(e)}

    server_body = _render_placeholders(server_tmpl, mapping)

    try:
        unit_tmpl = _load_text_template(
            cfg,
            "anet_server_bootstrap_unit_template",
            lambda: _builtin_unit_file(install_dir, bin_name, svc),
        )
    except FileNotFoundError as e:
        return {"host": host, "ok": False, "error": str(e)}

    unit_body = _render_placeholders(unit_tmpl, mapping)
    unit_path = _systemd_unit_path(svc)

    probe = remote_probe_installed(host, ssh_port, user, key_path, install_dir, bin_name, svc, tmo)
    has_any = probe["has_binary"] or probe["has_unit"]

    if if_present == "fail" and has_any:
        return {
            "host": host,
            "ok": False,
            "error": "уже есть бинарник и/или unit (if_present=fail); используйте skip или reinstall",
            "http_status": 409,
            "probe": probe,
        }
    if if_present == "skip" and probe["has_binary"] and probe["has_unit"]:
        return {
            "host": host,
            "ok": True,
            "skipped": True,
            "message": "бинарник и unit уже существуют",
            "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
            "probe": probe,
        }

    if dry_run:
        return {
            "host": host,
            "ok": True,
            "dry_run": True,
            "install_dir": install_dir,
            "remote_binary": f"{install_dir}/{bin_name}",
            "remote_server_toml": remote_toml,
            "remote_unit": unit_path,
            "server_toml_bytes": len(server_body.encode("utf-8")),
            "unit_bytes": len(unit_body.encode("utf-8")),
            "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
            "probe": probe,
        }

    if if_present == "reinstall" and has_any:
        code, _, e = systemd_remote_action(host, ssh_port, user, key_path, svc, "stop", tmo)
        if code != 0:
            log.warning("bootstrap reinstall: stop %s на %s: %s", svc, host, e)

    try:
        code, _, e2 = run_remote_command(
            host, ssh_port, user, key_path, f"mkdir -p {shlex.quote(install_dir)}", tmo
        )
        if code != 0:
            return {"host": host, "ok": False, "error": (e2 or f"mkdir exit {code}").strip()}

        remote_new = f"{install_dir}/{bin_name}.new"
        sftp_put_file(host, ssh_port, user, key_path, local_server_binary, remote_new, tmo, mode=0o755)
        mv_cmd = (
            f"mv -f {shlex.quote(remote_new)} {shlex.quote(f'{install_dir}/{bin_name}')} "
            f"&& chmod 755 {shlex.quote(f'{install_dir}/{bin_name}')}"
        )
        code, out, err = run_remote_command(host, ssh_port, user, key_path, mv_cmd, tmo)
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or f"mv binary exit {code}").strip()}

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
            tf.write(tag_name.strip() + "\n")
            tpath = Path(tf.name)
        try:
            sftp_put_file(host, ssh_port, user, key_path, tpath, tag_file, min(tmo, 120.0), mode=0o644)
        finally:
            tpath.unlink(missing_ok=True)

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
            tf.write(server_body)
            spath = Path(tf.name)
        try:
            sftp_put_file(host, ssh_port, user, key_path, spath, remote_toml + ".new", min(tmo, 120.0), mode=0o644)
        finally:
            spath.unlink(missing_ok=True)
        code, out, err = run_remote_command(
            host,
            ssh_port,
            user,
            key_path,
            f"mv -f {shlex.quote(remote_toml + '.new')} {shlex.quote(remote_toml)}",
            tmo,
        )
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or f"mv server.toml exit {code}").strip()}

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
            tf.write(unit_body)
            upath = Path(tf.name)
        try:
            sftp_put_file(host, ssh_port, user, key_path, upath, unit_path + ".new", min(tmo, 120.0), mode=0o644)
        finally:
            upath.unlink(missing_ok=True)
        code, out, err = run_remote_command(
            host,
            ssh_port,
            user,
            key_path,
            f"mv -f {shlex.quote(unit_path + '.new')} {shlex.quote(unit_path)} "
            f"&& chmod 644 {shlex.quote(unit_path)}",
            tmo,
        )
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or f"mv unit exit {code}").strip()}

        code, out, err = run_remote_command(host, ssh_port, user, key_path, "systemctl daemon-reload", tmo)
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or "daemon-reload failed").strip()}

        code, out, err = run_remote_command(
            host, ssh_port, user, key_path, f"systemctl enable {shlex.quote(svc)}", tmo
        )
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or "systemctl enable failed").strip()}

        code, out, err = run_remote_command(
            host, ssh_port, user, key_path, f"systemctl start {shlex.quote(svc)}", tmo
        )
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or "systemctl start failed").strip()}

        return {
            "host": host,
            "ok": True,
            "tag": tag_name,
            "install_dir": install_dir,
            "binary": f"{install_dir}/{bin_name}",
            "server_toml": remote_toml,
            "unit": unit_path,
            "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
        }
    except Exception as e:
        log.exception("bootstrap %s: %s", host, e)
        return {"host": host, "ok": False, "error": str(e)}


def run_bootstrap(
    cfg: dict,
    hosts: list[str],
    version: str,
    anet_listen: str,
    if_present: IfPresent,
    dry_run: bool,
) -> dict[str, Any]:
    """
    hosts: список SSH-хостов (IP или DNS), не обязательно из servers.
    """
    servers = list(cfg.get("servers") or [])
    for h in hosts:
        if not _bootstrap_host_allowlisted(cfg, h, servers):
            return {
                "ok": False,
                "error": f"хост {h!r} не в anet_server_bootstrap_host_allowlist и не в servers",
                "error_code": "host_not_allowlisted",
                "tag": None,
                "results": [],
            }

    repo = (cfg.get("anet_github_repo") or "ZeroTworu/anet").strip()
    api_timeout = float(max(5, cfg.get("github_api_timeout_sec", 30)))
    dl_timeout = float(max(30, cfg.get("github_download_timeout_sec", 300)))
    token = (cfg.get("github_token") or "").strip() or None

    release, err = fetch_github_release_json(repo, version, token, api_timeout)
    if err or not release:
        return {"ok": False, "error": err or "нет данных релиза", "tag": None, "results": []}

    tag_name = (release.get("tag_name") or "").strip()
    if not tag_name:
        return {"ok": False, "error": "пустой tag_name в релизе", "tag": None, "results": []}
    ver_flat = normalize_tag(tag_name)
    srv_name = f"server_{ver_flat}.zip"
    url = asset_browser_url(release, srv_name)
    if not url:
        return {"ok": False, "error": f"нет asset {srv_name!r} в релизе", "tag": tag_name, "results": []}

    bin_remote_name = (cfg.get("anet_server_binary_name") or "anet-server").strip()
    arch = detect_linux_zip_arch(cfg)
    try:
        with tempfile.TemporaryDirectory(prefix="anet-switcher-bootstrap-") as td:
            zpath = Path(td) / srv_name
            download_to_path(url, zpath, token, dl_timeout)
            extract_zip_entry_named(zpath, bin_remote_name, Path(td) / bin_remote_name)
            local_bin = Path(td) / bin_remote_name
            results: list[dict[str, Any]] = []
            overall = True
            for h in hosts:
                r = bootstrap_one_host(
                    cfg, h.strip(), tag_name, ver_flat, local_bin, anet_listen, if_present, dry_run
                )
                results.append(r)
                if r.get("http_status") == 409:
                    overall = False
                elif not r.get("ok") and not r.get("skipped"):
                    overall = False
            out = {"ok": overall, "tag": tag_name, "results": results, "arch_zip": arch}
            if not dry_run and any(bool(r.get("ok")) and not r.get("skipped") for r in results):
                invalidate_github_release_cache()
            return out
    except Exception as e:
        log.exception("run_bootstrap: %s", e)
        return {"ok": False, "error": str(e), "tag": None, "results": []}
