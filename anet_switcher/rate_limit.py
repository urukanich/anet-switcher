"""Лимит POST: глобальный и (опционально) отдельный на опасные пути; ключ IP[+actor]."""

from __future__ import annotations

import threading
import time
from collections import deque

from fastapi.responses import JSONResponse
from starlette.requests import Request

from anet_switcher.api_actor import actor_from_request, rate_limit_actor_suffix

_lock = threading.Lock()
# bucket_key -> deque монотонных time.time() внутри окна
_post_times: dict[str, deque[float]] = {}
_WINDOW_SEC = 60.0

# Опасные POST — отдельный бюджет, если api_post_rate_limit_dangerous_per_minute > 0
DANGEROUS_POST_PATHS = frozenset(
    {
        "/switch",
        "/updates/apply",
        "/servers/bootstrap",
        "/servers/bootstrap/stack",
        "/servers/configure",
        "/servers/configure/rollback",
        "/servers/config/apply-client",
        "/servers/migrate-to-docker",
        "/servers/restart",
        "/servers/exec",
        "/backup",
        "/double-vpn/start",
        "/double-vpn/stop",
        "/double-vpn/peers",
        "/double-vpn/import",
    }
)


def is_dangerous_post_path(path: str) -> bool:
    p = (path or "").rstrip("/") or "/"
    if p in DANGEROUS_POST_PATHS:
        return True
    # /servers/{host}/stop|start|restart|exec
    if p.startswith("/servers/") and p.count("/") >= 2:
        tail = p.rsplit("/", 1)[-1]
        if tail in ("stop", "start", "restart", "exec"):
            return True
    # DELETE peer treated via POST confirm middleware only for POST; DELETE separate
    if p.startswith("/double-vpn/peers/") and p.count("/") >= 3:
        return True
    return False


def _as_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _client_key(request: Request, cfg: dict) -> str:
    # X-Forwarded-For только если явно доверяем прокси.
    if _as_bool(cfg.get("api_trust_x_forwarded_for")):
        xf = (request.headers.get("x-forwarded-for") or "").strip()
        if xf:
            ip = xf.split(",")[0].strip() or "unknown"
        else:
            ip = (request.client.host if request.client else None) or "unknown"
    elif request.client and request.client.host:
        ip = request.client.host
    else:
        ip = "unknown"

    if _as_bool(cfg.get("api_post_rate_limit_by_token", True)):
        suf = rate_limit_actor_suffix(actor_from_request(request))
        return f"{ip}|{suf}"
    return ip


def _check_bucket(key: str, limit: int, now: float, error_key: str) -> JSONResponse | None:
    if limit <= 0:
        return None
    with _lock:
        dq = _post_times.setdefault(key, deque())
        while dq and dq[0] < now - _WINDOW_SEC:
            dq.popleft()
        if len(dq) >= limit:
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"превышен лимит POST-запросов в минуту ({error_key})",
                    "error_code": "rate_limited",
                    "retry_after_sec": int(_WINDOW_SEC - (now - dq[0])) if dq else 60,
                },
                status_code=429,
            )
        dq.append(now)
    return None


def check_post_rate_limit(request: Request, cfg: dict) -> JSONResponse | None:
    if request.method != "POST":
        return None
    path = request.url.path
    if path in ("/", "/health") or path.startswith("/docs") or path.startswith("/redoc") or path == "/openapi.json":
        return None

    global_limit = int(cfg.get("api_post_rate_limit_per_minute") or 0)
    dangerous_limit = int(cfg.get("api_post_rate_limit_dangerous_per_minute") or 0)
    if global_limit <= 0 and dangerous_limit <= 0:
        return None

    now = time.time()
    base = _client_key(request, cfg)
    dangerous = is_dangerous_post_path(path)

    # Сначала узкий лимит на опасные пути
    if dangerous and dangerous_limit > 0:
        resp = _check_bucket(f"dang:{base}", dangerous_limit, now, "api_post_rate_limit_dangerous_per_minute")
        if resp is not None:
            return resp

    if global_limit > 0:
        return _check_bucket(f"all:{base}", global_limit, now, "api_post_rate_limit_per_minute")
    return None


def reset_rate_limit_state_for_tests() -> None:
    with _lock:
        _post_times.clear()
