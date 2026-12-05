"""SQLite: шаблоны server.toml / client.toml, привязки host → шаблон сервера, импорт из инфраструктуры."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_lock = threading.Lock()
log = logging.getLogger("anet-switcher.config-db")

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
CREATE TABLE IF NOT EXISTS apply_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    ok INTEGER NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_apply_audit_at ON apply_audit(at DESC);
CREATE TABLE IF NOT EXISTS server_host_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS server_host_group_members (
    group_id INTEGER NOT NULL,
    host TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (group_id, host),
    FOREIGN KEY (group_id) REFERENCES server_host_groups(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_shgm_group ON server_host_group_members(group_id);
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


def _run_migrations(conn: sqlite3.Connection) -> None:
    """Версия схемы в server_config_meta (schema_version); расширения — новыми шагами."""
    row = conn.execute("SELECT value FROM server_config_meta WHERE key = ?", ("schema_version",)).fetchone()
    v = 0
    if row and str(row["value"]).strip().isdigit():
        v = int(str(row["value"]).strip())
    if v < 1:
        conn.execute(
            "INSERT OR REPLACE INTO server_config_meta (key, value) VALUES (?, ?)",
            ("schema_version", "1"),
        )
    if v < 2:
        conn.execute(
            "INSERT OR REPLACE INTO server_config_meta (key, value) VALUES (?, ?)",
            ("schema_version", "2"),
        )
    if v < 3:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS host_runtime (
                host TEXT NOT NULL PRIMARY KEY,
                runtime TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO server_config_meta (key, value) VALUES (?, ?)",
            ("schema_version", "3"),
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
            _run_migrations(conn)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def list_templates(cfg: dict) -> list[dict[str, Any]]:
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id, name, length(body) AS body_len, updated_at FROM server_templates ORDER BY name")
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
            tid = int(cur.lastrowid or 0)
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
        cur = conn.execute("SELECT id, name, length(body) AS body_len, updated_at FROM client_templates ORDER BY name")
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
            tid = int(cur.lastrowid or 0)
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


def list_host_groups(cfg: dict) -> list[dict[str, Any]]:
    with connect(cfg) as conn:
        cur = conn.execute(
            """
            SELECT g.id, g.name, COUNT(m.host) AS member_count
            FROM server_host_groups g
            LEFT JOIN server_host_group_members m ON m.group_id = g.id
            GROUP BY g.id
            ORDER BY g.name
            """
        )
        return [dict(r) for r in cur.fetchall()]


def create_host_group(cfg: dict, name: str) -> dict[str, Any]:
    n = (name or "").strip()
    if not n:
        raise ValueError("пустое имя группы")
    now = time.time()
    with connect(cfg) as conn:
        cur = conn.execute(
            "INSERT INTO server_host_groups (name, updated_at) VALUES (?, ?)",
            (n, now),
        )
        return {"id": int(cur.lastrowid or 0), "name": n, "updated_at": now}


def delete_host_group(cfg: dict, name: str) -> tuple[bool, str | None]:
    n = (name or "").strip()
    if not n:
        return False, "пустое имя"
    with connect(cfg) as conn:
        cur = conn.execute("DELETE FROM server_host_groups WHERE name = ?", (n,))
        if cur.rowcount == 0:
            return False, "группа не найдена"
        return True, None


def get_host_group_member_hosts(cfg: dict, group_name: str) -> list[str]:
    n = (group_name or "").strip()
    if not n:
        return []
    with connect(cfg) as conn:
        cur = conn.execute(
            """
            SELECT m.host FROM server_host_group_members m
            JOIN server_host_groups g ON g.id = m.group_id
            WHERE g.name = ?
            ORDER BY m.host
            """,
            (n,),
        )
        return [str(r["host"]) for r in cur.fetchall()]


def resolve_host_groups_union(cfg: dict, group_names: list[str]) -> dict[str, Any]:
    """
    Объединение участников нескольких групп (теги / роли).
    Все имена групп должны существовать в БД; иначе ok=false и missing_groups.
    """
    normalized = sorted({(n or "").strip() for n in group_names if n and str(n).strip()})
    if not normalized:
        return {
            "ok": False,
            "error": "пустой список имён групп",
            "error_code": "configure_host_groups_any_empty",
            "hosts": [],
        }
    with connect(cfg) as conn:
        ph = ",".join("?" * len(normalized))
        cur = conn.execute(
            f"SELECT g.name FROM server_host_groups g WHERE g.name IN ({ph})",
            normalized,
        )
        found = {str(r["name"]) for r in cur.fetchall()}
    missing = sorted(set(normalized) - found)
    if missing:
        return {
            "ok": False,
            "error": f"группы не найдены в БД: {missing}",
            "error_code": "configure_host_groups_union_missing",
            "hosts": [],
            "missing_groups": missing,
        }
    with connect(cfg) as conn:
        ph = ",".join("?" * len(normalized))
        cur = conn.execute(
            f"""
            SELECT DISTINCT m.host
            FROM server_host_group_members m
            JOIN server_host_groups g ON g.id = m.group_id
            WHERE g.name IN ({ph})
            ORDER BY m.host
            """,
            normalized,
        )
        hosts = [str(r["host"]) for r in cur.fetchall()]
    return {"ok": True, "hosts": hosts, "resolved_groups": normalized}


def replace_host_group_members(
    cfg: dict,
    group_name: str,
    hosts: list[str],
    *,
    allowed_hosts: set[str],
) -> dict[str, Any]:
    """Полная замена списка участников; каждый host должен входить в allowed_hosts (обычно hosts из servers)."""
    gn = (group_name or "").strip()
    if not gn:
        return {"ok": False, "error": "пустое имя группы"}
    norm = sorted({h.strip() for h in hosts if h and str(h).strip()})
    bad = [h for h in norm if h not in allowed_hosts]
    if bad:
        return {"ok": False, "error": f"хост не из servers: {bad}", "rejected": bad}
    now = time.time()
    with connect(cfg) as conn:
        cur = conn.execute("SELECT id FROM server_host_groups WHERE name = ?", (gn,))
        row = cur.fetchone()
        if not row:
            return {"ok": False, "error": f"группа не найдена: {gn!r}", "error_code": "host_group_not_found"}
        gid = int(row["id"])
        conn.execute("DELETE FROM server_host_group_members WHERE group_id = ?", (gid,))
        for h in norm:
            conn.execute(
                "INSERT INTO server_host_group_members (group_id, host, updated_at) VALUES (?, ?, ?)",
                (gid, h, now),
            )
        conn.execute("UPDATE server_host_groups SET updated_at = ? WHERE id = ?", (now, gid))
    return {"ok": True, "name": gn, "members": norm, "count": len(norm)}


def append_audit_log(cfg: dict, kind: str, ok: bool, detail: dict[str, Any]) -> None:
    """Журнал применений configure / bootstrap / apply_client. Ошибки записи не пробрасываются."""
    try:
        path = (cfg.get("anet_server_config_db") or "").strip()
        if not path:
            return
        k = (kind or "").strip()
        if not k:
            return
        payload = dict(detail or {})
        if "actor" not in payload:
            try:
                from anet_switcher.api_actor import get_api_actor

                actor = get_api_actor()
                if actor:
                    payload["actor"] = {
                        "method": actor.get("method"),
                        "label": actor.get("label"),
                        "user": actor.get("user"),
                    }
            except Exception:
                pass
        dj = json.dumps(payload, ensure_ascii=False)
        with connect(cfg) as conn:
            conn.execute(
                "INSERT INTO apply_audit (at, kind, ok, detail_json) VALUES (?, ?, ?, ?)",
                (time.time(), k, 1 if ok else 0, dj),
            )
    except Exception as e:
        log.warning("append_audit_log: %s", e)


def list_audit_log(cfg: dict, limit: int = 100) -> dict[str, Any]:
    lim = max(1, min(int(limit), 500))
    try:
        with connect(cfg) as conn:
            cur = conn.execute(
                "SELECT id, at, kind, ok, detail_json FROM apply_audit ORDER BY id DESC LIMIT ?",
                (lim,),
            )
            rows = []
            for r in cur.fetchall():
                rows.append(
                    {
                        "id": int(r["id"]),
                        "at": float(r["at"]),
                        "kind": str(r["kind"]),
                        "ok": bool(r["ok"]),
                        "detail": json.loads(r["detail_json"] or "{}"),
                    }
                )
        return {"ok": True, "entries": rows}
    except ValueError as e:
        return {"ok": False, "error": str(e), "entries": []}
    except Exception as e:
        log.warning("list_audit_log: %s", e)
        return {"ok": False, "error": str(e), "entries": []}


def get_host_runtime(cfg: dict, host: str) -> str | None:
    h = (host or "").strip()
    if not h:
        return None
    try:
        with connect(cfg) as conn:
            row = conn.execute("SELECT runtime FROM host_runtime WHERE host = ?", (h,)).fetchone()
            if not row:
                return None
            return str(row["runtime"] or "").strip() or None
    except Exception as e:
        log.debug("get_host_runtime: %s", e)
        return None


def set_host_runtime(cfg: dict, host: str, runtime: str) -> dict[str, Any]:
    h = (host or "").strip()
    rt = (runtime or "").strip().lower()
    if not h:
        return {"ok": False, "error": "пустой host"}
    if rt not in ("systemd", "docker"):
        return {"ok": False, "error": "runtime: systemd|docker"}
    try:
        with connect(cfg) as conn:
            conn.execute(
                "INSERT INTO host_runtime (host, runtime, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(host) DO UPDATE SET runtime = excluded.runtime, updated_at = excluded.updated_at",
                (h, rt, time.time()),
            )
        return {"ok": True, "host": h, "runtime": rt}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def list_host_runtimes(cfg: dict) -> list[dict[str, Any]]:
    try:
        with connect(cfg) as conn:
            cur = conn.execute("SELECT host, runtime, updated_at FROM host_runtime ORDER BY host")
            return [dict(r) for r in cur.fetchall()]
    except Exception as e:
        log.debug("list_host_runtimes: %s", e)
        return []
