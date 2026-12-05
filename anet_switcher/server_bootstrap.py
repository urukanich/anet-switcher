"""
Первичная установка anet-server на ноду по SSH: бинарник из GitHub, anet.tag, server.toml, systemd unit.
Greenfield: TLS и ключи на машине свитчера; готовый server.toml — в SQLite (**anet_server_config_db**), заливка на ноду через **run_configure** (источник правды — БД).
Если путь к БД не задан, server.toml отправляется по SFTP как раньше. Свой шаблон — **anet_server_bootstrap_server_toml_template**.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shlex
import tempfile
from pathlib import Path
from typing import Any, Literal

from anet_switcher.anet_bootstrap_server_template import default_server_toml_bootstrap_template
from anet_switcher.anet_client_placeholders import build_greenfield_client_toml
from anet_switcher.anet_ed25519_keygen import generate_client_keypair, generate_server_signing_keypair
from anet_switcher.anet_server_placeholders import build_server_toml_placeholder_map
from anet_switcher.bootstrap_local_tls import local_generate_quic_tls_pems
from anet_switcher.remote_ssh import run_remote_command, sftp_put_file
from anet_switcher.server_runtime import (
    builtin_compose_yml,
    compose_config_dir,
    compose_dir,
    default_server_runtime,
    docker_compose_cmd,
    remote_server_action,
)
from anet_switcher.updates import invalidate_github_release_cache, normalize_tag
from anet_switcher.updates_apply import (
    asset_browser_url,
    detect_linux_zip_arch,
    download_to_path,
    extract_zip_entry_named,
    fetch_github_release_json,
)

log = logging.getLogger("anet-switcher.bootstrap")

IfPresent = Literal["fail", "skip", "reinstall"]


def _audit_bootstrap_run(
    cfg: dict,
    hosts: list[str],
    version: str,
    anet_listen: str,
    dry_run: bool,
    write_client_toml: bool,
    out: dict[str, Any],
) -> None:
    try:
        import anet_switcher.server_config_db as sdb

        sdb.append_audit_log(
            cfg,
            "bootstrap",
            bool(out.get("ok")),
            {
                "hosts": list(hosts),
                "version": version,
                "anet_listen": anet_listen,
                "dry_run": dry_run,
                "write_client_toml": write_client_toml,
                "tag": out.get("tag"),
                "error": out.get("error"),
                "error_code": out.get("error_code"),
                "results_count": len(out.get("results") or []),
            },
        )
    except Exception as e:
        log.warning("audit bootstrap: %s", e)


def _render_placeholders(template: str, mapping: dict[str, str]) -> str:
    out = template
    for k, v in mapping.items():
        out = out.replace("{" + k + "}", v)
    return out


def render_placeholders(template: str, mapping: dict[str, str]) -> str:
    """Подстановка {ключ} в шаблоне (общая для bootstrap и configure)."""
    return _render_placeholders(template, mapping)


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


def _resolve_client_main_address(ssh_host: str, anet_listen: str, client_address: str | None) -> str:
    ca = (client_address or "").strip()
    if ca:
        return ca
    return _suggest_servers_entry(ssh_host, anet_listen)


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
) -> dict[str, Any]:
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


def _sanitize_bootstrap_stem(host: str) -> str:
    h = (host or "").strip()
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", h).strip("-")
    return (s or "host")[:120]


def _config_db_path(cfg: dict) -> str | None:
    p = (cfg.get("anet_server_config_db") or "").strip()
    return p or None


def _valid_sqlite_template_name(n: str) -> bool:
    return bool(n and re.fullmatch(r"[A-Za-z0-9._-]+", n))


def _bootstrap_host_allowlisted(cfg: dict, host: str, servers: list[str]) -> bool:
    from anet_switcher.remote_ssh import hosts_from_servers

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
    write_client_toml: bool = False,
    client_address: str | None = None,
    bootstrap_server_template_name: str | None = None,
    bootstrap_client_template_name: str | None = None,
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

    try:
        server_tmpl = _load_text_template(
            cfg,
            "anet_server_bootstrap_server_toml_template",
            default_server_toml_bootstrap_template,
        )
    except FileNotFoundError as e:
        return {"host": host, "ok": False, "error": str(e)}

    uses_pem = "{quic_cert_pem}" in server_tmpl and "{quic_key_pem}" in server_tmpl

    cl_priv, _cl_pub, client_fp = generate_client_keypair()
    srv_sign_priv, srv_sign_pub = generate_server_signing_keypair()
    auth_token = secrets.token_urlsafe(32)

    mapping = build_server_toml_placeholder_map(cfg, host, {"anet_listen": anet_listen})
    mapping["server_signing_key"] = srv_sign_priv
    mapping["allowed_clients_toml"] = json.dumps([client_fp], ensure_ascii=False)
    mapping["auth_server_token"] = auth_token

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
    deploy_runtime = default_server_runtime(cfg)

    # Docker: skip/fail по compose.yml + бинарник (unit может отсутствовать)
    docker_probe = None
    if deploy_runtime == "docker" or if_present in ("skip", "fail"):
        try:
            from anet_switcher.server_runtime import remote_probe_docker

            docker_probe = remote_probe_docker(cfg, host, ssh_port, user, key_path, tmo)
            probe = {**probe, "docker": docker_probe}
            if docker_probe.get("compose_file") or docker_probe.get("container_running"):
                has_any = True
        except Exception as e:
            log.debug("docker probe %s: %s", host, e)

    if if_present == "fail" and has_any:
        return {
            "host": host,
            "ok": False,
            "error": "уже есть бинарник и/или unit/compose (if_present=fail); используйте skip или reinstall",
            "http_status": 409,
            "probe": probe,
        }
    if if_present == "skip":
        if deploy_runtime == "docker":
            if probe.get("has_binary") and docker_probe and docker_probe.get("compose_file"):
                return {
                    "host": host,
                    "ok": True,
                    "skipped": True,
                    "message": "бинарник и compose уже существуют",
                    "runtime": "docker",
                    "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
                    "probe": probe,
                }
        elif probe["has_binary"] and probe["has_unit"]:
            return {
                "host": host,
                "ok": True,
                "skipped": True,
                "message": "бинарник и unit уже существуют",
                "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
                "probe": probe,
            }

    if uses_pem:
        c, k = local_generate_quic_tls_pems()
        mapping["quic_cert_pem"] = c.rstrip("\n")
        mapping["quic_key_pem"] = k.rstrip("\n")
    server_body = _render_placeholders(server_tmpl, mapping)

    dbp = _config_db_path(cfg)
    tname_db = (bootstrap_server_template_name or "").strip() or f"bootstrap-server-{_sanitize_bootstrap_stem(host)}"
    cname_db = (bootstrap_client_template_name or "").strip() or f"bootstrap-client-{_sanitize_bootstrap_stem(host)}"

    if dry_run:
        return {
            "host": host,
            "ok": True,
            "dry_run": True,
            "runtime": deploy_runtime,
            "install_dir": install_dir,
            "remote_binary": f"{install_dir}/{bin_name}",
            "remote_server_toml": remote_toml,
            "remote_unit": unit_path if deploy_runtime == "systemd" else None,
            "compose_dir": compose_dir(cfg) if deploy_runtime == "docker" else None,
            "server_toml_bytes": len(server_body.encode("utf-8")),
            "unit_bytes": len(unit_body.encode("utf-8")) if deploy_runtime == "systemd" else 0,
            "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
            "probe": probe,
            "client_fingerprint": client_fp,
            "server_public_signing_key": srv_sign_pub,
            "uses_embedded_quic_pem": uses_pem,
            "config_db_path_configured": bool(dbp),
            "server_template_name": tname_db if dbp else None,
            "client_template_name": cname_db if (dbp and write_client_toml) else None,
        }

    if if_present == "reinstall" and has_any:
        code, _, stop_err = remote_server_action(
            cfg, host, "stop", ssh_port=ssh_port, user=user, key_path=key_path, timeout=tmo
        )
        if code != 0:
            log.warning("bootstrap reinstall: stop на %s: %s", host, stop_err)

    try:
        code, _, e2 = run_remote_command(host, ssh_port, user, key_path, f"mkdir -p {shlex.quote(install_dir)}", tmo)
        if code != 0:
            return {"host": host, "ok": False, "error": (e2 or f"mkdir exit {code}").strip()}

        remote_new = f"{install_dir}/{bin_name}.new"
        sftp_put_file(host, ssh_port, user, key_path, local_server_binary, remote_new, tmo, mode=0o755)
        mv_cmd = (
            f"mv -f {shlex.quote(remote_new)} {shlex.quote(f'{install_dir}/{bin_name}')} "
            f"&& chmod 755 {shlex.quote(f'{install_dir}/{bin_name}')}"
        )
        code, remote_out, err = run_remote_command(host, ssh_port, user, key_path, mv_cmd, tmo)
        if code != 0:
            return {"host": host, "ok": False, "error": (err or remote_out or f"mv binary exit {code}").strip()}

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
            tf.write(tag_name.strip() + "\n")
            tpath = Path(tf.name)
        try:
            sftp_put_file(host, ssh_port, user, key_path, tpath, tag_file, min(tmo, 120.0), mode=0o644)
        finally:
            tpath.unlink(missing_ok=True)

        db_path_ok = bool(dbp)
        if db_path_ok:
            if not _valid_sqlite_template_name(tname_db):
                return {"host": host, "ok": False, "error": f"недопустимое имя шаблона сервера: {tname_db!r}"}
            import anet_switcher.server_config_db as db

            db.upsert_template(cfg, tname_db, server_body)
            db.upsert_binding(
                cfg,
                host,
                tname_db,
                json.dumps({"anet_listen": anet_listen}, ensure_ascii=False),
            )
            from anet_switcher.server_configure import run_configure

            conf = run_configure(
                cfg,
                [host],
                template_name=tname_db,
                dry_run=False,
                restart=False,
                require_hosts_in_servers=False,
                host_group=None,
                host_groups_any=None,
            )
            if not conf.get("ok"):
                row0 = (conf.get("results") or [{}])[0]
                return {
                    "host": host,
                    "ok": False,
                    "error": row0.get("error") or "не удалось залить server.toml после записи в БД",
                    "configure_results": conf.get("results"),
                }
        else:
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

        if deploy_runtime == "docker":
            code, out, err = run_remote_command(host, ssh_port, user, key_path, "command -v docker >/dev/null", tmo)
            if code != 0:
                return {
                    "host": host,
                    "ok": False,
                    "error": "на ноде нет docker (нужен для server_runtime=docker)",
                }
            cdir = compose_dir(cfg)
            cfg_dir = compose_config_dir(cfg)
            mkdir_cmd = (
                f"mkdir -p {shlex.quote(cdir)} {shlex.quote(cfg_dir)} "
                f"&& cp -a {shlex.quote(remote_toml)} {shlex.quote(cfg_dir + '/' + server_toml_name)}"
            )
            code, out, err = run_remote_command(host, ssh_port, user, key_path, mkdir_cmd, tmo)
            if code != 0:
                return {
                    "host": host,
                    "ok": False,
                    "error": (err or out or f"prepare compose dirs exit {code}").strip(),
                }
            compose_body = builtin_compose_yml(cfg)
            with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
                tf.write(compose_body)
                cpath = Path(tf.name)
            try:
                sftp_put_file(host, ssh_port, user, key_path, cpath, f"{cdir}/compose.yml", min(tmo, 120.0), mode=0o644)
            finally:
                cpath.unlink(missing_ok=True)
            up_cmd = docker_compose_cmd(cfg, "up", "-d", "--pull", "missing")
            code, out, err = run_remote_command(host, ssh_port, user, key_path, up_cmd, tmo)
            if code != 0:
                return {
                    "host": host,
                    "ok": False,
                    "error": (err or out or "docker compose up failed").strip(),
                }
            try:
                from anet_switcher.server_config_db import set_host_runtime

                rt_set = set_host_runtime(cfg, host, "docker")
                if not rt_set.get("ok"):
                    return {
                        "host": host,
                        "ok": False,
                        "error": f"compose up ok, но host_runtime: {rt_set.get('error') or 'failed'}",
                        "runtime": "docker",
                    }
            except Exception as e:
                return {
                    "host": host,
                    "ok": False,
                    "error": f"compose up ok, но set_host_runtime: {e}",
                    "runtime": "docker",
                }
            unit_path_out = None
            runtime_out = "docker"
        else:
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
            try:
                from anet_switcher.server_config_db import set_host_runtime

                set_host_runtime(cfg, host, "systemd")
            except Exception as e:
                log.warning("set_host_runtime systemd %s: %s", host, e)
            unit_path_out = unit_path
            runtime_out = "systemd"

        result: dict[str, Any] = {
            "host": host,
            "ok": True,
            "tag": tag_name,
            "install_dir": install_dir,
            "binary": f"{install_dir}/{bin_name}",
            "server_toml": remote_toml,
            "unit": unit_path_out,
            "runtime": runtime_out,
            "suggest_add_to_servers": _suggest_servers_entry(host, anet_listen),
            "client_fingerprint": client_fp,
            "server_public_signing_key": srv_sign_pub,
            "uses_embedded_quic_pem": uses_pem,
            "config_db_persisted": db_path_ok,
            "server_template_name": tname_db if db_path_ok else None,
        }
        if write_client_toml:
            main_addr = _resolve_client_main_address(host, anet_listen, client_address)
            client_body = build_greenfield_client_toml(main_addr, cl_priv, srv_sign_pub)
            if db_path_ok:
                if not _valid_sqlite_template_name(cname_db):
                    return {"host": host, "ok": False, "error": f"недопустимое имя шаблона клиента: {cname_db!r}"}
                db.upsert_client_template(cfg, cname_db, client_body)
                result["client_template_name"] = cname_db
            ct_path = Path(cfg.get("client_toml_path") or "./client.toml").expanduser()
            ct_path.parent.mkdir(parents=True, exist_ok=True)
            ct_path.write_text(client_body, encoding="utf-8")
            result["client_toml_written"] = str(ct_path)
        return result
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
    write_client_toml: bool = False,
    client_address: str | None = None,
    bootstrap_server_template_name: str | None = None,
    bootstrap_client_template_name: str | None = None,
) -> dict[str, Any]:
    """
    hosts: список SSH-хостов (IP или DNS), не обязательно из servers.
    """
    if write_client_toml and len(hosts) != 1:
        o = {
            "ok": False,
            "error": "write_client_toml допустим только при ровно одном хосте в запросе",
            "tag": None,
            "results": [],
        }
        _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
        return o
    if (bootstrap_server_template_name or bootstrap_client_template_name) and len(hosts) != 1:
        o = {
            "ok": False,
            "error": "bootstrap_server_template_name / bootstrap_client_template_name только при одном хосте в запросе",
            "tag": None,
            "results": [],
        }
        _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
        return o
    servers = list(cfg.get("servers") or [])
    for h in hosts:
        if not _bootstrap_host_allowlisted(cfg, h, servers):
            o = {
                "ok": False,
                "error": f"хост {h!r} не в anet_server_bootstrap_host_allowlist и не в servers",
                "error_code": "host_not_allowlisted",
                "tag": None,
                "results": [],
            }
            _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
            return o

    repo = (cfg.get("anet_github_repo") or "ZeroTworu/anet").strip()
    api_timeout = float(max(5, cfg.get("github_api_timeout_sec", 30)))
    dl_timeout = float(max(30, cfg.get("github_download_timeout_sec", 300)))
    token = (cfg.get("github_token") or "").strip() or None

    release, err = fetch_github_release_json(repo, version, token, api_timeout)
    if err or not release:
        o = {"ok": False, "error": err or "нет данных релиза", "tag": None, "results": []}
        _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
        return o

    tag_name = (release.get("tag_name") or "").strip()
    if not tag_name:
        o = {"ok": False, "error": "пустой tag_name в релизе", "tag": None, "results": []}
        _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
        return o
    ver_flat = normalize_tag(tag_name)
    srv_name = f"server_{ver_flat}.zip"
    url = asset_browser_url(release, srv_name)
    if not url:
        o = {"ok": False, "error": f"нет asset {srv_name!r} в релизе", "tag": tag_name, "results": []}
        _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
        return o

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
                    cfg,
                    h.strip(),
                    tag_name,
                    ver_flat,
                    local_bin,
                    anet_listen,
                    if_present,
                    dry_run,
                    write_client_toml=write_client_toml,
                    client_address=client_address,
                    bootstrap_server_template_name=bootstrap_server_template_name,
                    bootstrap_client_template_name=bootstrap_client_template_name,
                )
                results.append(r)
                if r.get("http_status") == 409 or not r.get("ok") and not r.get("skipped"):
                    overall = False
            out = {"ok": overall, "tag": tag_name, "results": results, "arch_zip": arch}
            if not dry_run and any(bool(r.get("ok")) and not r.get("skipped") for r in results):
                invalidate_github_release_cache()
            _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, out)
            return out
    except Exception as e:
        log.exception("run_bootstrap: %s", e)
        o = {"ok": False, "error": str(e), "tag": None, "results": []}
        _audit_bootstrap_run(cfg, hosts, version, anet_listen, dry_run, write_client_toml, o)
        return o
