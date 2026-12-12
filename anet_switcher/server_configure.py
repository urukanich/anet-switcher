"""Централизованная заливка server.toml по шаблонам из SQLite (POST /servers/configure);
локальная запись client.toml с хоста свитчера из SQLite (POST /servers/config/apply-client)."""

from __future__ import annotations

import json
import logging
import shlex
import tempfile
from pathlib import Path
from typing import Any

import anet_switcher.server_config_db as db
from anet_switcher.anet_client_placeholders import ANET_UPSTREAM_CLIENT_TOML_REF
from anet_switcher.anet_server_placeholders import ANET_UPSTREAM_CONFIG_REF, build_server_toml_placeholder_map
from anet_switcher.remote_ssh import run_remote_command, sftp_put_file
from anet_switcher.server_bootstrap import render_placeholders
from anet_switcher.server_runtime import host_server_runtime, remote_server_action, sync_docker_server_toml_cmd

log = logging.getLogger("anet-switcher.configure")

_BACKUP_SUFFIX = ".anet-switcher-prev"


def _load_tomllib():
    try:
        import tomllib

        return tomllib
    except ImportError:
        import tomli as tomllib

        return tomllib


def _validate_rendered_server_toml(text: str) -> dict:
    """Синтаксис TOML + лёгкая семантика ANet; возвращает разобранный dict."""
    tomllib = _load_tomllib()
    try:
        data = tomllib.loads(text)
    except Exception as e:
        raise ValueError(f"невалидный TOML после подстановок плейсхолдеров: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("корень server.toml должен быть таблицей")
    errs = validate_server_toml_semantics(data)
    if errs:
        raise ValueError("семантика server.toml: " + "; ".join(errs))
    return data


def validate_server_toml_semantics(data: dict[str, Any]) -> list[str]:
    """
    Минимальные проверки схемы ANet (секции/поля), без полной валидации значений.
    Пустой список = ок.
    """
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["корень не таблица"]

    server = data.get("server")
    if not isinstance(server, dict):
        errs.append("нет секции [server]")
    else:
        q = server.get("quic_bind_to")
        if not q or not str(q).strip():
            errs.append("server.quic_bind_to пуст")
        elif ":" not in str(q):
            errs.append("server.quic_bind_to должен быть host:port")

    crypto = data.get("crypto")
    if not isinstance(crypto, dict):
        errs.append("нет секции [crypto]")
    else:
        for key in ("quic_cert", "quic_key", "server_signing_key"):
            v = crypto.get(key)
            if v is None or (isinstance(v, str) and not v.strip()):
                errs.append(f"crypto.{key} пуст")
            elif isinstance(v, str) and ("{" in v and "}" in v):
                errs.append(f"crypto.{key}: нераскрытый плейсхолдер")

    network = data.get("network")
    if not isinstance(network, dict):
        errs.append("нет секции [network]")
    else:
        for key in ("mask", "net", "gateway", "self_ip", "if_name"):
            v = network.get(key)
            if v is None or (isinstance(v, str) and not str(v).strip()):
                errs.append(f"network.{key} пуст")

    auth = data.get("authentication")
    if auth is not None and not isinstance(auth, dict):
        errs.append("authentication должна быть таблицей")

    return errs


def _sanitize_audit_results(results: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Не класть rendered_preview (PEM/токены) в SQLite audit — только метаданные."""
    if results is None:
        return None
    out: list[dict[str, Any]] = []
    for r in results:
        if not isinstance(r, dict):
            continue
        rr = dict(r)
        if "rendered_preview" in rr:
            prev = str(rr.get("rendered_preview") or "")
            rr["rendered_preview_omitted"] = True
            if rr.get("rendered_bytes") is None:
                rr["rendered_bytes"] = len(prev.encode("utf-8"))
            rr.pop("rendered_preview", None)
        out.append(rr)
    return out


def _audit_configure(
    cfg: dict,
    *,
    ok: bool,
    dry_run: bool,
    restart: bool,
    template_name: str | None,
    hosts_param: list[str] | None,
    host_group: str | None,
    host_groups_any: list[str] | None,
    target_hosts: list[str] | None,
    results: list[dict[str, Any]] | None,
    error: str | None = None,
    error_code: str | None = None,
) -> None:
    try:
        db.append_audit_log(
            cfg,
            "configure",
            ok,
            {
                "dry_run": dry_run,
                "restart": restart,
                "template_name": template_name,
                "hosts_param": hosts_param,
                "host_group": (host_group or "").strip() or None,
                "host_groups_any": host_groups_any,
                "target_hosts": target_hosts,
                "results": _sanitize_audit_results(results),
                "error": error,
                "error_code": error_code,
            },
        )
    except Exception as e:
        log.warning("audit configure: %s", e)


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
    host_group: str | None = None,
    host_groups_any: list[str] | None = None,
) -> dict[str, Any]:
    """
    hosts: None — все хосты из привязок в БД; иначе подмножество (должны быть в servers и в bindings или template_name задан).
    host_group: непустое имя группы из SQLite — только вместе с hosts=None; с явным списком hosts не сочетается.
    host_groups_any: несколько имён групп — объединение участников; только с hosts=None; не вместе с host_group.
    template_name: для всех хостов этого запуска взять этот шаблон вместо привязки.
    require_hosts_in_servers: для POST /servers/configure — True; внутренний вызов из bootstrap — False, если нода ещё не в servers.
    """
    from anet_switcher.remote_ssh import hosts_from_servers

    hg = (host_group or "").strip()
    hg_audit = hg or None
    hga = sorted({(x or "").strip() for x in (host_groups_any or []) if x and str(x).strip()})
    hga_audit = hga if hga else None
    allowed = hosts_from_servers(list(cfg.get("servers") or []))
    if require_hosts_in_servers and not allowed:
        _audit_configure(
            cfg,
            ok=False,
            dry_run=dry_run,
            restart=restart,
            template_name=template_name,
            hosts_param=hosts,
            host_group=hg_audit,
            host_groups_any=hga_audit,
            target_hosts=None,
            results=[],
            error="список servers пуст",
        )
        return {"ok": False, "error": "список servers пуст", "results": []}

    if hosts is not None and (hg or hga):
        _audit_configure(
            cfg,
            ok=False,
            dry_run=dry_run,
            restart=restart,
            template_name=template_name,
            hosts_param=hosts,
            host_group=hg_audit,
            host_groups_any=hga_audit,
            target_hosts=None,
            results=[],
            error="задайте либо hosts, либо host_group / host_groups_any, не оба",
            error_code="configure_hosts_and_group_mutual",
        )
        return {
            "ok": False,
            "error": "задайте либо hosts, либо host_group / host_groups_any, не оба",
            "error_code": "configure_hosts_and_group_mutual",
            "results": [],
        }

    if hg and hga:
        _audit_configure(
            cfg,
            ok=False,
            dry_run=dry_run,
            restart=restart,
            template_name=template_name,
            hosts_param=None,
            host_group=hg_audit,
            host_groups_any=hga_audit,
            target_hosts=None,
            results=[],
            error="задайте либо host_group, либо host_groups_any, не оба",
            error_code="configure_host_group_exclusive",
        )
        return {
            "ok": False,
            "error": "задайте либо host_group, либо host_groups_any, не оба",
            "error_code": "configure_host_group_exclusive",
            "results": [],
        }

    def _targets_from_group_members(
        members: list[str],
        *,
        label: str,
        empty_members_error: str | None = None,
    ) -> dict[str, Any]:
        if not members:
            msg = empty_members_error or f"нет участников в группе (группах): {label!r}"
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=None,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=None,
                results=[],
                error=msg,
                error_code="configure_host_group_empty",
            )
            return {"ok": False, "error": msg, "error_code": "configure_host_group_empty", "results": []}
        members_allowed = [h for h in members if h in allowed]
        if require_hosts_in_servers and not members_allowed:
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=None,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=members,
                results=[],
                error="ни один участник группы не входит в servers",
                error_code="configure_host_group_not_in_servers",
            )
            return {
                "ok": False,
                "error": "ни один участник группы не входит в servers",
                "error_code": "configure_host_group_not_in_servers",
                "results": [],
            }
        if template_name and str(template_name).strip():
            th = members_allowed
        else:
            wb = set(db.hosts_with_bindings(cfg))
            th = [h for h in members_allowed if h in wb]
        if not th:
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=None,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=members_allowed,
                results=[],
                error="нет пересечения группы с привязками; задайте template_name или добавьте привязки",
                error_code="configure_host_group_no_bindings",
            )
            return {
                "ok": False,
                "error": "нет пересечения группы с привязками; задайте template_name или добавьте привязки",
                "error_code": "configure_host_group_no_bindings",
                "results": [],
            }
        return {"ok": True, "hosts": th}

    if hga:
        ures = db.resolve_host_groups_union(cfg, hga)
        if not ures.get("ok"):
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=None,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=None,
                results=[],
                error=str(ures.get("error") or "ошибка объединения групп"),
                error_code=str(ures.get("error_code") or "configure_host_groups_union_missing"),
            )
            return {
                "ok": False,
                "error": ures.get("error"),
                "error_code": ures.get("error_code"),
                "results": [],
                "missing_groups": ures.get("missing_groups"),
            }
        members = list(ures.get("hosts") or [])
        label = ",".join(hga)
        tr = _targets_from_group_members(
            members,
            label=label,
            empty_members_error="объединение выбранных групп не содержит ни одного хоста",
        )
        if not tr["ok"]:
            return tr
        target_hosts = tr["hosts"]
    elif hg:
        members = db.get_host_group_member_hosts(cfg, hg)
        tr = _targets_from_group_members(
            members,
            label=hg,
            empty_members_error=f"группа не найдена или без участников: {hg!r}",
        )
        if not tr["ok"]:
            return tr
        target_hosts = tr["hosts"]
    elif hosts is None:
        target_hosts = db.hosts_with_bindings(cfg)
        if not target_hosts:
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=hosts,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=None,
                results=[],
                error="нет привязок в БД (задайте hosts или POST .../bindings)",
            )
            return {"ok": False, "error": "нет привязок в БД (задайте hosts или POST .../bindings)", "results": []}
    else:
        target_hosts = [h.strip() for h in hosts if h and str(h).strip()]
        if not target_hosts:
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=hosts,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=[],
                results=[],
                error="список hosts пуст",
            )
            return {"ok": False, "error": "список hosts пуст", "results": []}

    if require_hosts_in_servers:
        bad = [h for h in target_hosts if h not in allowed]
        if bad:
            _audit_configure(
                cfg,
                ok=False,
                dry_run=dry_run,
                restart=restart,
                template_name=template_name,
                hosts_param=hosts,
                host_group=hg_audit,
                host_groups_any=hga_audit,
                target_hosts=target_hosts,
                results=[],
                error=f"хост не из конфига servers: {bad}",
                error_code="host_not_in_servers",
            )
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

    results: list[dict[str, Any]] = []
    overall = True

    for host in target_hosts:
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
                results.append(
                    {"host": host, "ok": False, "error": "нет привязки для хоста (задайте template_name в теле)"}
                )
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

        try:
            _validate_rendered_server_toml(text)
        except ValueError as e:
            results.append({"host": host, "ok": False, "error": str(e)})
            overall = False
            continue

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

        rt_q = shlex.quote(remote_toml)
        prev_q = shlex.quote(remote_toml + _BACKUP_SUFFIX)
        new_q = shlex.quote(remote_toml + ".new")
        backup_cmd = f"if [ -f {rt_q} ]; then cp -a {rt_q} {prev_q}; else true; fi"

        try:
            bc, _bout, berr = run_remote_command(host, ssh_port, user, key_path, backup_cmd, tmo)
            if bc != 0:
                results.append(
                    {
                        "host": host,
                        "ok": False,
                        "error": (berr or _bout or f"резервная копия перед выкладкой exit {bc}").strip(),
                        "phase": "backup_before_configure",
                    }
                )
                overall = False
                continue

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
                f"mv -f {new_q} {rt_q}",
                tmo,
            )
        except Exception as e:
            log.warning("configure sftp %s: %s", host, e)
            results.append({"host": host, "ok": False, "error": str(e)})
            overall = False
            continue

        if code != 0:
            run_remote_command(host, ssh_port, user, key_path, f"rm -f {new_q}", tmo)
            results.append({"host": host, "ok": False, "error": (err or out or f"mv server.toml exit {code}").strip()})
            overall = False
            continue

        # Docker: compose монтирует config/server.toml — зеркалируем после записи legacy-пути
        docker_synced = False
        if host_server_runtime(cfg, host) == "docker":
            sync_cmd = sync_docker_server_toml_cmd(cfg, remote_toml)
            sc, sout, serr = run_remote_command(host, ssh_port, user, key_path, sync_cmd, tmo)
            if sc != 0:
                results.append(
                    {
                        "host": host,
                        "ok": False,
                        "error": (serr or sout or f"sync docker server.toml exit {sc}").strip(),
                        "server_toml_written": remote_toml,
                        "phase": "sync_docker_config",
                    }
                )
                overall = False
                continue
            docker_synced = True

        if restart:
            code, out, err = remote_server_action(
                cfg, host, "restart", ssh_port=ssh_port, user=user, key_path=key_path, timeout=tmo
            )
            if code != 0:
                rb_cmd = f"if [ -f {prev_q} ]; then cp -a {prev_q} {rt_q}; else false; fi"
                if docker_synced:
                    rb_cmd += f" && {sync_docker_server_toml_cmd(cfg, remote_toml)}"
                rc_rb, _o_rb, e_rb = run_remote_command(host, ssh_port, user, key_path, rb_cmd, tmo)
                rolled = rc_rb == 0
                rc2: int | None = None
                e2 = ""
                if rolled:
                    rc2, _o2, e2 = remote_server_action(
                        cfg, host, "restart", ssh_port=ssh_port, user=user, key_path=key_path, timeout=tmo
                    )
                results.append(
                    {
                        "host": host,
                        "ok": False,
                        "error": (err or out or f"restart exit {code}").strip(),
                        "server_toml_written": remote_toml,
                        "docker_config_synced": docker_synced,
                        "rolled_back_file": rolled,
                        "rollback_message": (e_rb or "").strip() if not rolled else None,
                        "restart_after_rollback_exit_code": rc2,
                        "restart_after_rollback_stderr": (e2 or "").strip() if rolled else None,
                    }
                )
                overall = False
                continue

        results.append(
            {
                "host": host,
                "ok": True,
                "server_toml": remote_toml,
                "docker_config_synced": docker_synced,
                "restarted": restart,
            }
        )

    _audit_configure(
        cfg,
        ok=overall,
        dry_run=dry_run,
        restart=restart,
        template_name=template_name,
        hosts_param=hosts,
        host_group=hg_audit,
        host_groups_any=hga_audit,
        target_hosts=target_hosts,
        results=results,
    )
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

    def _audit_apply(out: dict[str, Any]) -> None:
        try:
            db.append_audit_log(
                cfg,
                "apply_client",
                bool(out.get("ok")),
                {
                    "template_name": out.get("template_name"),
                    "dry_run": dry_run,
                    "restart_requested": restart,
                    "restarted": out.get("restarted"),
                    "error": out.get("error"),
                    "error_code": out.get("error_code"),
                    "client_toml_path": out.get("client_toml_path"),
                },
            )
        except Exception as e:
            log.warning("audit apply_client: %s", e)

    name = (template_name or "").strip()
    if not name:
        o: dict[str, Any] = {"ok": False, "error": "пустой template_name"}
        _audit_apply(o)
        return o
    t = db.get_client_template(cfg, name)
    if not t:
        o = {
            "ok": False,
            "error": f"шаблон клиента не найден: {name!r}",
            "error_code": "client_template_not_found",
            "template_name": name,
        }
        _audit_apply(o)
        return o
    body = t.get("body")
    if body is None or not str(body).strip():
        o = {"ok": False, "error": "пустой body в шаблоне", "template_name": name}
        _audit_apply(o)
        return o
    text = str(body)
    # client.toml — только синтаксис TOML (не семантика server.toml).
    try:
        tomllib = _load_tomllib()
        parsed = tomllib.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("корень client.toml должен быть таблицей")
    except Exception as e:
        o = {"ok": False, "error": f"невалидный TOML шаблона клиента: {e}", "template_name": name}
        _audit_apply(o)
        return o
    ct_path = Path(cfg.get("client_toml_path") or "").expanduser()
    if not str(ct_path):
        o = {"ok": False, "error": "не задан client_toml_path в конфиге", "template_name": name}
        _audit_apply(o)
        return o

    from anet_switcher.docker_lan import (
        merge_exclude_route_for,
        parse_exclude_route_for,
        suggested_lan_exclude_prefixes,
    )

    # Preserve LAN excludes: существующий client.toml + hint из endpoint / docker_lan.
    preserve: list[str] = []
    if ct_path.is_file():
        try:
            preserve.extend(parse_exclude_route_for(ct_path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            pass
    preserve.extend(suggested_lan_exclude_prefixes(cfg))
    # Только private IPv4 — не тащим случайный мусор из шаблона/старого файла без валидации сети.
    import ipaddress as _ip

    cleaned: list[str] = []
    for p in preserve:
        try:
            net = _ip.ip_network(p, strict=False)
        except ValueError:
            continue
        if net.version == 4 and (net.is_private or net.is_link_local):
            s = str(net)
            if s not in cleaned:
                cleaned.append(s)
    text, lan_merged = merge_exclude_route_for(text, cleaned)
    lan_note = {
        "preserved_or_added": lan_merged,
        "exclude_route_for": parse_exclude_route_for(text),
    }

    if dry_run:
        from anet_switcher.checker import analyze_client_toml_text

        preview = text if len(text) <= 6000 else text[:6000] + "\n… [обрезано]"
        o = {
            "ok": True,
            "dry_run": True,
            "template_name": name,
            "client_toml_path": str(ct_path),
            "rendered_preview": preview,
            "rendered_bytes": len(text.encode("utf-8")),
            "client_toml_format": analyze_client_toml_text(text),
            "lan_excludes": lan_note,
        }
        _audit_apply(o)
        return o
    try:
        ct_path.parent.mkdir(parents=True, exist_ok=True)
        ct_path.write_text(text, encoding="utf-8")
    except OSError as e:
        log.warning("apply_client_template write %s: %s", ct_path, e)
        o = {"ok": False, "error": str(e), "client_toml_path": str(ct_path), "template_name": name}
        _audit_apply(o)
        return o

    from anet_switcher.checker import (
        analyze_client_toml_text,
        ensure_client_toml_servers,
        read_client_toml,
        restart_anet_client,
    )

    # Legacy-шаблоны без [[servers]]: дописать из switcher.toml (не ломая тело шаблона в БД)
    fmt = analyze_client_toml_text(text)
    cur, _ = read_client_toml(ct_path)
    ens = ensure_client_toml_servers(
        ct_path,
        list(cfg.get("servers") or []),
        active=cur,
        dsn_scheme=(cfg.get("client_toml_dsn_scheme") or "quic"),
    )
    if ens.get("changed"):
        try:
            fmt = analyze_client_toml_text(ct_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass

    if not restart:
        o = {
            "ok": True,
            "template_name": name,
            "client_toml_path": str(ct_path),
            "restarted": False,
            "client_toml_format": fmt,
            "servers_ensured": ens,
            "lan_excludes": lan_note,
        }
        _audit_apply(o)
        return o

    ok, msg = restart_anet_client(cfg)
    if not ok:
        o = {
            "ok": False,
            "error": f"файл записан, но restart не удался: {msg}",
            "client_toml_path": str(ct_path),
            "template_name": name,
            "restarted": False,
            "client_toml_format": fmt,
            "servers_ensured": ens,
            "lan_excludes": lan_note,
        }
        _audit_apply(o)
        return o
    o = {
        "ok": True,
        "template_name": name,
        "client_toml_path": str(ct_path),
        "restarted": True,
        "restart_message": msg,
        "client_toml_format": fmt,
        "servers_ensured": ens,
        "lan_excludes": lan_note,
    }
    _audit_apply(o)
    return o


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
            ng = conn.execute("SELECT COUNT(*) AS c FROM server_host_groups").fetchone()["c"]
        return {
            "ok": True,
            "db_path": (cfg.get("anet_server_config_db") or "").strip(),
            "templates": int(nt),
            "client_templates": int(nc),
            "host_groups": int(ng),
            "bindings": int(nb),
            "anet_upstream_server_toml_ref": upstream_ref,
            "anet_upstream_client_toml_ref": upstream_client,
        }
    except ValueError as e:
        return {"ok": False, "error": str(e)}


def run_configure_rollback(
    cfg: dict,
    hosts: list[str] | None,
    *,
    restart: bool = True,
    require_hosts_in_servers: bool = True,
) -> dict[str, Any]:
    """
    Явный откат server.toml из {path}.anet-switcher-prev на выбранных хостах
    (файл создаётся при успешной выкладке POST /servers/configure).
    """
    from anet_switcher.remote_ssh import hosts_from_servers

    allowed = hosts_from_servers(list(cfg.get("servers") or []))
    if require_hosts_in_servers and not allowed:
        return {"ok": False, "error": "список servers пуст", "results": []}

    if hosts is None:
        target_hosts = list(allowed)
    else:
        target_hosts = []
        for h in hosts:
            hh = (h or "").strip()
            if not hh:
                continue
            if require_hosts_in_servers and hh not in allowed:
                return {
                    "ok": False,
                    "error": f"хост {hh!r} не в servers",
                    "error_code": "host_not_in_servers",
                    "results": [],
                }
            target_hosts.append(hh)
    if not target_hosts:
        return {"ok": False, "error": "нет хостов для rollback", "error_code": "hosts_empty", "results": []}

    ssh_port = int(cfg.get("ssh_port") or 22)
    user = (cfg.get("ssh_remote_user") or "root").strip()
    key_path = (cfg.get("ssh_key_path") or "").strip() or None
    tmo = float(cfg.get("ssh_exec_timeout_sec") or 120)

    results: list[dict[str, Any]] = []
    overall = True
    for host in target_hosts:
        binding = db.get_binding(cfg, host)
        overrides_json = binding.get("overrides_json") if binding else None
        remote_toml = build_server_toml_placeholder_map(cfg, host, _parse_overrides(overrides_json))[
            "server_toml_remote_path"
        ]
        rt_q = shlex.quote(remote_toml)
        prev_q = shlex.quote(remote_toml + _BACKUP_SUFFIX)
        rb_cmd = f"if [ -f {prev_q} ]; then cp -a {prev_q} {rt_q}; else echo NO_PREV; false; fi"
        if host_server_runtime(cfg, host) == "docker":
            rb_cmd += f" && {sync_docker_server_toml_cmd(cfg, remote_toml)}"

        try:
            code, out, err = run_remote_command(host, ssh_port, user, key_path, rb_cmd, tmo)
        except Exception as e:
            results.append({"host": host, "ok": False, "error": str(e)})
            overall = False
            continue

        if code != 0:
            results.append(
                {
                    "host": host,
                    "ok": False,
                    "error": (err or out or f"rollback exit {code}").strip(),
                    "server_toml": remote_toml,
                    "prev": remote_toml + _BACKUP_SUFFIX,
                }
            )
            overall = False
            continue

        restarted = False
        if restart:
            rc, rout, rerr = remote_server_action(
                cfg, host, "restart", ssh_port=ssh_port, user=user, key_path=key_path, timeout=tmo
            )
            if rc != 0:
                results.append(
                    {
                        "host": host,
                        "ok": False,
                        "error": (rerr or rout or f"restart exit {rc}").strip(),
                        "rolled_back_file": True,
                        "server_toml": remote_toml,
                    }
                )
                overall = False
                continue
            restarted = True

        results.append(
            {
                "host": host,
                "ok": True,
                "server_toml": remote_toml,
                "restored_from": remote_toml + _BACKUP_SUFFIX,
                "restarted": restarted,
            }
        )

    try:
        db.append_audit_log(
            cfg,
            "configure_rollback",
            overall,
            {"hosts": target_hosts, "restart": restart, "results": results},
        )
    except Exception as e:
        log.warning("audit configure_rollback: %s", e)

    return {"ok": overall, "results": results}
