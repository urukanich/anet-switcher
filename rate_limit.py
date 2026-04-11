# -*- coding: utf-8 -*-
"""Опциональный лимит числа POST-запросов в минуту на IP (скользящее окно)."""
from __future__ import annotations

import threading
import time
from collections import deque

from fastapi.responses import JSONResponse
from starlette.requests import Request

_lock = threading.Lock()
# client_key -> deque монотонных time.time() внутри окна
_post_times: dict[str, deque[float]] = {}
_WINDOW_SEC = 60.0


def _client_key(request: Request) -> str:
    xf = (request.headers.get("x-forwarded-for") or "").strip()
    if xf:
        return xf.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def check_post_rate_limit(request: Request, cfg: dict) -> JSONResponse | None:
    limit = int(cfg.get("api_post_rate_limit_per_minute") or 0)
    if limit <= 0 or request.method != "POST":
        return None
    path = request.url.path
    if path in ("/", "/health") or path.startswith("/docs") or path.startswith("/redoc") or path == "/openapi.json":
        return None

    now = time.time()
    key = _client_key(request)
    with _lock:
        dq = _post_times.setdefault(key, deque())
        while dq and dq[0] < now - _WINDOW_SEC:
            dq.popleft()
        if len(dq) >= limit:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "превышен лимит POST-запросов в минуту (api_post_rate_limit_per_minute)",
                    "retry_after_sec": int(_WINDOW_SEC - (now - dq[0])) if dq else 60,
                },
                status_code=429,
            )
        dq.append(now)
    return None
