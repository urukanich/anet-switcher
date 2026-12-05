"""Опциональная HTTP-авторизация для API (Bearer / Basic)."""

from __future__ import annotations

import base64
import logging
import secrets
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.responses import Response

log = logging.getLogger("anet-switcher.api_auth")

# Без авторизации: корень, health, OpenAPI/Swagger (пробы и документация на localhost)
_DEFAULT_PUBLIC_EXACT = frozenset({"/", "/health", "/openapi.json"})
_DEFAULT_PUBLIC_PREFIXES = ("/docs", "/redoc", "/ui")


def _path_is_public(path: str, cfg: dict) -> bool:
    if path in _DEFAULT_PUBLIC_EXACT:
        return True
    for prefix in _DEFAULT_PUBLIC_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    for extra in cfg.get("api_auth_public_extra_paths") or []:
        e = str(extra).strip()
        if e and path == e:
            return True
    return False


def _auth_methods_configured(cfg: dict) -> tuple[bool, bool]:
    bearer = bool((cfg.get("api_bearer_token") or "").strip())
    user = (cfg.get("api_basic_user") or "").strip()
    pw = cfg.get("api_basic_password") or ""
    basic = bool(user) and bool(pw)
    return bearer, basic


def validate_api_auth_config(cfg: dict) -> None:
    if not cfg.get("api_auth_enabled"):
        return
    bearer, basic = _auth_methods_configured(cfg)
    if not bearer and not basic:
        log.error(
            "api_auth_enabled=true, но не задан ни api_bearer_token, ни пара api_basic_user/api_basic_password — "
            "все защищённые запросы получат 503"
        )


def api_auth_misconfigured(cfg: dict) -> bool:
    if not cfg.get("api_auth_enabled"):
        return False
    bearer, basic = _auth_methods_configured(cfg)
    return not bearer and not basic


def _safe_str_equal(expected: str, got: str) -> bool:
    if not expected or not got:
        return False
    try:
        return secrets.compare_digest(expected, got)
    except (TypeError, ValueError):
        return False


def _parse_basic_header(value: str) -> tuple[str, str] | None:
    if not value or not value.lower().startswith("basic "):
        return None
    try:
        raw = base64.b64decode(value[6:].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if ":" not in raw:
        return None
    user, _, password = raw.partition(":")
    return user, password


def _set_actor(request: Request, actor: dict[str, Any]) -> None:
    request.state.api_actor = actor


def check_http_api_auth(request: Request, cfg: dict) -> Response | None:
    """
    Возвращает Starlette Response (401/503) если запрос нужно отклонить, иначе None.
    При успехе пишет request.state.api_actor = {method, label, user?}.
    """
    from starlette.responses import JSONResponse

    if not cfg.get("api_auth_enabled"):
        _set_actor(request, {"method": "none", "label": "anonymous"})
        return None
    path = request.url.path
    if _path_is_public(path, cfg):
        _set_actor(request, {"method": "public", "label": "public"})
        return None

    if api_auth_misconfigured(cfg):
        return JSONResponse(
            {
                "ok": False,
                "error": "api_auth_enabled, но не настроен ни Bearer-токен, ни Basic — исправьте switcher.toml",
            },
            status_code=503,
        )

    bearer_token = (cfg.get("api_bearer_token") or "").strip()
    basic_user = (cfg.get("api_basic_user") or "").strip()
    basic_password = cfg.get("api_basic_password") or ""

    auth = (request.headers.get("authorization") or "").strip()
    x_key = (request.headers.get("x-api-key") or "").strip()

    if bearer_token:
        if x_key and _safe_str_equal(bearer_token, x_key):
            _set_actor(request, {"method": "x-api-key", "label": "bearer"})
            return None
        if auth.lower().startswith("bearer "):
            got = auth[7:].strip()
            if _safe_str_equal(bearer_token, got):
                _set_actor(request, {"method": "bearer", "label": "bearer"})
                return None

    if basic_user and basic_password:
        parsed = _parse_basic_header(auth)
        if parsed is not None:
            u, p = parsed
            if _safe_str_equal(basic_user, u) and _safe_str_equal(basic_password, p):
                _set_actor(request, {"method": "basic", "label": u, "user": u})
                return None

    return JSONResponse(
        {"ok": False, "error": "требуется авторизация (Bearer / X-API-Key или Basic)"},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="anet-switcher", Basic realm="anet-switcher"'},
    )
