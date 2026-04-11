# -*- coding: utf-8 -*-
"""SQLite: шаблоны server.toml / client.toml, привязки host → шаблон сервера, импорт из инфраструктуры."""
from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS server_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    body TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS server_bindings (
    host TEXT NOT NULL PRIMARY KEY,
    template_id INTEGER NOT NULL,
    overrides_json TEXT,
    updated_at REAL NOT NULL,
    FOREIGN KEY (template_id) REFERENCES server_templates(id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_server_bindings_template ON server_bindings(template_id);
CREATE TABLE IF NOT EXISTS server_config_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS client_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    body TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO server_config_meta (key, value) VALUES (?, ?)",
        (
            "anet_upstream_server_toml_ref",
            "https://github.com/ZeroTworu/anet/blob/master/anet-server/src/config.rs",
        ),
    )
    conn.execute(
        "INSERT OR IGNORE INTO server_config_meta (key, value) VALUES (?, ?)",
        (
            "anet_upstream_client_toml_ref",
            "https://github.com/ZeroTworu/anet/blob/master/anet-client-core/src/config.rs",
        ),
    )


@contextmanager
def connect(cfg: dict) -> Iterator[sqlite3.Connection]:
    path = (cfg.get("anet_server_config_db") or "").strip()
    if not path:
        raise ValueError("не задан anet_server_config_db")
    p = Path(path).expanduser()
    with _lock:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), timeout=60.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            _ensure_schema(conn)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def list_templates(cfg: dict) -> list[dict[str, Any]]:
    with connect(cfg) as conn:
        cur = conn.execute(
            "SELECT id, name, length(body) AS body_len, updated_at FROM server_templates ORDER BY name"
        )
        return [dict(r) for r in cur.fetchall()]


def get_template(cfg: dict, name: str) -> dict[str, Any] | None:
    with connect(cfg) as conn:
        cur = conn.execute(
            "SELECT id, name, body, updated_at FROM server_templates WHERE name = ?",
            (name.strip(),),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def upsert_template(cfg: dict, name: str, body: str) -> dict[str, Any]:
    n = (name or "").strip()
    if not n:
        raise ValueError("пустое имя шаблона")
    b = body or ""
    now = time.time()
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id FROM server_templates WHERE name = ?", (n,))
        row = cur.fetchone()
        if row:
            tid = int(row["id"])
            conn.execute(
                "UPDATE server_templates SET body = ?, updated_at = ? WHERE id = ?",
                (b, now, tid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO server_templates (name, body, updated_at) VALUES (?, ?, ?)",
                (n, b, now),
            )
            tid = int(cur.lastrowid)
        return {"id": tid, "name": n, "updated_at": now}


def delete_template(cfg: dict, name: str) -> tuple[bool, str | None]:
    """(True, None) если удалили; (False, причина) если нельзя."""
    n = (name or "").strip()
    if not n:
        return False, "пустое имя"
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id FROM server_templates WHERE name = ?", (n,))
        row = cur.fetchone()
        if not row:
            return False, "шаблон не найден"
        tid = int(row["id"])
        cur = conn.execute("SELECT COUNT(*) AS c FROM server_bindings WHERE template_id = ?", (tid,))
        c = int(cur.fetchone()["c"])
        if c > 0:
            return False, f"шаблон используется в {c} привязках"
        conn.execute("DELETE FROM server_templates WHERE id = ?", (tid,))
        return True, None


def list_bindings(cfg: dict) -> list[dict[str, Any]]:
    with connect(cfg) as conn:
        cur = conn.execute(
            """
            SELECT b.host, b.template_id, t.name AS template_name,
                   b.overrides_json, length(b.overrides_json) AS overrides_len, b.updated_at
            FROM server_bindings b
            JOIN server_templates t ON t.id = b.template_id
            ORDER BY b.host
            """
        )
        return [dict(r) for r in cur.fetchall()]


def hosts_with_bindings(cfg: dict) -> list[str]:
    with connect(cfg) as conn:
        cur = conn.execute("SELECT host FROM server_bindings ORDER BY host")
        return [str(r["host"]) for r in cur.fetchall()]


def get_binding(cfg: dict, host: str) -> dict[str, Any] | None:
    h = (host or "").strip()
    if not h:
        return None
    with connect(cfg) as conn:
        cur = conn.execute(
            """
            SELECT b.host, b.template_id, t.name AS template_name, t.body AS template_body,
                   b.overrides_json, b.updated_at
            FROM server_bindings b
            JOIN server_templates t ON t.id = b.template_id
            WHERE b.host = ?
            """,
            (h,),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def upsert_binding(cfg: dict, host: str, template_name: str, overrides_json: str | None) -> None:
    h = (host or "").strip()
    tn = (template_name or "").strip()
    if not h or not tn:
        raise ValueError("host и template_name обязательны")
    now = time.time()
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id FROM server_templates WHERE name = ?", (tn,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"шаблон не найден: {tn!r}")
        tid = int(row["id"])
        cur = conn.execute("SELECT host FROM server_bindings WHERE host = ?", (h,))
        if cur.fetchone():
            conn.execute(
                "UPDATE server_bindings SET template_id = ?, overrides_json = ?, updated_at = ? WHERE host = ?",
                (tid, overrides_json, now, h),
            )
        else:
            conn.execute(
                "INSERT INTO server_bindings (host, template_id, overrides_json, updated_at) VALUES (?, ?, ?, ?)",
                (h, tid, overrides_json, now),
            )


def delete_binding(cfg: dict, host: str) -> bool:
    h = (host or "").strip()
    if not h:
        return False
    with connect(cfg) as conn:
        cur = conn.execute("DELETE FROM server_bindings WHERE host = ?", (h,))
        return cur.rowcount > 0


def list_client_templates(cfg: dict) -> list[dict[str, Any]]:
    with connect(cfg) as conn:
        cur = conn.execute(
            "SELECT id, name, length(body) AS body_len, updated_at FROM client_templates ORDER BY name"
        )
        return [dict(r) for r in cur.fetchall()]


def get_client_template(cfg: dict, name: str) -> dict[str, Any] | None:
    with connect(cfg) as conn:
        cur = conn.execute(
            "SELECT id, name, body, updated_at FROM client_templates WHERE name = ?",
            (name.strip(),),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def upsert_client_template(cfg: dict, name: str, body: str) -> dict[str, Any]:
    n = (name or "").strip()
    if not n:
        raise ValueError("пустое имя шаблона клиента")
    b = body or ""
    now = time.time()
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id FROM client_templates WHERE name = ?", (n,))
        row = cur.fetchone()
        if row:
            tid = int(row["id"])
            conn.execute(
                "UPDATE client_templates SET body = ?, updated_at = ? WHERE id = ?",
                (b, now, tid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO client_templates (name, body, updated_at) VALUES (?, ?, ?)",
                (n, b, now),
            )
            tid = int(cur.lastrowid)
        return {"id": tid, "name": n, "updated_at": now, "kind": "client"}


def delete_client_template(cfg: dict, name: str) -> tuple[bool, str | None]:
    n = (name or "").strip()
    if not n:
        return False, "пустое имя"
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id FROM client_templates WHERE name = ?", (n,))
        row = cur.fetchone()
        if not row:
            return False, "шаблон не найден"
        conn.execute("DELETE FROM client_templates WHERE id = ?", (int(row["id"]),))
        return True, None
