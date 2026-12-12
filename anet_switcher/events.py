"""События свитчера: SQLite-персист и/или кольцо в памяти + опциональные HTTP webhooks."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any

from anet_switcher.event_persist import (
    append_event,
    list_persisted_events,
    persist_enabled,
    persist_max,
)

log = logging.getLogger("anet-switcher.events")

_lock = threading.Lock()
_ring: deque[dict[str, Any]] = deque(maxlen=100)
_history_max = 100

FAILOVER_POLICIES = frozenset({"egress_first", "switcher_full", "client_native"})


def normalize_failover_policy(raw: str | None) -> str:
    p = (raw or "egress_first").strip().lower()
    if p not in FAILOVER_POLICIES:
        return "egress_first"
    return p


def configure_event_history(max_n: int) -> None:
    """Пересоздать кольцо при смене event_history_max (вызывать редко; при emit тоже сверяем)."""
    global _ring, _history_max
    n = max(0, int(max_n))
    with _lock:
        if n == _history_max and (n == 0 or _ring.maxlen == n):
            return
        prev = list(_ring)
        _history_max = n
        if n <= 0:
            _ring = deque(maxlen=0)
        else:
            _ring = deque(prev[-n:], maxlen=n)


def _ensure_ring_capacity(cfg: dict | None) -> None:
    if not cfg:
        return
    raw = cfg.get("event_history_max")
    want = max(0, int(raw if raw is not None else 100))
    with _lock:
        cur = 0 if _ring.maxlen is None else int(_ring.maxlen)
    if want != cur or want != _history_max:
        configure_event_history(want)


def list_events(
    limit: int | None = None,
    *,
    cfg: dict | None = None,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """Новые сверху. При включённом persist — из SQLite; иначе in-memory кольцо."""
    if persist_enabled(cfg):
        assert cfg is not None
        return list_persisted_events(cfg, limit=limit, kind=kind)
    with _lock:
        items = list(_ring)
    items.reverse()  # новые сверху
    kind_f = (kind or "").strip()
    if kind_f:
        items = [e for e in items if e.get("kind") == kind_f]
    if limit is not None and limit >= 0:
        items = items[:limit]
    return items


def history_max(cfg: dict | None = None) -> int:
    if persist_enabled(cfg):
        return persist_max(cfg)
    with _lock:
        return _history_max


def events_persisted(cfg: dict | None = None) -> bool:
    return persist_enabled(cfg)


def emit(kind: str, ok: bool, detail: dict[str, Any] | None = None, *, cfg: dict | None = None) -> dict[str, Any]:
    """
    Записать событие в SQLite (если persist path) или в кольцо; webhooks — как раньше.
    detail не должен содержать секреты (пароли, ключи, токены).
    """
    use_persist = persist_enabled(cfg)
    if not use_persist:
        _ensure_ring_capacity(cfg)
    detail_out = dict(detail or {})
    if "actor" not in detail_out:
        try:
            from anet_switcher.api_actor import get_api_actor

            actor = get_api_actor()
            if actor:
                detail_out["actor"] = {
                    "method": actor.get("method"),
                    "label": actor.get("label"),
                    "user": actor.get("user"),
                }
        except Exception:
            pass
    ev = {
        "at": time.time(),
        "kind": (kind or "unknown").strip() or "unknown",
        "ok": bool(ok),
        "detail": detail_out,
    }
    if use_persist:
        assert cfg is not None
        append_event(cfg, ev)
    else:
        with _lock:
            if _history_max > 0:
                _ring.append(ev)
    urls: list[str] = []
    timeout = 5.0
    if cfg:
        urls = [str(u).strip() for u in (cfg.get("event_webhook_urls") or []) if u and str(u).strip()]
        try:
            timeout = float(cfg.get("event_webhook_timeout_sec") or 5.0)
        except (TypeError, ValueError):
            timeout = 5.0
        timeout = max(0.5, min(timeout, 60.0))
    if urls:
        threading.Thread(
            target=_post_webhooks,
            args=(list(urls), dict(ev), timeout),
            daemon=True,
            name="anet-switcher-webhooks",
        ).start()
    return ev


def _webhook_url_blocked(url: str) -> str | None:
    """
    Блокируем только очевидный cloud-metadata SSRF.
    localhost / LAN webhooks оставляем (типичный ops-сценарий).
    """
    u = (url or "").strip().lower()
    if not u:
        return "пустой URL"
    # AWS/GCP/Azure metadata и link-local metadata
    blocked_needles = (
        "169.254.169.254",
        "metadata.google.internal",
        "[fd00:ec2::254]",
    )
    for n in blocked_needles:
        if n in u:
            return f"запрещённый metadata-хост ({n})"
    return None


def _post_webhooks(urls: list[str], payload: dict[str, Any], timeout: float) -> None:
    try:
        import httpx
    except ImportError:
        log.warning("webhooks: нет httpx")
        return
    for url in urls:
        blocked = _webhook_url_blocked(url)
        if blocked:
            log.warning("webhook %s пропущен: %s", url, blocked)
            continue
        try:
            r = httpx.post(url, json=payload, timeout=timeout, follow_redirects=False)
            if r.status_code >= 400:
                log.warning("webhook %s → HTTP %s", url, r.status_code)
        except Exception as e:
            log.warning("webhook %s: %s", url, e)


def need_switch_for_policy(
    policy: str,
    *,
    anet_ok: bool,
    egress_ok: bool,
    egress_matches: bool,
) -> bool:
    """Критерий need_switch по failover_policy (без побочных эффектов)."""
    p = normalize_failover_policy(policy)
    if p == "switcher_full":
        return (not anet_ok) or (not egress_matches)
    # egress_first и client_native — одинаковый критерий
    if egress_matches:
        return False
    if not egress_ok:
        return not anet_ok
    return True


def failover_confirm_required(
    *,
    anet_ok: bool,
    egress_ok: bool,
    egress_matches: bool,
) -> bool:
    """
    Нужны streak/grace перед сменой endpoint (анти-блип), если need_switch уже True.

    - живой ANet + egress≠server (settle туннеля);
    - совместный fail handshake+egress (типичный DNS/краткий обрыв → ложный RR).
    Одиночный !anet_ok при живом matching egress сюда не входит (switcher_full — сразу).
    """
    if anet_ok and egress_ok and not egress_matches:
        return True
    if (not anet_ok) and (not egress_ok):
        return True
    return False


def changes_client_endpoint(policy: str) -> bool:
    """False для client_native — только restart без правки client.toml."""
    return normalize_failover_policy(policy) != "client_native"
