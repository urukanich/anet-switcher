"""
ANet Switcher — сервис переключения клиента ANet при обрыве VPN (round-robin).
Основания для переподключения: в первую очередь egress IP ≠ IP сервера;
handshake ANet — диагностика и запасной критерий, если egress недоступен.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Body, FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.requests import Request

import anet_switcher.server_config_db as server_cfg_db
from anet_switcher.api_actor import reset_api_actor, set_api_actor
from anet_switcher.api_auth import check_http_api_auth, validate_api_auth_config
from anet_switcher.backup import backup_candidates, build_backup_zip
from anet_switcher.bandwidth_ssh import attach_bandwidth_to_server_rows
from anet_switcher.checker import (
    check_anet_reachable,
    ensure_client_toml_servers,
    get_egress_ip,
    get_server_ip,
    host_ports_equal,
    local_anet_client_install_report,
    next_server_round_robin,
    parse_address,
    pick_failover_target,
    read_client_toml,
    restart_anet_client,
    set_client_toml_address,
)
from anet_switcher.client_stats import build_client_stats_report
from anet_switcher.config import load_config
from anet_switcher.config_import import import_client_toml_from_path, import_server_toml_from_host
from anet_switcher.double_vpn import service as double_vpn_service
from anet_switcher.events import (
    changes_client_endpoint,
    configure_event_history,
    events_persisted,
    failover_confirm_required,
    list_events,
    need_switch_for_policy,
    normalize_failover_policy,
)
from anet_switcher.events import (
    emit as emit_event,
)
from anet_switcher.events import (
    history_max as events_history_max,
)
from anet_switcher.observability import collect_servers_status
from anet_switcher.rate_limit import check_post_rate_limit, is_dangerous_post_path
from anet_switcher.remote_ssh import (
    command_to_shell_string,
    exec_allowed,
    host_allowed,
    hosts_from_servers,
    run_remote_command,
)
from anet_switcher.server_bootstrap import run_bootstrap
from anet_switcher.server_configure import apply_client_template, config_status, run_configure, run_configure_rollback
from anet_switcher.server_runtime import host_server_runtime, remote_server_action
from anet_switcher.speed_metrics import build_speed_report, reset_speed_baseline
from anet_switcher.state_persist import load_persistent_state, save_persistent_state
from anet_switcher.switch_flap import compute_flap_report
from anet_switcher.updates import build_updates_report
from anet_switcher.updates_apply import (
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
# После switch/restart туннель ещё может отдавать IP предыдущего сервера — не крутить round-robin сразу.
EGRESS_SWITCH_GRACE_SEC = 120.0
# Сколько подряд confirmable-проверок (mismatch или joint ANet+egress fail) до смены endpoint.
EGRESS_MISMATCH_STREAK_NEED = 2


def _hydrate_state_from_disk(cfg: dict) -> None:
    sc, ls, hist = load_persistent_state(cfg)
    with _state_lock:
        _state["switches_count"] = sc
        _state["last_switch_at"] = ls
        _state["switch_history"] = hist


def _record_switch(cfg: dict, from_addr: str, to_addr: str, *, reason: str | None = None) -> None:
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
    detail: dict = {"from": from_addr, "to": to_addr}
    if reason:
        detail["reason"] = reason
    emit_event("switch", True, detail, cfg=cfg)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load_config()
    validate_api_auth_config(cfg)
    configure_event_history(int(cfg.get("event_history_max") or 0))
    _hydrate_state_from_disk(cfg)
    if cfg.get("servers"):
        t = threading.Thread(target=_run_check_loop, daemon=True)
        t.start()
        log.info(
            "ANet Switcher запущен, интервал %s с, failover_policy=%s",
            cfg["check_interval_sec"],
            normalize_failover_policy(cfg.get("failover_policy")),
        )
    else:
        log.info("Список серверов пуст — фоновые проверки не запущены")
    double_vpn_service.maybe_autostart(cfg)
    try:
        from anet_switcher.docker_lan import apply_docker_lan_routes

        lan = apply_docker_lan_routes(cfg)
        if lan.get("ok") and not lan.get("skipped"):
            log.info("docker LAN return-path ready via %s", lan.get("gateway"))
        elif not lan.get("ok"):
            log.warning("docker LAN return-path: %s", lan.get("error") or lan)
    except Exception as e:
        log.debug("docker LAN return-path startup: %s", e)

    def _delayed_docker_lan_heal() -> None:
        # ANet /1 часто появляется после старта процесса — добить return-path.
        for delay in (2.0, 8.0, 20.0):
            time.sleep(delay)
            try:
                _heal_double_vpn_routing(load_config(), after=f"startup+{int(delay)}s")
            except Exception as ex:
                log.debug("delayed docker LAN heal: %s", ex)

    threading.Thread(target=_delayed_docker_lan_heal, daemon=True).start()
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
            "bootstrap — первичная установка (anet_server_bootstrap_enabled); SQLite: шаблоны, группы хостов, audit",
        },
        {"name": "switcher", "description": "Состояние round-robin и принудительное переключение клиента"},
        {
            "name": "double-vpn",
            "description": "Outer WireGuard на хосте свитчера → трафик через ANet (double_vpn_enabled)",
        },
    ],
)


@app.middleware("http")
async def _post_rate_limit_middleware(request: Request, call_next):
    """Регистрируется до auth → на входе выполняется после auth (ключ IP[+actor])."""
    rl = check_post_rate_limit(request, load_config())
    if rl is not None:
        return rl
    return await call_next(request)


@app.middleware("http")
async def _dangerous_confirm_middleware(request: Request, call_next):
    """Опциональное подтверждение опасных POST (header / query / body.confirm). dry_run без confirm."""
    cfg = load_config()
    if not cfg.get("api_dangerous_post_confirm") or request.method != "POST":
        return await call_next(request)
    if not is_dangerous_post_path(request.url.path):
        return await call_next(request)

    hdr = (request.headers.get("x-confirm-action") or "").strip().lower()
    if hdr in ("1", "true", "yes", "on"):
        return await call_next(request)
    q = (request.query_params.get("confirm") or "").strip().lower()
    if q in ("1", "true", "yes", "on"):
        return await call_next(request)

    body = await request.body()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(request.scope, receive)

    confirmed = False
    dry_run = False
    if body:
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                confirmed = bool(data.get("confirm"))
                dry_run = bool(data.get("dry_run"))
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
            pass
    if dry_run or confirmed:
        return await call_next(request)
    return JSONResponse(
        {
            "ok": False,
            "error": "опасный POST: задайте confirm=true в JSON, ?confirm=1 или заголовок X-Confirm-Action: true "
            "(api_dangerous_post_confirm)",
            "error_code": "confirm_required",
        },
        status_code=400,
    )


@app.middleware("http")
async def _api_auth_middleware(request: Request, call_next):
    """Регистрируется последним → выполняется первым: actor в request.state + ContextVar."""
    cfg = load_config()
    resp = check_http_api_auth(request, cfg)
    if resp is not None:
        return resp
    actor = getattr(request.state, "api_actor", None)
    token = set_api_actor(actor if isinstance(actor, dict) else None)
    try:
        return await call_next(request)
    finally:
        reset_api_actor(token)


# Состояние (заполняется фоновым потоком)
_state = {
    "current_server": None,  # str address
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
    "monitor_started_at": None,
    "egress_mismatch_streak": 0,
    "joint_fail_streak": 0,
}
_state_lock = threading.Lock()


def _egress_switch_grace_remaining() -> float:
    """Секунд до конца grace (0 = можно переключать по egress mismatch)."""
    now = time.time()
    with _state_lock:
        anchors = [
            _state.get("last_switch_at"),
            _state.get("last_single_server_restart_at"),
            _state.get("monitor_started_at"),
        ]
    latest = max((float(a) for a in anchors if a is not None), default=None)
    if latest is None:
        return 0.0
    left = EGRESS_SWITCH_GRACE_SEC - (now - latest)
    return left if left > 0 else 0.0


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


class ConfigTemplateBody(BaseModel):
    name: str = Field(..., description="Уникальное имя шаблона")
    body: str = Field("", description="Текст server.toml с плейсхолдерами {ssh_host}, {anet_listen}, …")


class ClientConfigTemplateBody(BaseModel):
    name: str = Field(..., description="Уникальное имя шаблона client.toml")
    body: str = Field("", description="Полный текст client.toml")


class ImportServerTomlBody(BaseModel):
    host: str = Field(..., description="Хост из servers (SSH)")
    template_name: str | None = Field(
        None,
        description="Имя записи в server_templates; по умолчанию imported-server-<host>",
    )
    remote_path: str | None = Field(
        None,
        description="Путь к server.toml на ноде; по умолчанию anet_server_install_dir + имя toml из конфига",
    )


class ImportClientTomlBody(BaseModel):
    template_name: str | None = Field(None, description="Имя в client_templates; по умолчанию imported-client")
    path: str | None = Field(None, description="Локальный файл; по умолчанию client_toml_path из конфига")


class ConfigBindingBody(BaseModel):
    host: str
    template_name: str
    overrides: dict | str | None = Field(
        None,
        description="JSON-объект: anet_listen, install_dir, placeholders: {ключ: значение}",
    )


class ServersConfigureBody(BaseModel):
    hosts: list[str] | None = Field(
        None,
        description="null — все хосты из привязок; список — подмножество servers. Не задавать вместе с host_group / host_groups_any",
    )
    host_group: str | None = Field(
        None,
        description="Имя группы из GET /servers/config/host-groups; только с hosts=null. Хосты группы ∩ servers; без template_name — только с привязкой в БД",
    )
    host_groups_any: list[str] | None = Field(
        None,
        description="Несколько имён групп — объединение участников (теги); только с hosts=null; не вместе с host_group",
    )
    template_name: str | None = Field(None, description="На этот запуск подставить другой шаблон (тело из БД)")
    dry_run: bool = Field(False, description="true: не SFTP, только rendered_preview")
    restart: bool = Field(True, description="После заливки server.toml — systemctl restart сервиса сервера")
    confirm: bool = Field(False, description="При api_dangerous_post_confirm — явное подтверждение")


class ServersConfigureRollbackBody(BaseModel):
    hosts: list[str] | None = Field(
        None,
        description="null — все из servers; иначе подмножество. Нужен файл *.anet-switcher-prev на ноде",
    )
    restart: bool = Field(True, description="После отката — restart anet-server / compose")
    confirm: bool = Field(False, description="При api_dangerous_post_confirm — явное подтверждение")


class HostGroupCreateBody(BaseModel):
    name: str = Field(..., description="Уникальное имя группы SSH-хостов")


class HostGroupMembersPutBody(BaseModel):
    hosts: list[str] = Field(
        default_factory=list,
        description="Полный список хостов (IP/DNS как в servers); пустой список очищает группу. Каждый хост ∈ servers",
    )


class ClientApplyBody(BaseModel):
    template_name: str = Field(
        ..., description="Имя записи в client_templates (см. POST /servers/config/client-templates)"
    )
    dry_run: bool = Field(False, description="true: только превью, без записи на диск")
    restart: bool = Field(
        True,
        description="После записи client.toml — restart anet-client на машине свитчера",
    )


class MigrateToDockerBody(BaseModel):
    hosts: list[str] | None = Field(
        None,
        description="null — все хосты из servers; иначе IP/имена как в POST /servers/restart",
    )
    dry_run: bool = Field(False, description="true: только план без изменений на нодах")
    install_docker: bool = Field(
        False,
        description=(
            "true: если нет docker и/или `docker compose` — поставить на ноде (Ubuntu/Debian, apt). "
            "По умолчанию false: только проверка и ошибка docker_or_compose_missing"
        ),
    )
    confirm: bool = Field(False, description="При api_dangerous_post_confirm — явное подтверждение")


class DoubleVpnPeerBody(BaseModel):
    name: str = Field(..., description="Уникальное имя peer")
    address: str | None = Field(None, description="Опционально host/32 в подсети WG; иначе авто")
    confirm: bool = Field(False, description="При api_dangerous_post_confirm")


class DoubleVpnImportBody(BaseModel):
    conf_path: str | None = Field(
        None,
        description="Путь к серверному wg-quick conf на хосте (напр. /etc/wireguard/wg0.conf)",
    )
    conf_text: str | None = Field(None, description="Текст wg0.conf целиком (альтернатива conf_path)")
    replace_peers: bool = Field(
        False,
        description="true — очистить peers в SQLite перед импортом (полная миграция)",
    )
    confirm: bool = Field(False, description="При api_dangerous_post_confirm")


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
    write_client_toml: bool = Field(
        False,
        description="После успешного bootstrap записать client.toml на хост свитчера (только при одном хосте в запросе)",
    )
    client_address: str | None = Field(
        None,
        description="Endpoint клиента (host:port); пишется в [[servers]].dsn и legacy [main] address; "
        "по умолчанию host из SSH + порт из anet_listen",
    )
    bootstrap_server_template_name: str | None = Field(
        None,
        description="Имя записи в server_templates (только один host); иначе bootstrap-server-{хост}",
    )
    bootstrap_client_template_name: str | None = Field(
        None,
        description="Имя в client_templates при write_client_toml (только один host); иначе bootstrap-client-{хост}",
    )


class ServerBootstrapStackBody(BaseModel):
    """Полный цикл: клиент на свитчере → ключ по паролю → servers в switcher.toml → bootstrap сервера."""

    ssh_host: str = Field(..., description="IP или DNS удалённой ноды (тот же хост для SSH и anet-server)")
    ssh_port: int = Field(22, ge=1, le=65535)
    ssh_user: str = Field("root", description="Пользователь SSH для первого входа по паролю")
    ssh_password: str | None = Field(
        None,
        description="Пароль для одноразовой установки pubkey (как ssh-copy-id); дальше — ключ из ssh_key_path",
    )
    anet_listen: str = Field("0.0.0.0:8443", description="Listen для server.toml на ноде")
    servers_entry: str | None = Field(
        None,
        description="Строка для servers в switcher.toml (host:port VPN); иначе ssh_host + порт из anet_listen",
    )
    version: str = Field("latest", description="Тег релиза ANet для клиента и server zip")
    if_present: Literal["fail", "skip", "reinstall"] = Field("fail")
    dry_run: bool = Field(False, description="Без записей: план и local_anet_client")
    install_local_client: bool = Field(
        True,
        description="Скачать и поставить anet-client на машину свитчера, если нет бинарника/ключей",
    )
    force_local_client_reinstall: bool = Field(False, description="Переустановить клиент даже если уже есть")
    install_pubkey_with_password: bool = Field(
        True,
        description="Добавить ssh_key_path.pub в authorized_keys на ноде (нужен ssh_password)",
    )
    append_servers_entry: bool = Field(True, description="Добавить servers_entry в switcher.toml")
    write_client_toml: bool = Field(True, description="Записать client.toml и при наличии БД — client_templates")
    client_address: str | None = Field(
        None,
        description="Endpoint клиента (host:port / для [[servers]].dsn); иначе servers_entry или host:port из anet_listen",
    )
    bootstrap_server_template_name: str | None = None
    bootstrap_client_template_name: str | None = None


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


def _require_bootstrap_credentials_enabled(cfg: dict) -> JSONResponse | None:
    if not cfg.get("anet_bootstrap_credentials_enabled"):
        return JSONResponse(
            {
                "ok": False,
                "error": "anet_bootstrap_credentials_enabled=false (включите в switcher.toml или ANET_BOOTSTRAP_CREDENTIALS=1)",
            },
            status_code=403,
        )
    return None


def _require_configure_enabled(cfg: dict) -> JSONResponse | None:
    if not cfg.get("anet_server_configure_enabled"):
        return JSONResponse(
            {"ok": False, "error": "anet_server_configure_enabled=false"},
            status_code=403,
        )
    return None


def _binding_overrides_json(overrides: dict | str | None) -> str | None:
    if overrides is None:
        return None
    if isinstance(overrides, dict):
        return json.dumps(overrides, ensure_ascii=False)
    s = str(overrides).strip()
    return s or None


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


def _heal_double_vpn_routing(cfg: dict, *, after: str = "check") -> None:
    """Перепроверить fwmark→LAN и host_on_wan (после аптайма / рестарта anet-client)."""
    try:
        from anet_switcher.docker_lan import maybe_reapply_docker_lan_routes
        from anet_switcher.double_vpn.routing import (
            maybe_reapply_host_on_wan,
            maybe_reapply_wg_endpoint_routing,
        )

        lan = maybe_reapply_docker_lan_routes(cfg)
        if lan and lan.get("reapplied"):
            log.warning(
                "docker LAN return-path: repaired after %s (%s)",
                after,
                (lan.get("before") or {}).get("reason") or "broken",
            )
        ep = maybe_reapply_wg_endpoint_routing(cfg)
        if ep and ep.get("reapplied"):
            log.warning(
                "double_vpn endpoint_routing: repaired fwmark→LAN after %s (%s)",
                after,
                (ep.get("before") or {}).get("reason") or "broken",
            )
        how = maybe_reapply_host_on_wan(cfg)
        if how and how.get("ok") and not how.get("skipped"):
            log.info("host_on_wan: reapplied after %s", after)
    except Exception as e:
        log.debug("double_vpn routing reapply (%s): %s", after, e)


def _run_check_loop():
    with _state_lock:
        if _state.get("monitor_started_at") is None:
            _state["monitor_started_at"] = time.time()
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
            # anet-client / аптайм могут снести policy routing — чиним return-path и host_on_wan.
            _heal_double_vpn_routing(cfg, after="check")

            current_address, keys = read_client_toml(client_toml)
            ens = ensure_client_toml_servers(
                client_toml,
                servers,
                active=current_address or (servers[0] if servers else None),
                dsn_scheme=(cfg.get("client_toml_dsn_scheme") or "quic"),
            )
            if ens.get("changed"):
                log.info(
                    "В %s добавлены [[servers]] (%s шт., scheme=%s)",
                    client_toml,
                    ens.get("count"),
                    ens.get("scheme") or "quic",
                )
                ok_r, msg_r = restart_anet_client(cfg)
                if ok_r:
                    reset_speed_baseline()
                    log.info("anet-client перезапущен после автосоздания [[servers]]")
                    _heal_double_vpn_routing(cfg, after="servers_bootstrap_restart")
                else:
                    log.error("Перезапуск после [[servers]]: %s", msg_r)
                current_address, keys = read_client_toml(client_toml)
            elif not ens.get("ok") and ens.get("error"):
                log.warning("ensure [[servers]]: %s", ens.get("error"))

            if not current_address:
                log.warning("Не удалось прочитать address/dsn из %s", client_toml)
                with _state_lock:
                    _state["last_error"] = "нет address/[[servers]] в client.toml"
                    _state["last_check_at"] = time.time()
                time.sleep(interval)
                continue

            host, port = parse_address(current_address)
            anet_ok, anet_msg = False, "—"
            if keys:
                anet_ok, anet_msg = check_anet_reachable(host, port, keys)
            else:
                anet_msg = "нет ключей в client.toml"

            via_iface = (cfg.get("egress_via_iface") or "anet-client").strip() or None
            egress_ok, egress_ip = get_egress_ip(
                egress_url,
                timeout_sec=egress_timeout,
                via_iface=via_iface,
            )
            server_ip = get_server_ip(host) if host else None
            egress_matches = bool(egress_ok and server_ip and (egress_ip.strip() == server_ip.strip()))
            policy = normalize_failover_policy(cfg.get("failover_policy"))
            need_switch = need_switch_for_policy(
                policy,
                anet_ok=anet_ok,
                egress_ok=egress_ok,
                egress_matches=egress_matches,
            )

            confirmable = failover_confirm_required(
                anet_ok=anet_ok,
                egress_ok=egress_ok,
                egress_matches=egress_matches,
            )
            with _state_lock:
                if anet_ok and egress_ok and not egress_matches:
                    _state["egress_mismatch_streak"] = int(_state.get("egress_mismatch_streak") or 0) + 1
                    _state["joint_fail_streak"] = 0
                elif (not anet_ok) and (not egress_ok):
                    _state["joint_fail_streak"] = int(_state.get("joint_fail_streak") or 0) + 1
                    _state["egress_mismatch_streak"] = 0
                else:
                    _state["egress_mismatch_streak"] = 0
                    _state["joint_fail_streak"] = 0
                mismatch_streak = int(_state.get("egress_mismatch_streak") or 0)
                joint_streak = int(_state.get("joint_fail_streak") or 0)
                _state["current_server"] = current_address
                _state["egress_ip"] = egress_ip if egress_ok else None
                _state["server_ip"] = server_ip
                _state["anet_ok"] = anet_ok
                _state["egress_ok"] = egress_ok
                _state["last_check_at"] = time.time()

            if not anet_ok and egress_matches and policy != "switcher_full":
                log.info(
                    "ANet handshake: %s — игнор для switch (policy=%s, egress %s == server)",
                    anet_msg,
                    policy,
                    egress_ip,
                )

            # Confirmable: mismatch (settle) или joint ANet+egress fail (анти-блип DNS/timeout).
            if need_switch and confirmable:
                grace_left = _egress_switch_grace_remaining()
                if grace_left > 0:
                    log.info(
                        "failover confirm — grace ещё %.0f с после switch/restart, не переключаем "
                        "(anet_ok=%s egress_ok=%s match=%s)",
                        grace_left,
                        anet_ok,
                        egress_ok,
                        egress_matches,
                    )
                    time.sleep(interval)
                    continue
                streak = mismatch_streak if (anet_ok and egress_ok) else joint_streak
                if streak < EGRESS_MISMATCH_STREAK_NEED:
                    log.info(
                        "failover confirm — streak %s/%s, ждём (anet_ok=%s egress_ok=%s match=%s)",
                        streak,
                        EGRESS_MISMATCH_STREAK_NEED,
                        anet_ok,
                        egress_ok,
                        egress_matches,
                    )
                    time.sleep(interval)
                    continue

            if need_switch and (not anet_ok) and (not egress_ok):
                # Один повтор egress перед RR: частый DNS-блип вместе с handshake timeout.
                egress_ok2, egress_ip2 = get_egress_ip(
                    egress_url,
                    timeout_sec=egress_timeout,
                    via_iface=via_iface,
                )
                egress_matches2 = bool(egress_ok2 and server_ip and (egress_ip2.strip() == server_ip.strip()))
                if egress_ok2 and egress_matches2:
                    log.info(
                        "egress retry ok (%s == server) — отмена switch после joint fail",
                        egress_ip2,
                    )
                    with _state_lock:
                        _state["joint_fail_streak"] = 0
                        _state["egress_ok"] = True
                        _state["egress_ip"] = egress_ip2
                        _state["anet_ok"] = anet_ok
                    time.sleep(interval)
                    continue
                if egress_ok2 and not egress_matches2:
                    log.info(
                        "egress retry: %s != server %s — продолжаем как mismatch/align",
                        egress_ip2,
                        server_ip,
                    )
                    egress_ok = True
                    egress_ip = egress_ip2
                    egress_matches = False
                    need_switch = need_switch_for_policy(
                        policy,
                        anet_ok=anet_ok,
                        egress_ok=egress_ok,
                        egress_matches=egress_matches,
                    )
                    with _state_lock:
                        _state["joint_fail_streak"] = 0
                        _state["egress_ok"] = True
                        _state["egress_ip"] = egress_ip

            if need_switch:
                reason_parts = []
                if not anet_ok:
                    reason_parts.append(f"ANet: {anet_msg}")
                if not egress_matches:
                    reason_parts.append(f"egress {egress_ip or '?'} != server {server_ip or '?'}")
                reason_str = "; ".join(reason_parts) or policy
                log.warning("Переключение (%s): %s", policy, reason_str)

                # client_native / один сервер: только restart без смены endpoint
                do_change_endpoint = changes_client_endpoint(policy) and len(servers) > 1
                if not do_change_endpoint:
                    now = time.time()
                    with _state_lock:
                        last_rs = _state.get("last_single_server_restart_at")
                        if last_rs is not None and (now - last_rs) < SINGLE_SERVER_RESTART_COOLDOWN_SEC:
                            time.sleep(interval)
                            continue
                    why = "client_native" if not changes_client_endpoint(policy) else "один сервер"
                    log.warning("Перезапуск %s без смены endpoint (%s)", service_name, why)
                    ok, msg = restart_anet_client(cfg)
                    if ok:
                        _heal_double_vpn_routing(cfg, after="client_restart")
                    with _state_lock:
                        _state["last_single_server_restart_at"] = time.time()
                        _state["egress_mismatch_streak"] = 0
                        _state["joint_fail_streak"] = 0
                        if ok:
                            _state["last_error"] = None
                        else:
                            _state["last_error"] = f"restart ({why}): {msg}"
                    emit_event(
                        "single_server_restart",
                        ok,
                        {
                            "service": service_name,
                            "policy": policy,
                            "reason": reason_str,
                            "message": msg,
                        },
                        cfg=cfg,
                    )
                    if ok:
                        reset_speed_baseline()
                        log.info("anet-client перезапущен (%s)", why)
                    else:
                        log.error("Не удалось перезапустить %s: %s", service_name, msg)
                    time.sleep(interval)
                    continue

                # egress_first / switcher_full: если фактический egress уже в пуле —
                # выровнять endpoint на него (не крутить blind round-robin).
                next_addr, pick_how = pick_failover_target(
                    servers,
                    current_address,
                    egress_ip if egress_ok else None,
                )
                if not next_addr or host_ports_equal(next_addr, current_address):
                    log.warning("Нет другого сервера для переключения")
                    with _state_lock:
                        _state["last_error"] = "нет другого сервера"
                    time.sleep(interval)
                    continue

                reason_full = reason_str
                if pick_how == "align_egress":
                    reason_full = f"{reason_str}; align_egress→{next_addr}"
                    log.info(
                        "failover: egress %s ∈ servers — sync endpoint на %s (вместо round-robin)",
                        egress_ip,
                        next_addr,
                    )

                if set_client_toml_address(
                    client_toml,
                    next_addr,
                    servers_pool=servers,
                    dsn_scheme=(cfg.get("client_toml_dsn_scheme") or "quic"),
                ):
                    # Soft-align: туннель уже выходит через нужный IP (anet_ok) —
                    # только правка client.toml, без restart.
                    soft_align = pick_how == "align_egress" and anet_ok and egress_ok
                    if soft_align:
                        with _state_lock:
                            _state["current_server"] = next_addr
                            _state["last_error"] = None
                            _state["egress_mismatch_streak"] = 0
                            _state["joint_fail_streak"] = 0
                            _state["last_single_server_restart_at"] = time.time()
                        _record_switch(cfg, current_address, next_addr, reason=reason_full)
                        emit_event(
                            "align_egress",
                            True,
                            {
                                "from": current_address,
                                "to": next_addr,
                                "egress_ip": egress_ip,
                                "policy": policy,
                                "restart": False,
                            },
                            cfg=cfg,
                        )
                        log.info(
                            "Endpoint синхронизирован с egress %s → %s (без restart)",
                            egress_ip,
                            next_addr,
                        )
                    else:
                        ok, msg = restart_anet_client(cfg)
                        if ok:
                            _heal_double_vpn_routing(cfg, after="failover_restart")
                            with _state_lock:
                                _state["current_server"] = next_addr
                                _state["last_error"] = None
                                _state["egress_mismatch_streak"] = 0
                                _state["joint_fail_streak"] = 0
                                _state["last_single_server_restart_at"] = time.time()
                            _record_switch(cfg, current_address, next_addr, reason=reason_full)
                            log.info(
                                "Переключено на %s (%s), anet-client перезапущен",
                                next_addr,
                                pick_how,
                            )
                        else:
                            with _state_lock:
                                _state["last_error"] = f"restart: {msg}"
                            log.error("Не удалось перезапустить %s: %s", service_name, msg)
                else:
                    with _state_lock:
                        _state["last_error"] = "не удалось записать client.toml"
                    log.error("Не удалось обновить address/[[servers]] в %s", client_toml)

        except Exception as e:
            log.exception("Ошибка в цикле проверки: %s", e)
            with _state_lock:
                _state["last_error"] = str(e)
        time.sleep(interval)


@app.get("/", tags=["general"])
def root():
    return {
        "service": "anet-switcher",
        "docs": "/docs",
        "ui": "/ui/",
        "events": "/events",
    }


@app.get("/health", tags=["general"])
def health():
    return {"status": "ok"}


@app.get("/backup/manifest", tags=["general"])
def backup_manifest(
    include_client_toml: bool = Query(True, description="Включать client_toml_path в список"),
):
    """Список локальных файлов для бэкапа (без SSH-ключей)."""
    cfg = load_config()
    items = backup_candidates(cfg, include_client_toml=include_client_toml)
    return {
        "ok": True,
        "items": items,
        "note": "ssh_key_path не входит в архив — копируйте ключ отдельно",
    }


@app.get("/backup", tags=["general"])
def backup_download(
    include_client_toml: bool = Query(True, description="Включить client.toml в zip"),
):
    """
    Zip: switcher.toml, state JSON, SQLite config DB, опционально client.toml.
    SSH private key не включается.
    """
    cfg = load_config()
    data, meta = build_backup_zip(cfg, include_client_toml=include_client_toml)
    if not meta.get("included"):
        return JSONResponse(
            {"ok": False, "error": "нет файлов для архива", "manifest": meta},
            status_code=404,
        )
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="anet-switcher-backup-{stamp}.zip"',
            "X-Backup-Included": str(len(meta.get("included") or [])),
        },
    )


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
        emit_event(
            "apply",
            bool(result.get("ok")),
            {
                "target": body.target,
                "version": ver,
                "tag": result.get("tag"),
                "error": result.get("error"),
                "background": False,
            },
            cfg=cfg,
        )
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
    include_icmp: bool = Query(
        False,
        description="Добавить по нодам icmp: один ICMP echo (icmplib) до хоста; по умолчанию выкл.",
    ),
):
    """
    Статус всех серверов из конфига: ANet (handshake) и SSH (баннер).
    Пробы по умолчанию с underlay (probe_via_iface / lan / eth0; off — default route).
    Для каждого сервера возвращаются ok/message и время проверки в мс.
    """
    cfg = load_config()
    out = collect_servers_status(
        cfg,
        include_diagnostics=include_diagnostics,
        include_icmp=include_icmp,
    )
    for row in out.get("servers") or []:
        host = (row.get("host") or "").strip()
        if not host:
            addr = (row.get("server") or "").strip()
            host, _ = parse_address(addr) if addr else ("", None)
        if host:
            row["runtime"] = host_server_runtime(cfg, host)
    out["default_server_runtime"] = cfg.get("server_runtime") or "systemd"
    return out


@app.get("/servers/observability", tags=["servers"])
def servers_observability(
    include_icmp: bool = Query(
        True,
        description="Включить ICMP (icmplib) по каждой ноде; выключить при отсутствии CAP_NET_RAW",
    ),
    include_speed: bool = Query(
        True,
        description="Добавить объект speed как у GET /metrics/speed (туннель, опционально TCP RTT по конфигу)",
    ),
    include_diagnostics: bool = Query(
        False,
        description="Как у GET /servers/status?include_diagnostics=true",
    ),
    include_bandwidth: bool = Query(
        False,
        description="Тяжёлый замер полосы по SSH (dd нулей); нужен remote_management и observability_bandwidth_probe_enabled в конфиге",
    ),
):
    """
    Единый снимок наблюдаемости: статус нод (ANet, SSH, опционально ICMP) и при необходимости скорость туннеля.
    Не требует изменений upstream ANet.
    """
    cfg = load_config()
    out: dict = {
        "ok": True,
        "collected_at": time.time(),
        **collect_servers_status(
            cfg,
            include_diagnostics=include_diagnostics,
            include_icmp=include_icmp,
        ),
    }
    for row in out.get("servers") or []:
        addr = (row.get("server") or "").strip()
        host, _ = parse_address(addr) if addr else ("", 0)
        if host:
            row["runtime"] = host_server_runtime(cfg, host)
    out["default_server_runtime"] = cfg.get("server_runtime") or "systemd"
    if include_speed:
        out["speed"] = build_speed_report(cfg)
    else:
        out["speed"] = None
    if include_bandwidth:
        attach_bandwidth_to_server_rows(cfg, out.get("servers") or [])
    return out


@app.post("/servers/bootstrap", tags=["servers"])
def servers_bootstrap(body: ServerBootstrapBody):
    """
    Первичная установка anet-server на «пустую» ноду: zip с GitHub, бинарник, anet.tag, server.toml (TLS на свитчере,
    ключи как anet-keygen), systemd unit. Опционально write_client_toml + client_address.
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
            write_client_toml=bool(body.write_client_toml),
            client_address=(str(body.client_address).strip() if body.client_address else None),
            bootstrap_server_template_name=(
                str(body.bootstrap_server_template_name).strip() if body.bootstrap_server_template_name else None
            ),
            bootstrap_client_template_name=(
                str(body.bootstrap_client_template_name).strip() if body.bootstrap_client_template_name else None
            ),
        )
        emit_event(
            "bootstrap",
            bool(out.get("ok")),
            {
                "hosts": targets,
                "version": body.version.strip() or "latest",
                "dry_run": bool(body.dry_run),
                "error": out.get("error"),
            },
            cfg=cfg,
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


@app.post("/servers/bootstrap/stack", tags=["servers"])
def servers_bootstrap_stack(body: ServerBootstrapStackBody):
    """
    Полный bootstrap: при необходимости установить **anet-client** на машину свитчера, по паролю добавить **ssh**-ключ
    на ноду, дописать **servers** в `switcher.toml`, затем обычный **POST /servers/bootstrap** для ноды.
    Требует **anet_bootstrap_credentials_enabled**, **remote_management_enabled**, **anet_server_bootstrap_enabled**.
    Пароль передавайте только по защищённому каналу (HTTPS / приватная сеть).
    """
    from anet_switcher.server_bootstrap_workspace import run_bootstrap_stack

    cfg = load_config()
    ce = _require_bootstrap_credentials_enabled(cfg)
    if ce:
        return ce
    be = _require_bootstrap_enabled(cfg)
    if be:
        return be
    err = _require_remote_mgmt(cfg)
    if err:
        return err

    if not try_reserve_apply_slot():
        return JSONResponse(
            {
                "ok": False,
                "error": "занят слот обновления (идёт POST /updates/apply или другой bootstrap)",
            },
            status_code=409,
        )
    try:
        out = run_bootstrap_stack(
            cfg,
            ssh_host=str(body.ssh_host).strip(),
            ssh_port=int(body.ssh_port),
            ssh_user=str(body.ssh_user).strip(),
            ssh_password=str(body.ssh_password).strip() if body.ssh_password else None,
            anet_listen=(body.anet_listen or "0.0.0.0:8443").strip(),
            servers_entry=(str(body.servers_entry).strip() if body.servers_entry else None),
            version=body.version.strip() or "latest",
            if_present=body.if_present,
            dry_run=bool(body.dry_run),
            install_local_client=bool(body.install_local_client),
            force_local_client_reinstall=bool(body.force_local_client_reinstall),
            install_pubkey_with_password=bool(body.install_pubkey_with_password),
            append_servers_entry_flag=bool(body.append_servers_entry),
            write_client_toml=bool(body.write_client_toml),
            client_address=(str(body.client_address).strip() if body.client_address else None),
            bootstrap_server_template_name=(
                str(body.bootstrap_server_template_name).strip() if body.bootstrap_server_template_name else None
            ),
            bootstrap_client_template_name=(
                str(body.bootstrap_client_template_name).strip() if body.bootstrap_client_template_name else None
            ),
            run_bootstrap_fn=run_bootstrap,
        )
        emit_event(
            "bootstrap_stack",
            bool(out.get("ok")),
            {
                "ssh_host": str(body.ssh_host).strip(),
                "version": body.version.strip() or "latest",
                "dry_run": bool(body.dry_run),
                "error": out.get("error"),
            },
            cfg=cfg,
        )
        code = 200 if out.get("ok") else 500
        if not out.get("ok"):
            inner = out.get("bootstrap") or {}
            if inner.get("error_code") == "host_not_allowlisted":
                code = 400
        return JSONResponse(out, status_code=code)
    finally:
        release_apply_slot()


@app.get("/servers/config/status", tags=["servers"])
def servers_config_get_status():
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    st = config_status(cfg)
    if not st.get("ok"):
        return JSONResponse(st, status_code=503)
    return st


@app.get("/servers/config/audit", tags=["servers"])
def servers_config_audit(limit: int = Query(100, ge=1, le=500, description="Число последних записей журнала")):
    """Журнал применений: **configure**, **bootstrap**, **apply_client** (SQLite **apply_audit**)."""
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    return server_cfg_db.list_audit_log(cfg, limit)


@app.get("/servers/config/host-groups", tags=["servers"])
def servers_config_host_groups_list():
    """Группы SSH-хостов для массового **POST /servers/configure** (**host_group**)."""
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    return {"host_groups": server_cfg_db.list_host_groups(cfg)}


@app.post("/servers/config/host-groups", tags=["servers"])
def servers_config_host_groups_create(body: HostGroupCreateBody):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    try:
        return server_cfg_db.create_host_group(cfg, str(body.name).strip())
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except sqlite3.IntegrityError:
        return JSONResponse({"ok": False, "error": "группа с таким именем уже есть"}, status_code=409)


@app.delete("/servers/config/host-groups/{name}", tags=["servers"])
def servers_config_host_groups_delete(name: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    ok, err = server_cfg_db.delete_host_group(cfg, name)
    if ok:
        return {"ok": True, "deleted": name}
    return JSONResponse({"ok": False, "error": err or "не найдена"}, status_code=404)


@app.get("/servers/config/host-groups/{name}", tags=["servers"])
def servers_config_host_groups_get(name: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    members = server_cfg_db.get_host_group_member_hosts(cfg, name)
    groups = server_cfg_db.list_host_groups(cfg)
    row = next((g for g in groups if g.get("name") == name), None)
    if not row:
        return JSONResponse({"ok": False, "error": "группа не найдена"}, status_code=404)
    return {"ok": True, "name": name, "id": row.get("id"), "members": members}


@app.put("/servers/config/host-groups/{name}/members", tags=["servers"])
def servers_config_host_groups_put_members(name: str, body: HostGroupMembersPutBody):
    """Полная замена списка хостов в группе; каждый хост должен быть в **servers** конфига."""
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    allowed = set(hosts_from_servers(list(cfg.get("servers") or [])))
    if not allowed:
        return JSONResponse({"ok": False, "error": "список servers пуст"}, status_code=400)
    out = server_cfg_db.replace_host_group_members(cfg, name, body.hosts, allowed_hosts=allowed)
    if not out.get("ok"):
        code = 404 if out.get("error_code") == "host_group_not_found" else 400
        return JSONResponse(out, status_code=code)
    return out


@app.get("/servers/config/templates", tags=["servers"])
def servers_config_templates_list():
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    return {"templates": server_cfg_db.list_templates(cfg)}


@app.get("/servers/config/templates/{name}", tags=["servers"])
def servers_config_templates_get(name: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    t = server_cfg_db.get_template(cfg, name)
    if not t:
        return JSONResponse({"ok": False, "error": "шаблон не найден"}, status_code=404)
    return t


@app.post("/servers/config/templates", tags=["servers"])
def servers_config_templates_upsert(body: ConfigTemplateBody):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    try:
        return server_cfg_db.upsert_template(cfg, body.name, body.body)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.delete("/servers/config/templates/{name}", tags=["servers"])
def servers_config_templates_delete(name: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    ok, err = server_cfg_db.delete_template(cfg, name)
    if ok:
        return {"ok": True, "deleted": name}
    if err == "шаблон не найден":
        return JSONResponse({"ok": False, "error": err}, status_code=404)
    return JSONResponse({"ok": False, "error": err or "ошибка"}, status_code=409)


@app.get("/servers/config/bindings", tags=["servers"])
def servers_config_bindings_list():
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    return {"bindings": server_cfg_db.list_bindings(cfg)}


@app.post("/servers/config/bindings", tags=["servers"])
def servers_config_bindings_upsert(body: ConfigBindingBody):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    try:
        server_cfg_db.upsert_binding(cfg, body.host, body.template_name, _binding_overrides_json(body.overrides))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return {"ok": True, "host": body.host}


@app.delete("/servers/config/bindings/{host}", tags=["servers"])
def servers_config_bindings_delete(host: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    if not server_cfg_db.delete_binding(cfg, host):
        return JSONResponse({"ok": False, "error": "нет привязки"}, status_code=404)
    return {"ok": True, "host": host}


@app.post("/servers/config/import/server", tags=["servers"])
def servers_config_import_server(body: ImportServerTomlBody):
    """Пайплайн «из инфраструктуры»: прочитать server.toml с ноды по SSH и сохранить как шаблон в SQLite."""
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    out = import_server_toml_from_host(cfg, body.host, body.template_name, body.remote_path)
    if not out.get("ok"):
        code = 400 if out.get("error_code") == "host_not_in_servers" else 502
        return JSONResponse(out, status_code=code)
    return out


@app.post("/servers/config/import/client", tags=["servers"])
def servers_config_import_client(body: ImportClientTomlBody):
    """Пайплайн «из инфраструктуры»: сохранить локальный client.toml в SQLite как шаблон."""
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    out = import_client_toml_from_path(cfg, body.template_name, body.path)
    if not out.get("ok"):
        return JSONResponse(out, status_code=400)
    return out


@app.get("/servers/config/client-templates", tags=["servers"])
def servers_config_client_templates_list():
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    return {"client_templates": server_cfg_db.list_client_templates(cfg)}


@app.get("/servers/config/client-templates/{name}", tags=["servers"])
def servers_config_client_templates_get(name: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    t = server_cfg_db.get_client_template(cfg, name)
    if not t:
        return JSONResponse({"ok": False, "error": "не найден"}, status_code=404)
    return t


@app.post("/servers/config/client-templates", tags=["servers"])
def servers_config_client_templates_upsert(body: ClientConfigTemplateBody):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    try:
        from anet_switcher.checker import analyze_client_toml_text

        meta = server_cfg_db.upsert_client_template(cfg, body.name, body.body)
        fmt = analyze_client_toml_text(body.body or "")
        return {**meta, "client_toml_format": fmt}
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.delete("/servers/config/client-templates/{name}", tags=["servers"])
def servers_config_client_templates_delete(name: str):
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    ok, err = server_cfg_db.delete_client_template(cfg, name)
    if ok:
        return {"ok": True, "deleted": name}
    return JSONResponse({"ok": False, "error": err or "не найден"}, status_code=404)


@app.post("/servers/config/apply-client", tags=["servers"])
def servers_config_apply_client(body: ClientApplyBody):
    """
    Записать шаблон **client.toml** из SQLite в **client_toml_path** и опционально перезапустить **anet-client** локально.
    Слот тот же, что у **POST /servers/configure** и **POST /updates/apply** (**409** при занятости). SSH не нужен.
    """
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    if not try_reserve_apply_slot():
        return JSONResponse(
            {
                "ok": False,
                "error": "занят слот (идёт apply, bootstrap или другой configure/apply-client)",
            },
            status_code=409,
        )
    try:
        out = apply_client_template(
            cfg,
            str(body.template_name).strip(),
            dry_run=bool(body.dry_run),
            restart=bool(body.restart),
        )
        emit_event(
            "apply_client",
            bool(out.get("ok")),
            {
                "template_name": str(body.template_name).strip(),
                "dry_run": bool(body.dry_run),
                "restart": bool(body.restart),
                "error": out.get("error"),
            },
            cfg=cfg,
        )
        if not out.get("ok") and out.get("error_code") == "client_template_not_found":
            return JSONResponse(out, status_code=404)
        if out.get("ok") and out.get("restarted"):
            reset_speed_baseline()
        code = 200 if out.get("ok") else 500
        return JSONResponse(out, status_code=code)
    finally:
        release_apply_slot()


@app.post("/servers/configure", tags=["servers"])
def servers_configure(body: ServersConfigureBody):
    """
    Заливка server.toml по шаблону из SQLite и привязкам host → template; опционально restart сервиса.
    """
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    if not try_reserve_apply_slot():
        return JSONResponse(
            {
                "ok": False,
                "error": "занят слот (идёт apply или bootstrap)",
            },
            status_code=409,
        )
    try:
        tn = (body.template_name or "").strip() or None
        hg = (body.host_group or "").strip() or None
        hga = list(body.host_groups_any) if body.host_groups_any else None
        out = run_configure(
            cfg,
            body.hosts,
            tn,
            body.dry_run,
            body.restart,
            host_group=hg,
            host_groups_any=hga,
        )
        emit_event(
            "configure",
            bool(out.get("ok")),
            {
                "hosts": body.hosts,
                "template_name": tn,
                "host_group": hg,
                "dry_run": bool(body.dry_run),
                "restart": bool(body.restart),
                "error": out.get("error"),
                "error_code": out.get("error_code"),
            },
            cfg=cfg,
        )
        ec = out.get("error_code")
        if ec in (
            "host_not_in_servers",
            "configure_hosts_and_group_mutual",
            "configure_host_group_exclusive",
            "configure_host_group_empty",
            "configure_host_group_not_in_servers",
            "configure_host_group_no_bindings",
            "configure_host_groups_any_empty",
            "configure_host_groups_union_missing",
        ):
            return JSONResponse(out, status_code=400)
        code = 200 if out.get("ok") else 500
        return JSONResponse(out, status_code=code)
    finally:
        release_apply_slot()


@app.post("/servers/configure/rollback", tags=["servers"])
def servers_configure_rollback(body: ServersConfigureRollbackBody = Body(default_factory=ServersConfigureRollbackBody)):
    """Откат server.toml из {path}.anet-switcher-prev (после configure); опционально restart."""
    cfg = load_config()
    ce = _require_configure_enabled(cfg)
    if ce:
        return ce
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    if not try_reserve_apply_slot():
        return JSONResponse(
            {"ok": False, "error": "занят слот (идёт apply, bootstrap или configure)"},
            status_code=409,
        )
    try:
        out = run_configure_rollback(cfg, body.hosts, restart=bool(body.restart))
        emit_event(
            "configure_rollback",
            bool(out.get("ok")),
            {
                "hosts": body.hosts,
                "restart": bool(body.restart),
                "error": out.get("error"),
                "error_code": out.get("error_code"),
                "results_ok": sum(1 for r in (out.get("results") or []) if r.get("ok")),
            },
            cfg=cfg,
        )
        if out.get("error_code") in ("host_not_in_servers", "hosts_empty"):
            return JSONResponse(out, status_code=400)
        code = 200 if out.get("ok") else 500
        return JSONResponse(out, status_code=code)
    finally:
        release_apply_slot()


@app.post("/servers/migrate-to-docker", tags=["servers"])
def servers_migrate_to_docker(body: MigrateToDockerBody = Body(default_factory=MigrateToDockerBody)):
    """
    Миграция anet-server с systemd на Docker Compose на выбранных хостах.
    Нужны remote_management_enabled; docker+compose на ноде (или install_docker=true).
    Событие kind=migrate_to_docker.
    """
    cfg = load_config()
    err = _require_remote_mgmt(cfg)
    if err:
        return err
    if not try_reserve_apply_slot():
        return JSONResponse(
            {"ok": False, "error": "занят слот (идёт apply, bootstrap или configure)"},
            status_code=409,
        )
    try:
        from anet_switcher.migrate_to_docker import run_migrate_to_docker

        out = run_migrate_to_docker(
            cfg,
            body.hosts,
            dry_run=bool(body.dry_run),
            install_docker=bool(body.install_docker),
        )
        emit_event(
            "migrate_to_docker",
            bool(out.get("ok")),
            {
                "hosts": body.hosts,
                "dry_run": bool(body.dry_run),
                "install_docker": bool(body.install_docker),
                "error": out.get("error"),
                "results_ok": sum(1 for r in (out.get("results") or []) if r.get("ok")),
                "results_total": len(out.get("results") or []),
            },
            cfg=cfg,
        )
        if out.get("error_code") in ("host_not_in_servers", "hosts_empty"):
            return JSONResponse(out, status_code=400)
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
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    results = []
    for h in hosts:
        try:
            code, out, err_txt = remote_server_action(
                cfg, h, "restart", ssh_port=ssh_port, user=user, key_path=key_path, timeout=timeout
            )
            results.append(
                {
                    "host": h,
                    "ok": code == 0,
                    "exit_code": code,
                    "stdout": out,
                    "stderr": err_txt,
                    "runtime": host_server_runtime(cfg, h),
                }
            )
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
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    try:
        code, out, err_txt = remote_server_action(
            cfg, host, "stop", ssh_port=ssh_port, user=user, key_path=key_path, timeout=timeout
        )
        return {
            "ok": code == 0,
            "host": host,
            "exit_code": code,
            "stdout": out,
            "stderr": err_txt,
            "runtime": host_server_runtime(cfg, host),
        }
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
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    try:
        code, out, err_txt = remote_server_action(
            cfg, host, "start", ssh_port=ssh_port, user=user, key_path=key_path, timeout=timeout
        )
        return {
            "ok": code == 0,
            "host": host,
            "exit_code": code,
            "stdout": out,
            "stderr": err_txt,
            "runtime": host_server_runtime(cfg, host),
        }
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
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    try:
        code, out, err_txt = remote_server_action(
            cfg, host, "restart", ssh_port=ssh_port, user=user, key_path=key_path, timeout=timeout
        )
        return {
            "ok": code == 0,
            "host": host,
            "exit_code": code,
            "stdout": out,
            "stderr": err_txt,
            "runtime": host_server_runtime(cfg, host),
        }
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
        False,
        description="Добавить объект speed (как GET /metrics/speed): rx/tx, готовность, опционально TCP до servers",
    ),
):
    cfg = load_config()
    servers = list(cfg.get("servers") or [])
    policy = normalize_failover_policy(cfg.get("failover_policy"))
    with _state_lock:
        s = _state.copy()
    s.pop("last_single_server_restart_at", None)
    s.pop("monitor_started_at", None)
    s.pop("egress_mismatch_streak", None)
    s.pop("joint_fail_streak", None)
    s["single_server"] = len(servers) == 1
    s["can_switch"] = len(servers) > 1 and changes_client_endpoint(policy)
    s["failover_policy"] = policy
    s["client_runtime"] = cfg.get("client_runtime") or "systemd"
    s["server_runtime"] = cfg.get("server_runtime") or "systemd"
    s["double_vpn_enabled"] = bool(cfg.get("double_vpn_enabled"))
    s["local_anet_client"] = local_anet_client_install_report(cfg)
    try:
        from anet_switcher.docker_lan import docker_lan_status

        s["docker_lan_routing"] = docker_lan_status(cfg)
    except Exception:
        s["docker_lan_routing"] = {"ok": False, "error": "status_failed"}
    flap = compute_flap_report(s.get("switch_history"))
    s["flap"] = flap["flap"]
    s["flap_count"] = flap["flap_count"]
    s["last_flap_at"] = flap["last_flap_at"]
    if include_speed:
        s["speed"] = build_speed_report(cfg)
    return JSONResponse(s)


@app.get("/double-vpn/status", tags=["double-vpn"])
def double_vpn_status():
    cfg = load_config()
    out = double_vpn_service.status(cfg)
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    return out


@app.post("/double-vpn/start", tags=["double-vpn"])
def double_vpn_start(body: dict | None = Body(default=None)):
    cfg = load_config()
    out = double_vpn_service.start(cfg)
    emit_event("double_vpn", bool(out.get("ok")), {"action": "start", "error": out.get("error")}, cfg=cfg)
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    return JSONResponse(out, status_code=200 if out.get("ok") else 500)


@app.post("/double-vpn/stop", tags=["double-vpn"])
def double_vpn_stop(body: dict | None = Body(default=None)):
    cfg = load_config()
    out = double_vpn_service.stop(cfg)
    emit_event("double_vpn", bool(out.get("ok")), {"action": "stop", "error": out.get("error")}, cfg=cfg)
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    return JSONResponse(out, status_code=200 if out.get("ok") else 500)


@app.get("/double-vpn/peers", tags=["double-vpn"])
def double_vpn_peers_list():
    cfg = load_config()
    out = double_vpn_service.list_peers(cfg)
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    return out


@app.post("/double-vpn/peers", tags=["double-vpn"])
def double_vpn_peers_create(body: DoubleVpnPeerBody):
    cfg = load_config()
    out = double_vpn_service.create_peer(cfg, body.name, body.address)
    emit_event(
        "double_vpn_peer",
        bool(out.get("ok")),
        {"action": "create", "name": body.name, "error": out.get("error")},
        cfg=cfg,
    )
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    if out.get("error_code") == "peer_exists":
        return JSONResponse(out, status_code=409)
    return JSONResponse(out, status_code=200 if out.get("ok") else 400)


@app.post("/double-vpn/import", tags=["double-vpn"])
def double_vpn_import(body: DoubleVpnImportBody):
    """Импорт server key + peers из wg-quick conf. Клиентские .conf не меняются (нужны тот же pubkey/PSK/порт)."""
    cfg = load_config()
    if not (body.conf_path or "").strip() and not (body.conf_text or "").strip():
        return JSONResponse(
            {"ok": False, "error": "укажите conf_path или conf_text"},
            status_code=400,
        )
    out = double_vpn_service.import_wg_quick(
        cfg,
        conf_text=(body.conf_text or None),
        conf_path=(body.conf_path or None),
        replace_peers=bool(body.replace_peers),
    )
    emit_event(
        "double_vpn",
        bool(out.get("ok")),
        {
            "action": "import",
            "peer_count": out.get("peer_count"),
            "error": out.get("error"),
            "source_path": out.get("source_path"),
        },
        cfg=cfg,
    )
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    return JSONResponse(out, status_code=200 if out.get("ok") else 400)


@app.get("/double-vpn/peers/{peer_id}/config", tags=["double-vpn"])
def double_vpn_peer_config(
    peer_id: int,
    endpoint: str = Query(
        "lan",
        description="Какой Endpoint вписать в .conf: lan (double_vpn_endpoint) | public (double_vpn_endpoint_public)",
    ),
):
    cfg = load_config()
    out = double_vpn_service.peer_config_text(cfg, peer_id, endpoint_profile=endpoint)
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    if not out.get("ok"):
        return JSONResponse(out, status_code=404 if "не найден" in (out.get("error") or "") else 400)
    prof = out.get("endpoint_profile") or "lan"
    fname = f"peer-{peer_id}-{prof}.conf"
    return Response(
        content=out["config"],
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Endpoint-Profile": prof,
            "X-Endpoint": str(out.get("endpoint") or ""),
        },
    )


@app.get("/double-vpn/peers/{peer_id}/qr", tags=["double-vpn"])
def double_vpn_peer_qr(
    peer_id: int,
    endpoint: str = Query(
        "lan",
        description="Какой Endpoint в QR: lan | public",
    ),
):
    cfg = load_config()
    out = double_vpn_service.peer_config_qr_png(cfg, peer_id, endpoint_profile=endpoint)
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    if not out.get("ok"):
        return JSONResponse(out, status_code=400)
    return Response(
        content=out["png"],
        media_type="image/png",
        headers={
            "X-Endpoint-Profile": str(out.get("endpoint_profile") or "lan"),
            "X-Endpoint": str(out.get("endpoint") or ""),
        },
    )


@app.delete("/double-vpn/peers/{peer_id}", tags=["double-vpn"])
def double_vpn_peer_delete(peer_id: int):
    cfg = load_config()
    out = double_vpn_service.delete_peer(cfg, peer_id)
    emit_event(
        "double_vpn_peer",
        bool(out.get("ok")),
        {"action": "delete", "peer_id": peer_id, "error": out.get("error")},
        cfg=cfg,
    )
    if out.get("error_code") == "double_vpn_disabled":
        return JSONResponse(out, status_code=403)
    if out.get("error_code") == "not_found":
        return JSONResponse(out, status_code=404)
    return out


@app.get("/events", tags=["general"])
def events_list(
    limit: int = Query(100, ge=1, le=500, description="Сколько последних событий вернуть"),
    kind: str | None = Query(None, description="Фильтр по kind (switch, align_egress, …)"),
):
    """События с диска (SQLite) или in-memory кольцо, если персист выключен."""
    cfg = load_config()
    kind_f = (kind or "").strip() or None
    return {
        "events": list_events(limit=limit, cfg=cfg, kind=kind_f),
        "history_max": events_history_max(cfg),
        "persisted": events_persisted(cfg),
        "webhook_urls_configured": len([u for u in (cfg.get("event_webhook_urls") or []) if u and str(u).strip()]),
    }


@app.post("/switch", tags=["switcher"])
def switch_next():
    """Принудительно переключить на следующий сервер по round-robin и перезапустить anet-client."""
    cfg = load_config()
    servers = list(cfg.get("servers") or [])
    client_toml = Path(cfg["client_toml_path"])
    policy = normalize_failover_policy(cfg.get("failover_policy"))

    if not changes_client_endpoint(policy):
        return JSONResponse(
            {
                "ok": False,
                "error": "failover_policy=client_native — принудительный POST /switch отключён "
                "(endpoint в client.toml не меняется; failover у anet-client)",
                "failover_policy": policy,
                "can_switch": False,
            },
            status_code=400,
        )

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
    ensure_client_toml_servers(
        client_toml,
        servers,
        active=current_address or (servers[0] if servers else None),
        dsn_scheme=(cfg.get("client_toml_dsn_scheme") or "quic"),
    )
    current_address, _ = read_client_toml(client_toml)
    next_addr = next_server_round_robin(servers, current_address)
    if not next_addr:
        return JSONResponse({"ok": False, "error": "не удалось выбрать следующий сервер"}, status_code=400)

    if not set_client_toml_address(
        client_toml,
        next_addr,
        servers_pool=servers,
        dsn_scheme=(cfg.get("client_toml_dsn_scheme") or "quic"),
    ):
        return JSONResponse({"ok": False, "error": "не удалось записать client.toml"}, status_code=500)

    ok, msg = restart_anet_client(cfg)
    if not ok:
        return JSONResponse({"ok": False, "error": f"restart: {msg}"}, status_code=500)
    _heal_double_vpn_routing(cfg, after="post_switch")

    with _state_lock:
        _state["current_server"] = next_addr
        _state["last_error"] = None
    _record_switch(cfg, current_address or "", next_addr, reason="POST /switch")

    return {"ok": True, "switched_to": next_addr}


# UI: packaged (anet_switcher/web/dist) или source tree (repo/web/dist)
_pkg_dir = Path(__file__).resolve().parent
_WEB_DIST = _pkg_dir / "web" / "dist"
if not _WEB_DIST.is_dir():
    _WEB_DIST = _pkg_dir.parent / "web" / "dist"
if _WEB_DIST.is_dir():
    _ui_assets = _WEB_DIST / "assets"
    if _ui_assets.is_dir():
        app.mount("/ui/assets", StaticFiles(directory=str(_ui_assets)), name="ui-assets")

    @app.get("/ui", include_in_schema=False)
    @app.get("/ui/", include_in_schema=False)
    @app.get("/ui/{full_path:path}", include_in_schema=False)
    def ui_spa(full_path: str = ""):
        """SPA кабинет: client-side router, всё кроме /ui/assets → index.html."""
        if full_path.startswith("assets/"):
            return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
        index = _WEB_DIST / "index.html"
        if not index.is_file():
            return JSONResponse({"ok": False, "error": "web UI не собран (web/dist)"}, status_code=404)
        return FileResponse(index)


if __name__ == "__main__":
    import uvicorn

    cfg = load_config()
    uvicorn.run(
        app,
        host=cfg["api_host"],
        port=int(cfg["api_port"]),
        log_level="info",
    )
