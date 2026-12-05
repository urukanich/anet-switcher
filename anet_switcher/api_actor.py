"""Идентичность API-клиента для audit / rate-limit (ContextVar + request.state)."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from starlette.requests import Request

_api_actor_var: ContextVar[dict[str, Any] | None] = ContextVar("anet_api_actor", default=None)


def get_api_actor() -> dict[str, Any] | None:
    return _api_actor_var.get()


def set_api_actor(actor: dict[str, Any] | None):
    return _api_actor_var.set(actor)


def reset_api_actor(token) -> None:
    _api_actor_var.reset(token)


def actor_from_request(request: Request) -> dict[str, Any] | None:
    try:
        state = getattr(request, "state", None)
        a = getattr(state, "api_actor", None) if state is not None else None
    except (AssertionError, AttributeError):
        a = None
    if isinstance(a, dict) and a:
        return a
    return get_api_actor()


def rate_limit_actor_suffix(actor: dict[str, Any] | None) -> str:
    """Короткий суффикс для ключа rate-limit (без секретов)."""
    if not actor:
        return "anon"
    method = str(actor.get("method") or "unknown")
    label = str(actor.get("label") or actor.get("user") or "")
    if method == "basic" and label:
        return f"basic:{label}"
    if method in ("bearer", "x-api-key"):
        return "bearer"
    return method
