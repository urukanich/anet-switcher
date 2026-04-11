# -*- coding: utf-8 -*-
"""
ANet Switcher — сервис переключения клиента ANet при обрыве VPN (round-robin).
Основания для переподключения: недоступность ANet (handshake), egress IP != IP сервера.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Literal
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, Query
from fastapi.responses import JSONResponse
from starlette.requests import Request
from pydantic import BaseModel, Field

from client_stats import build_client_stats_report
from api_auth import check_http_api_auth, validate_api_auth_config
from config import load_config
from speed_metrics import build_speed_report, reset_speed_baseline
from checker import (
    check_anet_reachable,
    check_ssh_banner,
    get_egress_ip,
    get_server_ip,
    read_client_toml,
    set_client_toml_address,
    restart_anet_client,
    parse_address,
)
from remote_ssh import (
    command_to_shell_string,
    exec_allowed,
    host_allowed,
    hosts_from_servers,
    run_remote_command,
    systemd_remote_action,
)
from state_persist import load_persistent_state, save_persistent_state
from updates import build_updates_report
from server_bootstrap import run_bootstrap
from updates_apply import (
    get_apply_status,
    release_apply_slot,
    run_apply,
    try_begin_background_apply,
    try_reserve_apply_slot,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("anet-switcher")

# Минимум секунд между перезапусками anet-client при одном сервере (без смены address).
SINGLE_SERVER_RESTART_COOLDOWN_SEC = 90.0


def _hydrate_state_from_disk(cfg: dict) -> None:
    sc, ls, hist = load_persistent_state(cfg)
    with _state_lock:
        _state["switches_count"] = sc
        _state["last_switch_at"] = ls
        _state["switch_history"] = hist


def _record_switch(cfg: dict, from_addr: str, to_addr: str) -> None:
    max_h = max(0, int(cfg.get("state_switch_history_max") or 0))
    now = time.time()
    with _state_lock:
        _state["last_switch_at"] = now
        _state["switches_count"] = _state.get("switches_count", 0) + 1
        if max_h > 0:
            hist = list(_state.get("switch_history") or [])
            hist.append({"at": now, "from": from_addr, "to": to_addr})
            if len(hist) > max_h:
                hist = hist[-max_h:]
            _state["switch_history"] = hist
        else:
            _state["switch_history"] = []
        sc = _state["switches_count"]
        ls = _state["last_switch_at"]
        hist_out = list(_state.get("switch_history") or [])
    save_persistent_state(cfg, sc, ls, hist_out)
    reset_speed_baseline()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load_config()
    validate_api_auth_config(cfg)
    _hydrate_state_from_disk(cfg)
    if cfg.get("servers"):
        t = threading.Thread(target=_run_check_loop, daemon=True)
        t.start()
        log.info("ANet Switcher запущен, интервал проверки %s с", cfg["check_interval_sec"])
    else:
        log.info("Список серверов пуст — фоновые проверки не запущены")
    yield
    # shutdown: daemon-поток завершится с процессом


app = FastAPI(
    title="ANet Switcher",
    description="Переключение ANet-клиента на следующий сервер при обрыве VPN (round-robin)",
    lifespan=lifespan,
    openapi_tags=[
        {"name": "general", "description": "Информация о сервисе и healthcheck"},
        {"name": "statistics", "description": "Статистика трафика клиента и скорость по туннелю"},
        {"name": "updates", "description": "Сравнение тегов с GitHub и применение релизов"},
        {
            "name": "servers",
            "description": "Проверка и управление удалёнными ANet-серверами по SSH (remote_management_enabled); "
            "bootstrap — первичная установка (дополнительно anet_server_bootstrap_enabled)",
        },
        {"name": "switcher", "description": "Состояние round-robin и принудительное переключение клиента"},
    ],
)


@app.middleware("http")
async def _api_auth_middleware(request: Request, call_next):
    resp = check_http_api_auth(request, load_config())
    if resp is not None:
        return resp
    return await call_next(request)


# Состояние (заполняется фоновым потоком)
_state = {
    "current_server": None,   # str address
    "egress_ip": None,
    "server_ip": None,
    "anet_ok": None,
    "egress_ok": None,
    "last_check_at": None,
    "last_switch_at": None,
    "last_error": None,
    "switches_count": 0,
    "last_single_server_restart_at": None,
    "switch_history": [],
}
_state_lock = threading.Lock()


class ExecBody(BaseModel):
    command: str | list[str] = Field(..., description="Строка для shell или argv-массив")


class BatchRestartBody(BaseModel):
    hosts: list[str] | None = Field(None, description="Хосты из конфига; null — все серверы")


class BatchExecBody(BaseModel):
    command: str | list[str]
    hosts: list[str] | None = Field(None, description="Хосты из конфига; null — все серверы")


class UpdatesApplyBody(BaseModel):
    target: Literal["client", "servers", "both"] = "both"
    version: str = Field("latest", description="latest или тег релиза, например v0.5.1 / 0.5.1")
    hosts: list[str] | None = Field(None, description="Для servers/both: подмножество хостов из servers; null — все")
    background: bool = Field(
        False,
        description="true: ответ 202, работа в фоне; статус — GET /updates/apply/status",
    )


class ServerBootstrapBody(BaseModel):
    host: str | None = Field(None, description="Один SSH-хост (IP или DNS)")
    hosts: list[str] | None = Field(None, description="Несколько хостов; можно вместе с host")
    version: str = Field("latest", description="latest или тег релиза (тот же zip server_* что у apply)")
    anet_listen: str = Field(
        "0.0.0.0:8443",
        description="Строка listen для server.toml и подсказки host:port для servers",
    )
    if_present: Literal["fail", "skip", "reinstall"] = Field(
        "fail",
        description="fail: 409 если уже есть бинарь/unit; skip: пропустить; reinstall: stop и перезапись",
    )
    dry_run: bool = Field(False, description="true: только проверки и метаданные, без SFTP/systemctl")


def _require_remote_mgmt(cfg: dict) -> JSONResponse | None:
    if not cfg.get("remote_management_enabled"):
        return JSONResponse(
            {
                "ok": False,
                "error": "remote_management_enabled=false: удалённое управление по SSH отключено",
            },
            status_code=403,
        )
    return None


def _require_bootstrap_enabled(cfg: dict) -> JSONResponse | None:
    if not cfg.get("anet_server_bootstrap_enabled"):
        return JSONResponse(
            {"ok": False, "error": "anet_server_bootstrap_enabled=false"},
            status_code=403,
        )
    return None


def _resolve_target_hosts(cfg: dict, requested: list[str] | None) -> tuple[list[str] | None, JSONResponse | None]:
    allowed = hosts_from_servers(list(cfg.get("servers") or []))
    if not allowed:
        return None, JSONResponse({"ok": False, "error": "список servers пуст"}, status_code=400)
    if requested is None:
        return sorted(allowed), None
    req = [h.strip() for h in requested if h and str(h).strip()]
    if not req:
        return None, JSONResponse({"ok": False, "error": "список hosts пуст"}, status_code=400)
    bad = [h for h in req if h not in allowed]
    if bad:
        return None, JSONResponse({"ok": False, "error": f"хост не из конфига servers: {bad}"}, status_code=400)
    return req, None


def _next_server_round_robin(servers: list[str], current: str | None) -> str | None:
    """Следующий сервер по round-robin (следующий в списке после current)."""
    if not servers:
        return None
    current = (current or "").strip()
    for i, s in enumerate(servers):
        if (s or "").strip() == current:
            next_i = (i + 1) % len(servers)
            return servers[next_i].strip()
    return servers[0].strip() if servers else None


def _run_check_loop():
    while True:
        cfg = load_config()
        servers = list(cfg.get("servers") or [])
        if not servers:
            log.warning("Список серверов пуст — проверки отключены")
            time.sleep(60)
            continue

        client_toml = Path(cfg["client_toml_path"])
        service_name = cfg["anet_service_name"]
        interval = max(15, cfg["check_interval_sec"])
        egress_url = cfg["egress_check_url"]
        egress_timeout = cfg.get("egress_check_timeout_sec", 10)
        try:
            current_address, keys = read_client_toml(client_toml)
            if not current_address:
                log.warning("Не удалось прочитать address из %s", client_toml)
                with _state_lock:
                    _state["last_error"] = "нет address в client.toml"
                    _state["last_check_at"] = time.time()
                time.sleep(interval)
                continue

            host, port = parse_address(current_address)
            anet_ok, anet_msg = False, "—"
            if keys:
                anet_ok, anet_msg = check_anet_reachable(host, port, keys)
            else:
                anet_msg = "нет ключей в client.toml"

            egress_ok, egress_ip = get_egress_ip(egress_url, timeout_sec=egress_timeout)
            server_ip = get_server_ip(host) if host else None
            egress_matches = egress_ok and server_ip and (egress_ip.strip() == server_ip.strip())

            with _state_lock:
                _state["current_server"] = current_address
                _state["egress_ip"] = egress_ip if egress_ok else None
                _state["server_ip"] = server_ip
                _state["anet_ok"] = anet_ok
                _state["egress_ok"] = egress_ok
                _state["last_check_at"] = time.time()
                need_switch = not anet_ok or not egress_matches

            if need_switch:
                reason = []
                if not anet_ok:
                    reason.append(f"ANet: {anet_msg}")
                if not egress_matches:
                    reason.append(f"egress {egress_ip or '?'} != server {server_ip or '?'}")
                log.warning("Переключение: %s", "; ".join(reason))

                next_addr = _next_server_round_robin(servers, current_address)
                if not next_addr or next_addr == current_address:
                    if len(servers) == 1:
                        now = time.time()
                        with _state_lock:
                            last_rs = _state.get("last_single_server_restart_at")
                            if last_rs is not None and (now - last_rs) < SINGLE_SERVER_RESTART_COOLDOWN_SEC:
                                time.sleep(interval)
                                continue
                        log.warning(
                            "Один сервер в servers — перезапуск %s без смены address",
                            service_name,
                        )
                        ok, msg = restart_anet_client(service_name)
                        with _state_lock:
                            _state["last_single_server_restart_at"] = time.time()
                            if ok:
                                _state["last_error"] = None
                            else:
                                _state["last_error"] = f"restart (один сервер): {msg}"
                        if ok:
                            reset_speed_baseline()
                            log.info("anet-client перезапущен (один сервер в конфиге)")
                        else:
                            log.error("Не удалось перезапустить %s: %s", service_name, msg)
                        time.sleep(interval)
                        continue

                    log.warning("Нет другого сервера для переключения")
                    with _state_lock:
                        _state["last_error"] = "нет другого сервера"
                    time.sleep(interval)
                    continue

                if set_client_toml_address(client_toml, next_addr):
                    ok, msg = restart_anet_client(service_name)
                    if ok:
                        with _state_lock:
                            _state["current_server"] = next_addr
                            _state["last_error"] = None
                        _record_switch(cfg, current_address, next_addr)
                        log.info("Переключено на %s, anet-client перезапущен", next_addr)
                    else:
                        with _state_lock:
                            _state["last_error"] = f"restart: {msg}"
                        log.error("Не удалось перезапустить %s: %s", service_name, msg)
                else:
                    with _state_lock:
                        _state["last_error"] = "не удалось записать client.toml"
                    log.error("Не удалось обновить address в %s", client_toml)

        except Exception as e:
            log.exception("Ошибка в цикле проверки: %s", e)
            with _state_lock:
                _state["last_error"] = str(e)
        time.sleep(interval)


@app.get("/", tags=["general"])
def root():
    return {"service": "anet-switcher", "docs": "/docs"}


@app.get("/health", tags=["general"])
def health():
    return {"status": "ok"}


@app.get("/client/stats", tags=["statistics"])
@app.get("/stats", tags=["statistics"])
def client_stats():
    """
    Статистика трафика клиента: JSON-файл (если задан client_stats_file) и/или
    счётчики интерфейса (Ubuntu: client_stats_network_iface → /proc/net/dev).
    """
    return build_client_stats_report(load_config())


@app.get("/metrics/speed", tags=["statistics"])
def metrics_speed():
    """
    Скорость по туннелю: производная rx/tx от тех же источников, что GET /client/stats.
    Опционально TCP-connect до host:port из servers (speed_include_server_tcp_rtt).
    """
    return build_speed_report(load_config())


@app.get("/updates/check", tags=["updates"])
def updates_check(
    include_diagnostics: bool = Query(
        False,
        description="Добавить объект diagnostics: кэш GitHub, разбор semver тегов, время SSH cat по нодам, метаданные файла тега клиента",
    ),
):
    """
    Сравнение тега из файла рядом с бинарником (клиент на этой машине, серверы по SSH)
    с последним релизом на GitHub. Нет файла или пустой файл — считается, что обновление нужно.
    """
    return build_updates_report(load_config(), diagnostics=include_diagnostics)


@app.post("/updates/apply", tags=["updates"])
def updates_apply(body: UpdatesApplyBody):
    """
    Скачивание релиза с GitHub, замена бинарников и файла тега. Конфиги client.toml/server.toml не меняются.
    Требует updates_apply_enabled=true; для серверов — remote_management_enabled и SSH.
    """
    cfg = load_config()
    if not cfg.get("updates_apply_enabled"):
        return JSONResponse(
            {"ok": False, "error": "updates_apply_enabled=false"},
            status_code=403,
        )

    server_hosts: list[str] | None = None
    if body.target in ("servers", "both"):
        err = _require_remote_mgmt(cfg)
        if err:
            return err
        hlist, bad = _resolve_target_hosts(cfg, body.hosts)
        if bad:
            return bad
        assert hlist is not None
        if not hlist:
            return JSONResponse({"ok": False, "error": "список servers пуст"}, status_code=400)
        server_hosts = hlist

    ver = (body.version or "latest").strip() or "latest"

    if body.background:
        if not try_begin_background_apply(cfg, body.target, ver, server_hosts):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "обновление уже выполняется",
                    "status": get_apply_status(),
                },
                status_code=409,
            )
        return JSONResponse(
            {
                "ok": True,
                "accepted": True,
                "message": "Обновление запущено в фоне; GET /updates/apply/status",
            },
            status_code=202,
        )

    if not try_reserve_apply_slot():
        return JSONResponse(
            {
                "ok": False,
                "error": "обновление уже выполняется",
                "status": get_apply_status(),
            },
            status_code=409,
        )
    try:
        result = run_apply(cfg, body.target, ver, server_hosts)
        code = 200 if result.get("ok") else 500
        return JSONResponse(result, status_code=code)
    finally:
        release_apply_slot()


@app.get(
    "/updates/apply/status",
    tags=["updates"],
    summary="Статус фонового apply",
)
def updates_apply_status():
    """
    Снимок прогресса фонового POST /updates/apply с background=true.
    Один процесс uvicorn — статус в памяти; при нескольких воркерах не шарится.
    """
    return get_apply_status()


@app.get("/servers/status", tags=["servers"])
def servers_status(
    include_diagnostics: bool = Query(
        False,
        description="Добавить по нодам diagnostics (хост, порты, A-запись, превью SSH-баннера) и общий блок diagnostics",
    ),
):
    """
    Статус всех серверов из конфига: ANet (handshake) и SSH (баннер).
    Для каждого сервера возвращаются ok/message и время проверки в мс.
    """
    cfg = load_config()
    servers = list(cfg.get("servers") or [])
    client_toml = Path(cfg["client_toml_path"])
    ssh_port = int(cfg.get("ssh_port", 22))
    result = []
    _, keys = read_client_toml(client_toml)
    k = keys or {}

    for address in servers:
        address = (address or "").strip()
        if not address:
            continue
        host, anet_port = parse_address(address)

        # ANet
        t0 = time.perf_counter()
        anet_ok, anet_msg = check_anet_reachable(host, anet_port, keys) if keys else (False, "нет ключей")
        anet_ms = int((time.perf_counter() - t0) * 1000)

        # SSH (баннер)
        t0 = time.perf_counter()
        ssh_ok, ssh_msg, ssh_banner = check_ssh_banner(
            host, ssh_port, banner_preview=include_diagnostics
        )
        ssh_ms = int((time.perf_counter() - t0) * 1000)

        row = {
            "server": address,
            "anet": {"ok": anet_ok, "message": anet_msg, "ms": anet_ms},
            "ssh": {"ok": ssh_ok, "message": ssh_msg, "ms": ssh_ms},
        }
        if include_diagnostics:
            d = {
                "parsed_host": host,
                "anet_port": anet_port,
                "ssh_port": ssh_port,
                "resolved_ipv4": get_server_ip(host),
            }
            if ssh_banner:
                d["ssh_banner_preview"] = ssh_banner
            row["diagnostics"] = d
        result.append(row)

    out: dict = {"servers": result}
    if include_diagnostics:
        out["diagnostics"] = {
            "client_toml_path": str(client_toml),
            "client_toml_keys": {
                "has_private_key": bool((k.get("private_key") or "").strip()),
                "has_server_pub_key": bool((k.get("server_pub_key") or "").strip()),
            },
        }
    return out


@app.post("/servers/bootstrap", tags=["servers"])
def servers_bootstrap(body: ServerBootstrapBody):
    """
    Первичная установка anet-server на «пустую» ноду: zip с GitHub, бинарник, anet.tag, server.toml, systemd unit.
    Требует remote_management_enabled и anet_server_bootstrap_enabled; занимает тот же слот, что POST /updates/apply.
    """
    cfg = load_config()
    be = _require_bootstrap_enabled(cfg)
    if be:
        return be
    err = _require_remote_mgmt(cfg)
    if err:
        return err

    targets: list[str] = []
    if body.host and str(body.host).strip():
        targets.append(str(body.host).strip())
    if body.hosts:
        for h in body.hosts:
            hs = str(h).strip()
            if hs and hs not in targets:
                targets.append(hs)
    if not targets:
        return JSONResponse({"ok": False, "error": "укажите host и/или непустой hosts"}, status_code=400)

    if not try_reserve_apply_slot():
        return JSONResponse(
            {
                "ok": False,
                "error": "занят слот обновления (идёт POST /updates/apply или другой bootstrap)",
            },
            status_code=409,
        )
    try:
        out = run_bootstrap(
            cfg,
            targets,
            body.version.strip() or "latest",
            (body.anet_listen or "0.0.0.0:8443").strip(),
            body.if_present,
            body.dry_run,
        )
        if not out.get("ok") and out.get("error") and not out.get("results"):
            code = 400 if out.get("error_code") == "host_not_allowlisted" else 500
            return JSONResponse(out, status_code=code)
        if any(r.get("http_status") == 409 for r in (out.get("results") or [])):
            return JSONResponse(out, status_code=409)
        code = 200 if out.get("ok") else 500
        return JSONResponse(out, status_code=code)
    finally:
        release_apply_slot()


@app.post("/servers/restart", tags=["servers"])
def servers_batch_restart(body: BatchRestartBody = Body(default_factory=BatchRestartBody)):
    """Перезапуск anet-server по SSH на всех или выбранных хостах из конфига."""
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    hosts, bad = _resolve_target_hosts(cfg, body.hosts)
    if bad:
        return bad
    assert hosts is not None
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    svc = cfg.get("anet_server_service_name") or "anet-server"
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    results = []
    for h in hosts:
        try:
            code, out, err_txt = systemd_remote_action(h, ssh_port, user, key_path, svc, "restart", timeout)
            results.append({"host": h, "ok": code == 0, "exit_code": code, "stdout": out, "stderr": err_txt})
        except Exception as e:
            log.warning("SSH restart %s: %s", h, e)
            results.append({"host": h, "ok": False, "exit_code": -1, "stdout": "", "stderr": str(e)})
    return {"ok": all(r["ok"] for r in results), "results": results}


@app.post("/servers/exec", tags=["servers"])
def servers_batch_exec(body: BatchExecBody):
    """Выполнить одну команду по SSH на нескольких хостах из конфига."""
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    prefixes = list(cfg.get("ssh_exec_allowed_prefixes") or [])
    if not exec_allowed(body.command, prefixes):
        return JSONResponse(
            {"ok": False, "error": "команда не проходит ssh_exec_allowed_prefixes"},
            status_code=400,
        )
    hosts, bad = _resolve_target_hosts(cfg, body.hosts)
    if bad:
        return bad
    assert hosts is not None
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    cmd_str = command_to_shell_string(body.command)
    results = []
    for h in hosts:
        try:
            log.warning("SSH exec %s: %s", h, cmd_str[:500])
            code, out, err_txt = run_remote_command(h, ssh_port, user, key_path, body.command, timeout)
            results.append({"host": h, "ok": code == 0, "exit_code": code, "stdout": out, "stderr": err_txt})
        except Exception as e:
            log.warning("SSH exec %s failed: %s", h, e)
            results.append({"host": h, "ok": False, "exit_code": -1, "stdout": "", "stderr": str(e)})
    return {"ok": all(r["ok"] for r in results), "results": results}


@app.post("/servers/{host}/stop", tags=["servers"])
def server_remote_stop(host: str):
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    servers = list(cfg.get("servers") or [])
    if not host_allowed(host, servers):
        return JSONResponse({"ok": False, "error": "host не из конфига servers"}, status_code=400)
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    svc = cfg.get("anet_server_service_name") or "anet-server"
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    try:
        code, out, err_txt = systemd_remote_action(host, ssh_port, user, key_path, svc, "stop", timeout)
        return {"ok": code == 0, "host": host, "exit_code": code, "stdout": out, "stderr": err_txt}
    except Exception as e:
        log.warning("SSH stop %s: %s", host, e)
        return JSONResponse({"ok": False, "host": host, "error": str(e)}, status_code=502)


@app.post("/servers/{host}/start", tags=["servers"])
def server_remote_start(host: str):
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    servers = list(cfg.get("servers") or [])
    if not host_allowed(host, servers):
        return JSONResponse({"ok": False, "error": "host не из конфига servers"}, status_code=400)
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    svc = cfg.get("anet_server_service_name") or "anet-server"
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    try:
        code, out, err_txt = systemd_remote_action(host, ssh_port, user, key_path, svc, "start", timeout)
        return {"ok": code == 0, "host": host, "exit_code": code, "stdout": out, "stderr": err_txt}
    except Exception as e:
        log.warning("SSH start %s: %s", host, e)
        return JSONResponse({"ok": False, "host": host, "error": str(e)}, status_code=502)


@app.post("/servers/{host}/restart", tags=["servers"])
def server_remote_restart(host: str):
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    servers = list(cfg.get("servers") or [])
    if not host_allowed(host, servers):
        return JSONResponse({"ok": False, "error": "host не из конфига servers"}, status_code=400)
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    svc = cfg.get("anet_server_service_name") or "anet-server"
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    try:
        code, out, err_txt = systemd_remote_action(host, ssh_port, user, key_path, svc, "restart", timeout)
        return {"ok": code == 0, "host": host, "exit_code": code, "stdout": out, "stderr": err_txt}
    except Exception as e:
        log.warning("SSH restart %s: %s", host, e)
        return JSONResponse({"ok": False, "host": host, "error": str(e)}, status_code=502)


@app.post("/servers/{host}/exec", tags=["servers"])
def server_remote_exec(host: str, body: ExecBody):
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    servers = list(cfg.get("servers") or [])
    if not host_allowed(host, servers):
        return JSONResponse({"ok": False, "error": "host не из конфига servers"}, status_code=400)
    prefixes = list(cfg.get("ssh_exec_allowed_prefixes") or [])
    if not exec_allowed(body.command, prefixes):
        return JSONResponse(
            {"ok": False, "error": "команда не проходит ssh_exec_allowed_prefixes"},
            status_code=400,
        )
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    cmd_str = command_to_shell_string(body.command)
    try:
        log.warning("SSH exec %s: %s", host, cmd_str[:500])
        code, out, err_txt = run_remote_command(host, ssh_port, user, key_path, body.command, timeout)
        return {"ok": code == 0, "host": host, "exit_code": code, "stdout": out, "stderr": err_txt}
    except Exception as e:
        log.warning("SSH exec %s failed: %s", host, e)
        return JSONResponse({"ok": False, "host": host, "error": str(e)}, status_code=502)


@app.get("/status", tags=["switcher"])
def status(
    include_speed: bool = Query(
        True,
        description="Добавить объект speed (как GET /metrics/speed): rx/tx, готовность, опционально TCP до servers",
    ),
):
    cfg = load_config()
    servers = list(cfg.get("servers") or [])
    with _state_lock:
        s = _state.copy()
    s.pop("last_single_server_restart_at", None)
    s["single_server"] = len(servers) == 1
    s["can_switch"] = len(servers) > 1
    if include_speed:
        s["speed"] = build_speed_report(cfg)
    return JSONResponse(s)


@app.post("/switch", tags=["switcher"])
def switch_next():
    """Принудительно переключить на следующий сервер по round-robin и перезапустить anet-client."""
    cfg = load_config()
    servers = list(cfg.get("servers") or [])
    client_toml = Path(cfg["client_toml_path"])
    service_name = cfg["anet_service_name"]

    if not servers:
        return JSONResponse({"ok": False, "error": "список серверов пуст"}, status_code=400)

    if len(servers) == 1:
        return JSONResponse(
            {
                "ok": False,
                "error": "в конфиге один сервер — переключение round-robin невозможно",
                "single_server": True,
                "can_switch": False,
            },
            status_code=400,
        )

    current_address, _ = read_client_toml(client_toml)
    next_addr = _next_server_round_robin(servers, current_address)
    if not next_addr:
        return JSONResponse({"ok": False, "error": "не удалось выбрать следующий сервер"}, status_code=400)

    if not set_client_toml_address(client_toml, next_addr):
        return JSONResponse({"ok": False, "error": "не удалось записать client.toml"}, status_code=500)

    ok, msg = restart_anet_client(service_name)
    if not ok:
        return JSONResponse({"ok": False, "error": f"restart: {msg}"}, status_code=500)

    with _state_lock:
        _state["current_server"] = next_addr
        _state["last_error"] = None
    _record_switch(cfg, current_address or "", next_addr)

    return {"ok": True, "switched_to": next_addr}


if __name__ == "__main__":
    import uvicorn
    cfg = load_config()
    uvicorn.run(
        "main:app",
        host=cfg["api_host"],
        port=cfg["api_port"],
        log_level="info",
    )
