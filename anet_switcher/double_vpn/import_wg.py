"""Импорт существующего wg-quick conf (миграция без смены клиентских .conf)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


def _section_kv(block: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in block.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(";"):
            continue
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        # PostUp/PostDown may repeat — keep last or collect? for import we only need Address/ListenPort/PrivateKey
        if key in ("PostUp", "PostDown", "PreUp", "PreDown"):
            continue
        out[key] = v.strip()
    return out


def _split_sections(text: str) -> list[tuple[str, str, str | None]]:
    """[(kind, body, comment_name), ...] kind=Interface|Peer; comment_name from ### Client foo."""
    sections: list[tuple[str, str, str | None]] = []
    current_kind: str | None = None
    current_name: str | None = None
    buf: list[str] = []
    pending_name: str | None = None

    def flush() -> None:
        nonlocal current_kind, current_name, buf
        if current_kind is not None:
            sections.append((current_kind, "\n".join(buf), current_name))
        buf = []
        current_kind = None
        current_name = None

    for line in text.splitlines():
        m_sec = re.match(r"^\s*\[(Interface|Peer)\]\s*$", line, re.I)
        if m_sec:
            flush()
            current_kind = m_sec.group(1).capitalize()
            if current_kind == "Peer":
                current_name = pending_name
            else:
                current_name = None
            pending_name = None
            continue
        m_name = re.match(r"^\s*###\s*Client\s+(.+?)\s*$", line, re.I)
        if m_name:
            pending_name = m_name.group(1).strip()
            continue
        m_name2 = re.match(r"^\s*#\s*(?:Client|Peer)\s*[:\-]?\s*(.+?)\s*$", line, re.I)
        if m_name2 and pending_name is None:
            pending_name = m_name2.group(1).strip()
            continue
        if current_kind is not None:
            buf.append(line)
    flush()
    return sections


def _primary_ipv4_from_allowed(allowed: str) -> str:
    """10.66.66.2/32,fd42::2/128 → 10.66.66.2/32"""
    for part in (allowed or "").split(","):
        p = part.strip()
        if not p:
            continue
        host = p.split("/")[0]
        if ":" not in host:
            return p if "/" in p else f"{p}/32"
    raise ValueError(f"нет IPv4 в AllowedIPs: {allowed!r}")


def parse_wg_quick_conf(text: str) -> dict[str, Any]:
    """Разобрать серверный wg-quick conf → server + peers (без PostUp)."""
    iface: dict[str, Any] | None = None
    peers: list[dict[str, Any]] = []
    for kind, body, name in _split_sections(text):
        kv = _section_kv(body)
        if kind == "Interface":
            priv = kv.get("PrivateKey")
            if not priv:
                raise ValueError("в [Interface] нет PrivateKey")
            addr = kv.get("Address") or ""
            port_s = kv.get("ListenPort") or ""
            iface = {
                "private_key": priv.strip(),
                "address": addr.strip(),
                "listen_port": int(port_s) if port_s.strip().isdigit() else None,
            }
        elif kind == "Peer":
            pub = (kv.get("PublicKey") or "").strip()
            if not pub:
                continue
            allowed = (kv.get("AllowedIPs") or "").strip()
            if not allowed:
                raise ValueError(f"peer {pub[:12]}… без AllowedIPs")
            peers.append(
                {
                    "name": (name or f"peer-{pub[:8]}").strip(),
                    "public_key": pub,
                    "preshared_key": (kv.get("PresharedKey") or "").strip() or None,
                    "allowed_ips": allowed,
                    "address": _primary_ipv4_from_allowed(allowed),
                }
            )
    if not iface:
        raise ValueError("нет секции [Interface]")
    return {"interface": iface, "peers": peers}


def parse_wg_quick_file(path: str | Path) -> dict[str, Any]:
    p = Path(path).expanduser()
    text = p.read_text(encoding="utf-8")
    out = parse_wg_quick_conf(text)
    out["source_path"] = str(p)
    return out


def pubkey_from_private(private_key: str) -> str:
    """Публичный ключ из private (wg pubkey или cryptography)."""
    from anet_switcher.double_vpn.providers.wireguard import _run

    code, pub, err = _run(["wg", "pubkey"], input_text=private_key.strip() + "\n")
    if code == 0 and pub:
        return pub.strip()
    import base64

    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = base64.b64decode(private_key.strip())
    sk = X25519PrivateKey.from_private_bytes(raw)
    return base64.b64encode(sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")
