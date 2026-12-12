"""Персистентность событий свитчера в SQLite (GET /events с диска)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger("anet-switcher.events")

_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    ok INTEGER NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_at ON events(at DESC);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
"""


def event_persist_path(cfg: dict) -> Path | None:
    p = (cfg.get("event_persist_path") or "").strip()
    if not p:
        return None
    return Path(p).expanduser()


def persist_enabled(cfg: dict | None) -> bool:
    if not cfg:
        return False
    return event_persist_path(cfg) is not None


def persist_max(cfg: dict | None) -> int:
    if not cfg:
        return 5000
    try:
        raw = cfg.get("event_persist_max")
        if raw is None:
            return 5000
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 5000


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def append_event(cfg: dict, ev: dict[str, Any]) -> None:
    """INSERT события и prune до event_persist_max. Ошибки — warning, без raise."""
    path = event_persist_path(cfg)
    if path is None:
        return
    max_n = persist_max(cfg)
    if max_n <= 0:
        return
    try:
        detail = ev.get("detail") if isinstance(ev.get("detail"), dict) else {}
        detail_json = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
        with _lock:
            conn = _connect(path)
            try:
                conn.execute(
                    "INSERT INTO events(at, kind, ok, detail) VALUES (?, ?, ?, ?)",
                    (
                        float(ev.get("at") or 0.0),
                        str(ev.get("kind") or "unknown"),
                        1 if ev.get("ok") else 0,
                        detail_json,
                    ),
                )
                # Оставить newest max_n (вложенный SELECT — совместимость SQLite)
                conn.execute(
                    """
                    DELETE FROM events
                    WHERE id NOT IN (
                        SELECT id FROM (
                            SELECT id FROM events ORDER BY at DESC, id DESC LIMIT ?
                        )
                    )
                    """,
                    (max_n,),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        log.warning("Не удалось записать event в SQLite: %s", e)


def list_persisted_events(
    cfg: dict,
    *,
    limit: int | None = None,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """Последние события с диска (новые сверху). При ошибке — [] + warning."""
    path = event_persist_path(cfg)
    if path is None or not path.is_file():
        return []
    lim = 100 if limit is None else max(0, int(limit))
    if lim <= 0:
        return []
    kind_f = (kind or "").strip() or None
    try:
        with _lock:
            conn = _connect(path)
            try:
                if kind_f:
                    rows = conn.execute(
                        """
                        SELECT at, kind, ok, detail FROM events
                        WHERE kind = ?
                        ORDER BY at DESC, id DESC
                        LIMIT ?
                        """,
                        (kind_f, lim),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT at, kind, ok, detail FROM events
                        ORDER BY at DESC, id DESC
                        LIMIT ?
                        """,
                        (lim,),
                    ).fetchall()
            finally:
                conn.close()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                detail = json.loads(r["detail"] or "{}")
                if not isinstance(detail, dict):
                    detail = {}
            except Exception:
                detail = {}
            out.append(
                {
                    "at": float(r["at"]),
                    "kind": str(r["kind"]),
                    "ok": bool(r["ok"]),
                    "detail": detail,
                }
            )
        return out
    except Exception as e:
        log.warning("Не удалось прочитать events SQLite: %s", e)
        return []
