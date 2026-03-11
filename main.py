# -*- coding: utf-8 -*-
"""
ANet Switcher — сервис переключения клиента ANet при обрыве VPN (round-robin).
Основания для переподключения: недоступность ANet (handshake), egress IP != IP сервера.
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from config import load_config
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("anet-switcher")

@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load_config()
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
)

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
}
_state_lock = threading.Lock()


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
                            _state["last_switch_at"] = time.time()
                            _state["switches_count"] = _state.get("switches_count", 0) + 1
                            _state["last_error"] = None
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


@app.get("/")
def root():
    return {"service": "anet-switcher", "docs": "/docs"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/servers/status")
def servers_status():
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
        ssh_ok, ssh_msg = check_ssh_banner(host, ssh_port)
        ssh_ms = int((time.perf_counter() - t0) * 1000)

        result.append({
            "server": address,
            "anet": {"ok": anet_ok, "message": anet_msg, "ms": anet_ms},
            "ssh": {"ok": ssh_ok, "message": ssh_msg, "ms": ssh_ms},
        })

    return {"servers": result}


@app.get("/status")
def status():
    with _state_lock:
        s = _state.copy()
    return JSONResponse(s)


@app.post("/switch")
def switch_next():
    """Принудительно переключить на следующий сервер по round-robin и перезапустить anet-client."""
    cfg = load_config()
    servers = list(cfg.get("servers") or [])
    client_toml = Path(cfg["client_toml_path"])
    service_name = cfg["anet_service_name"]

    if not servers:
        return JSONResponse({"ok": False, "error": "список серверов пуст"}, status_code=400)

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
        _state["last_switch_at"] = time.time()
        _state["switches_count"] = _state.get("switches_count", 0) + 1
        _state["last_error"] = None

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
