"""SQLite: double-vpn server meta + peers."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger("anet-switcher.double-vpn.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dvpn_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dvpn_peers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    public_key TEXT NOT NULL UNIQUE,
    private_key TEXT,
    address TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_dvpn_peers_name ON dvpn_peers(name);
"""

_MIGRATIONS = (
    ("preshared_key", "ALTER TABLE dvpn_peers ADD COLUMN preshared_key TEXT"),
    ("allowed_ips", "ALTER TABLE dvpn_peers ADD COLUMN allowed_ips TEXT"),
)


def _db_path(cfg: dict) -> Path:
    p = (cfg.get("double_vpn_db") or "").strip()
    if p:
        return Path(p).expanduser()
    data = (cfg.get("double_vpn_data_dir") or "").strip()
    if data:
        return Path(data).expanduser() / "double-vpn.sqlite"
    sp = (cfg.get("state_persistence_path") or "").strip()
    if sp:
        return Path(sp).expanduser().parent / "double-vpn.sqlite"
    return Path("/var/lib/anet-switcher/double-vpn.sqlite")


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(dvpn_peers)").fetchall()}
    for name, sql in _MIGRATIONS:
        if name not in cols:
            conn.execute(sql)


@contextmanager
def connect(cfg: dict) -> Iterator[sqlite3.Connection]:
    path = _db_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_meta(cfg: dict, key: str, default: str | None = None) -> str | None:
    with connect(cfg) as conn:
        row = conn.execute("SELECT value FROM dvpn_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default


def set_meta(cfg: dict, key: str, value: str) -> None:
    with connect(cfg) as conn:
        conn.execute(
            "INSERT INTO dvpn_meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def _peer_from_row(r: sqlite3.Row, *, include_secrets: bool) -> dict[str, Any]:
    allowed = r["allowed_ips"]
    psk = r["preshared_key"]
    out: dict[str, Any] = {
        "id": int(r["id"]),
        "name": str(r["name"]),
        "public_key": str(r["public_key"]),
        "address": str(r["address"]),
        "allowed_ips": str(allowed) if allowed else None,
        "created_at": float(r["created_at"]),
        "enabled": bool(r["enabled"]),
        "has_private_key": bool(r["private_key"]),
        "has_preshared_key": bool(psk),
    }
    if include_secrets:
        out["private_key"] = str(r["private_key"]) if r["private_key"] else None
        out["preshared_key"] = str(psk) if psk else None
    return out


def list_peers(cfg: dict) -> list[dict[str, Any]]:
    with connect(cfg) as conn:
        rows = conn.execute(
            "SELECT id, name, public_key, private_key, address, allowed_ips, preshared_key, "
            "created_at, enabled FROM dvpn_peers ORDER BY id"
        ).fetchall()
        return [_peer_from_row(r, include_secrets=False) for r in rows]


def get_peer(cfg: dict, peer_id: int) -> dict[str, Any] | None:
    with connect(cfg) as conn:
        r = conn.execute(
            "SELECT id, name, public_key, private_key, address, allowed_ips, preshared_key, "
            "created_at, enabled FROM dvpn_peers WHERE id = ?",
            (int(peer_id),),
        ).fetchone()
        if not r:
            return None
        return _peer_from_row(r, include_secrets=True)


def get_peer_by_name(cfg: dict, name: str) -> dict[str, Any] | None:
    with connect(cfg) as conn:
        r = conn.execute(
            "SELECT id, name, public_key, private_key, address, allowed_ips, preshared_key, "
            "created_at, enabled FROM dvpn_peers WHERE name = ?",
            ((name or "").strip(),),
        ).fetchone()
        if not r:
            return None
        return _peer_from_row(r, include_secrets=True)


def get_peer_by_public_key(cfg: dict, public_key: str) -> dict[str, Any] | None:
    with connect(cfg) as conn:
        r = conn.execute(
            "SELECT id, name, public_key, private_key, address, allowed_ips, preshared_key, "
            "created_at, enabled FROM dvpn_peers WHERE public_key = ?",
            (public_key.strip(),),
        ).fetchone()
        if not r:
            return None
        return _peer_from_row(r, include_secrets=True)


def next_peer_address(cfg: dict, server_cidr: str) -> str:
    """Выдать следующий свободный /32 в подсети (пропуская .0, .1=сервер, .255)."""
    import ipaddress

    # first IPv4 from possibly comma-separated server Address
    first = server_cidr.split(",")[0].strip()
    net = ipaddress.ip_network(first, strict=False)
    if net.version != 4:
        raise ValueError("next_peer_address: нужна IPv4 подсеть в double_vpn_address")
    used = {p["address"].split("/")[0].split(",")[0] for p in list_peers(cfg)}
    server_host = str(net.network_address + 1)
    used.add(server_host)
    for host in net.hosts():
        hs = str(host)
        if hs in used:
            continue
        return f"{hs}/32"
    raise ValueError("нет свободных адресов в double_vpn_address подсети")


def insert_peer(
    cfg: dict,
    *,
    name: str,
    public_key: str,
    private_key: str | None,
    address: str,
    preshared_key: str | None = None,
    allowed_ips: str | None = None,
) -> dict[str, Any]:
    n = (name or "").strip()
    if not n:
        raise ValueError("пустое имя peer")
    now = time.time()
    with connect(cfg) as conn:
        cur = conn.execute(
            "INSERT INTO dvpn_peers (name, public_key, private_key, address, created_at, enabled, "
            "preshared_key, allowed_ips) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            (
                n,
                public_key.strip(),
                private_key,
                address.strip(),
                now,
                (preshared_key or "").strip() or None,
                (allowed_ips or "").strip() or None,
            ),
        )
        pid = int(cur.lastrowid or 0)
    return get_peer(cfg, pid) or {
        "id": pid,
        "name": n,
        "public_key": public_key,
        "private_key": private_key,
        "preshared_key": preshared_key,
        "address": address,
        "allowed_ips": allowed_ips,
        "created_at": now,
        "enabled": True,
    }


def upsert_peer_by_public_key(
    cfg: dict,
    *,
    name: str,
    public_key: str,
    address: str,
    private_key: str | None = None,
    preshared_key: str | None = None,
    allowed_ips: str | None = None,
) -> dict[str, Any]:
    """Создать или обновить peer по public_key (импорт wg-quick; private_key клиента обычно нет)."""
    existing = get_peer_by_public_key(cfg, public_key)
    if not existing:
        # name collision → suffix
        base = (name or "peer").strip() or "peer"
        candidate = base
        i = 2
        while get_peer_by_name(cfg, candidate):
            candidate = f"{base}-{i}"
            i += 1
        return insert_peer(
            cfg,
            name=candidate,
            public_key=public_key,
            private_key=private_key,
            address=address,
            preshared_key=preshared_key,
            allowed_ips=allowed_ips,
        )
    new_name = (name or existing["name"]).strip() or existing["name"]
    other = get_peer_by_name(cfg, new_name)
    if other and int(other["id"]) != int(existing["id"]):
        new_name = f"{new_name}-{existing['id']}"
    with connect(cfg) as conn:
        # keep existing private_key unless new one provided
        conn.execute(
            "UPDATE dvpn_peers SET name = ?, address = ?, "
            "preshared_key = COALESCE(?, preshared_key), "
            "allowed_ips = COALESCE(?, allowed_ips), "
            "private_key = COALESCE(?, private_key), enabled = 1 "
            "WHERE id = ?",
            (
                new_name,
                address.strip(),
                (preshared_key or "").strip() or None,
                (allowed_ips or "").strip() or None,
                private_key,
                existing["id"],
            ),
        )
    return get_peer(cfg, int(existing["id"])) or existing


def delete_peer(cfg: dict, peer_id: int) -> bool:
    with connect(cfg) as conn:
        cur = conn.execute("DELETE FROM dvpn_peers WHERE id = ?", (int(peer_id),))
        return cur.rowcount > 0


def clear_peers(cfg: dict) -> int:
    with connect(cfg) as conn:
        cur = conn.execute("DELETE FROM dvpn_peers")
        return int(cur.rowcount)
