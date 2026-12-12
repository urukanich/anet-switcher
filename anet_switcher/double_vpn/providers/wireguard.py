"""WireGuard provider: ip link + wg set; keys via wg genkey или cryptography X25519."""

from __future__ import annotations

import base64
import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from anet_switcher.double_vpn import import_wg, store
from anet_switcher.double_vpn.providers.base import DoubleVpnProvider
from anet_switcher.double_vpn.routing import (
    apply_host_on_wan_routing,
    apply_nat,
    apply_wg_endpoint_routing,
    host_on_wan_status,
    remove_host_on_wan_routing,
    remove_nat,
    remove_wg_endpoint_routing,
    resolve_anet_iface,
    wg_endpoint_routing_status,
)

log = logging.getLogger("anet-switcher.double-vpn.wg")


def _run(cmd: list[str], input_text: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", f"команда не найдена: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def generate_keypair() -> tuple[str, str]:
    """(private_b64, public_b64) WireGuard Curve25519."""
    code, priv, err = _run(["wg", "genkey"])
    if code == 0 and priv:
        c2, pub, e2 = _run(["wg", "pubkey"], input_text=priv + "\n")
        if c2 == 0 and pub:
            return priv.strip(), pub.strip()
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

    sk = X25519PrivateKey.generate()
    priv_raw = sk.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    pub_raw = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(priv_raw).decode("ascii"), base64.b64encode(pub_raw).decode("ascii")


def generate_psk() -> str:
    code, out, _ = _run(["wg", "genpsk"])
    if code == 0 and out:
        return out.strip()
    # 32 random bytes b64
    import os

    return base64.b64encode(os.urandom(32)).decode("ascii")


def _data_dir(cfg: dict) -> Path:
    d = (cfg.get("double_vpn_data_dir") or "").strip()
    if d:
        p = Path(d).expanduser()
    else:
        p = Path("/var/lib/anet-switcher/double-vpn")
    p.mkdir(parents=True, exist_ok=True)
    return p


def ensure_server_keys(cfg: dict) -> tuple[str, str]:
    priv = store.get_meta(cfg, "server_private_key")
    pub = store.get_meta(cfg, "server_public_key")
    if priv and pub:
        return priv, pub
    priv, pub = generate_keypair()
    store.set_meta(cfg, "server_private_key", priv)
    store.set_meta(cfg, "server_public_key", pub)
    key_path = _data_dir(cfg) / "server.key"
    key_path.write_text(priv + "\n", encoding="utf-8")
    key_path.chmod(0o600)
    (_data_dir(cfg) / "server.pub").write_text(pub + "\n", encoding="utf-8")
    return priv, pub


def set_server_keys(cfg: dict, private_key: str) -> str:
    """Записать серверный ключ (миграция); вернуть public."""
    priv = private_key.strip()
    pub = import_wg.pubkey_from_private(priv)
    store.set_meta(cfg, "server_private_key", priv)
    store.set_meta(cfg, "server_public_key", pub)
    key_path = _data_dir(cfg) / "server.key"
    key_path.write_text(priv + "\n", encoding="utf-8")
    key_path.chmod(0o600)
    (_data_dir(cfg) / "server.pub").write_text(pub + "\n", encoding="utf-8")
    return pub


def _iface(cfg: dict) -> str:
    return (cfg.get("double_vpn_iface") or "wg0").strip() or "wg0"


def _listen_port(cfg: dict) -> int:
    return int(cfg.get("double_vpn_listen_port") or 51820)


def _server_address(cfg: dict) -> str:
    """Может быть CSV: 10.66.66.1/24,fd42:42:42::1/64."""
    return (cfg.get("double_vpn_address") or "10.66.0.1/24").strip()


def _server_addresses(cfg: dict) -> list[str]:
    return [a.strip() for a in _server_address(cfg).split(",") if a.strip()]


def _iface_exists(name: str) -> bool:
    code, _, _ = _run(["ip", "link", "show", "dev", name])
    return code == 0


def _peer_allowed_ips(peer: dict[str, Any]) -> str:
    if peer.get("allowed_ips"):
        return str(peer["allowed_ips"]).strip()
    addr = peer.get("address") or ""
    return addr if "/" in addr else f"{addr}/32"


def normalize_endpoint_profile(raw: str | None) -> str:
    """lan (локальная сеть) | public (внешний адрес)."""
    p = (raw or "lan").strip().lower()
    if p in ("lan", "local", "intranet", "private"):
        return "lan"
    if p in ("public", "wan", "external", "internet", "ext"):
        return "public"
    raise ValueError(f"неизвестный endpoint profile: {raw!r} (ожидается lan|public)")


def resolve_client_endpoint(cfg: dict, profile: str = "lan") -> tuple[str, str]:
    """Вернуть (endpoint host:port, profile). public падает на lan только если public не задан — нет, требуем явный public."""
    prof = normalize_endpoint_profile(profile)
    lan = (cfg.get("double_vpn_endpoint") or "").strip()
    pub = (cfg.get("double_vpn_endpoint_public") or "").strip()
    if prof == "public":
        if not pub:
            raise ValueError(
                "не задан double_vpn_endpoint_public — нужен внешний host:port (или скачайте конфиг с endpoint=lan)"
            )
        return pub, "public"
    if not lan:
        raise ValueError("не задан double_vpn_endpoint — нужен host:port для клиентского Endpoint (LAN)")
    return lan, "lan"


def _client_interface_address(peer: dict[str, Any]) -> str:
    """Формат как у wg-quick клиентов: IPv4/32[,IPv6/128]."""
    allowed = _peer_allowed_ips(peer)
    parts: list[str] = []
    for part in allowed.split(","):
        p = part.strip()
        if not p:
            continue
        host, _, pref = p.partition("/")
        if ":" in host:
            parts.append(p if pref else f"{host}/128")
        else:
            parts.append(f"{host}/32")
    if parts:
        return ",".join(parts)
    addr = str(peer.get("address") or "")
    host = addr.split("/")[0]
    return f"{host}/32"


def _parse_wg_show(text: str) -> dict[str, Any]:
    peers: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    iface_public = None
    listening = None
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        if "listening port:" in line:
            listening = line.split(":", 1)[1].strip()
        if line.strip().startswith("peer:"):
            if cur:
                peers.append(cur)
            cur = {"public_key": line.split(":", 1)[1].strip()}
        elif cur is not None:
            if "endpoint:" in line:
                cur["endpoint"] = line.split(":", 1)[1].strip()
            elif "allowed ips:" in line:
                cur["allowed_ips"] = line.split(":", 1)[1].strip()
            elif "latest handshake:" in line:
                cur["latest_handshake"] = line.split(":", 1)[1].strip()
            elif "transfer:" in line:
                cur["transfer"] = line.split(":", 1)[1].strip()
        elif "public key:" in line and iface_public is None:
            iface_public = line.split(":", 1)[1].strip()
    if cur:
        peers.append(cur)
    return {"public_key": iface_public, "listening_port": listening, "peers_live": peers}


def _wg_set_peer(iface: str, peer: dict[str, Any]) -> tuple[int, str]:
    allowed = _peer_allowed_ips(peer)
    psk = peer.get("preshared_key")
    if psk:
        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            tf.write(str(psk).strip() + "\n")
            tf.flush()
            path = tf.name
        try:
            Path(path).chmod(0o600)
            c, _o, e = _run(
                [
                    "wg",
                    "set",
                    iface,
                    "peer",
                    peer["public_key"],
                    "preshared-key",
                    path,
                    "allowed-ips",
                    allowed,
                ]
            )
        finally:
            Path(path).unlink(missing_ok=True)
        return c, e
    c, _o, e = _run(["wg", "set", iface, "peer", peer["public_key"], "allowed-ips", allowed])
    return c, e


class WireGuardProvider(DoubleVpnProvider):
    name = "wireguard"

    def status(self, cfg: dict) -> dict[str, Any]:
        iface = _iface(cfg)
        exists = _iface_exists(iface)
        peers = store.list_peers(cfg)
        out: dict[str, Any] = {
            "ok": True,
            "provider": self.name,
            "iface": iface,
            "up": False,
            "exists": exists,
            "listen_port": _listen_port(cfg),
            "address": _server_address(cfg),
            "endpoint": (cfg.get("double_vpn_endpoint") or "").strip() or None,
            "endpoint_public": (cfg.get("double_vpn_endpoint_public") or "").strip() or None,
            "anet_iface": resolve_anet_iface(cfg),
            "peer_count": len(peers),
            "peers": peers,
            "wg": None,
            "server_public_key": store.get_meta(cfg, "server_public_key"),
            "host_on_wan": bool(cfg.get("double_vpn_host_on_wan")),
            "host_on_wan_status": host_on_wan_status(cfg),
            "endpoint_routing_status": wg_endpoint_routing_status(cfg),
        }
        out["host_on_wan_ok"] = bool((out.get("host_on_wan_status") or {}).get("ok"))
        ers = out.get("endpoint_routing_status") or {}
        out["endpoint_routing_ok"] = bool(ers.get("ok"))
        if ers.get("needs_reapply"):
            out["endpoint_routing_alert"] = ers.get("reason") or "fwmark_rule_or_table_missing"
        if not exists:
            return out
        code, stdout, err = _run(["wg", "show", iface])
        if code != 0:
            out["up"] = False
            out["error"] = err or stdout
            return out
        code_st, st_out, _ = _run(["ip", "-br", "link", "show", "dev", iface])
        out["up"] = code_st == 0 and ("UP" in st_out.upper() or exists)
        out["wg"] = _parse_wg_show(stdout)
        live = {p.get("public_key"): p for p in (out["wg"] or {}).get("peers_live") or []}
        enriched = []
        for p in peers:
            e = dict(p)
            lp = live.get(p["public_key"]) or {}
            e["latest_handshake"] = lp.get("latest_handshake")
            e["transfer"] = lp.get("transfer")
            e["endpoint"] = lp.get("endpoint")
            enriched.append(e)
        out["peers"] = enriched
        return out

    def start(self, cfg: dict) -> dict[str, Any]:
        iface = _iface(cfg)
        priv, _pub = ensure_server_keys(cfg)
        port = _listen_port(cfg)
        addrs = _server_addresses(cfg)
        steps: list[dict[str, Any]] = []

        if not _iface_exists(iface):
            c, o, e = _run(["ip", "link", "add", "dev", iface, "type", "wireguard"])
            steps.append({"step": "ip_link_add", "ok": c == 0, "stderr": e, "stdout": o})
            if c != 0:
                return {"ok": False, "error": e or o or "ip link add failed", "steps": steps}
        else:
            steps.append({"step": "ip_link_add", "ok": True, "skipped": True})

        c, o, e = _run(
            ["wg", "set", iface, "listen-port", str(port), "private-key", "/dev/stdin"],
            input_text=priv + "\n",
        )
        if c != 0:
            keyf = _data_dir(cfg) / "server.key"
            keyf.write_text(priv + "\n", encoding="utf-8")
            keyf.chmod(0o600)
            c, o, e = _run(["wg", "set", iface, "listen-port", str(port), "private-key", str(keyf)])
        steps.append({"step": "wg_set_iface", "ok": c == 0, "stderr": e, "stdout": o})
        if c != 0:
            return {"ok": False, "error": e or o, "steps": steps}

        _run(["ip", "address", "flush", "dev", iface])
        addr_ok = True
        for addr in addrs:
            c, o, e = _run(["ip", "address", "add", addr, "dev", iface])
            ok_one = c == 0 or "File exists" in (e or "")
            addr_ok = addr_ok and ok_one
            steps.append({"step": f"ip_addr {addr}", "ok": ok_one, "stderr": e})
        if not addr_ok:
            return {"ok": False, "error": "не удалось назначить Address", "steps": steps}

        c, o, e = _run(["ip", "link", "set", "up", "dev", iface])
        steps.append({"step": "ip_link_up", "ok": c == 0, "stderr": e})
        if c != 0:
            return {"ok": False, "error": e or o, "steps": steps}

        sync = self.sync_peers(cfg)
        steps.append({"step": "sync_peers", **{k: sync[k] for k in sync if k != "ok"}, "ok": sync.get("ok")})

        nat = apply_nat(cfg)
        steps.append({"step": "nat", "ok": nat.get("ok"), "detail": nat})

        # Replies to mobile/LTE peers must leave via LAN, not ANet TUN.
        ep = apply_wg_endpoint_routing(cfg)
        steps.append({"step": "wg_endpoint_routing", "ok": ep.get("ok"), "detail": ep})

        # Host → underlay; WG guests → ANet table (opt-in double_vpn_host_on_wan).
        how = apply_host_on_wan_routing(cfg)
        steps.append({"step": "host_on_wan", "ok": how.get("ok", True), "detail": how})

        ok = all(s.get("ok", True) for s in steps)
        return {"ok": ok, "iface": iface, "steps": steps, "status": self.status(cfg)}

    def stop(self, cfg: dict) -> dict[str, Any]:
        iface = _iface(cfg)
        steps: list[dict[str, Any]] = []
        how = remove_host_on_wan_routing(cfg)
        steps.append({"step": "host_on_wan_remove", "ok": True, "detail": how})
        ep = remove_wg_endpoint_routing(cfg)
        steps.append({"step": "wg_endpoint_routing_remove", "ok": True, "detail": ep})
        nat = remove_nat(cfg)
        steps.append({"step": "nat_remove", "ok": True, "detail": nat})
        if _iface_exists(iface):
            c, o, e = _run(["ip", "link", "set", "down", "dev", iface])
            steps.append({"step": "ip_link_down", "ok": c == 0, "stderr": e})
            c2, o2, e2 = _run(["ip", "link", "delete", "dev", iface])
            steps.append({"step": "ip_link_delete", "ok": c2 == 0, "stderr": e2})
        else:
            steps.append({"step": "ip_link_delete", "ok": True, "skipped": True})
        return {"ok": True, "iface": iface, "steps": steps}

    def sync_peers(self, cfg: dict) -> dict[str, Any]:
        iface = _iface(cfg)
        if not _iface_exists(iface):
            return {"ok": True, "skipped": True, "reason": "iface down"}
        # full peer records with secrets for PSK
        peers_full = []
        for p in store.list_peers(cfg):
            full = store.get_peer(cfg, int(p["id"]))
            if full:
                peers_full.append(full)
        code, stdout, _ = _run(["wg", "show", iface, "peers"])
        live = [p for p in (stdout or "").split() if p]
        for pk in live:
            _run(["wg", "set", iface, "peer", pk, "remove"])
        applied = []
        for p in peers_full:
            if not p.get("enabled", True):
                continue
            c, e = _wg_set_peer(iface, p)
            applied.append({"name": p["name"], "ok": c == 0, "stderr": e})
        return {"ok": all(a["ok"] for a in applied) if applied else True, "applied": applied}

    def create_peer(self, cfg: dict, name: str, address: str | None = None) -> dict[str, Any]:
        n = (name or "").strip()
        if not n:
            return {"ok": False, "error": "пустое имя"}
        if store.get_peer_by_name(cfg, n):
            return {"ok": False, "error": f"peer уже есть: {n}", "error_code": "peer_exists"}
        ensure_server_keys(cfg)
        priv, pub = generate_keypair()
        psk = generate_psk()
        try:
            addr = (address or "").strip() or store.next_peer_address(cfg, _server_address(cfg))
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        # dual-stack AllowedIPs if server has IPv6
        allowed = addr if "/" in addr else f"{addr}/32"
        for sa in _server_addresses(cfg):
            if ":" in sa.split("/")[0]:
                import ipaddress

                net6 = ipaddress.ip_interface(sa).network
                # map last octet of v4 into ::N if possible
                host4 = addr.split("/")[0]
                last = int(host4.split(".")[-1])
                peer6 = net6.network_address + last
                allowed = f"{allowed},{peer6}/128"
                break
        peer = store.insert_peer(
            cfg,
            name=n,
            public_key=pub,
            private_key=priv,
            address=addr.split(",")[0].strip(),
            preshared_key=psk,
            allowed_ips=allowed,
        )
        sync = self.sync_peers(cfg)
        return {
            "ok": True,
            "peer": {
                "id": peer["id"],
                "name": peer["name"],
                "public_key": peer["public_key"],
                "private_key": priv,
                "preshared_key": psk,
                "address": peer["address"],
                "allowed_ips": peer.get("allowed_ips"),
                "created_at": peer["created_at"],
            },
            "sync": sync,
        }

    def delete_peer(self, cfg: dict, peer_id: int) -> dict[str, Any]:
        peer = store.get_peer(cfg, peer_id)
        if not peer:
            return {"ok": False, "error": "peer не найден", "error_code": "not_found"}
        store.delete_peer(cfg, peer_id)
        iface = _iface(cfg)
        if _iface_exists(iface):
            _run(["wg", "set", iface, "peer", peer["public_key"], "remove"])
        return {"ok": True, "deleted_id": peer_id, "name": peer["name"]}

    def render_client_config(self, cfg: dict, peer_id: int, endpoint_profile: str = "lan") -> str:
        peer = store.get_peer(cfg, peer_id)
        if not peer:
            raise ValueError("peer не найден")
        if not peer.get("private_key"):
            raise ValueError(
                "у peer нет private_key (импортирован только pub/PSK) — существующий клиентский .conf менять не нужно"
            )
        _priv, server_pub = ensure_server_keys(cfg)
        endpoint, _prof = resolve_client_endpoint(cfg, endpoint_profile)
        # Без DNS при AllowedIPs=0.0.0.0/0 мобильные клиенты «подключены», но без интернета по имени.
        dns = (cfg.get("double_vpn_dns") or "").strip() or "1.1.1.1,8.8.8.8"
        # IPv4-only tunnel + MTU 1280: на LTE/CGNAT ::/0 и крупный MTU часто дают «есть handshake, нет веба».
        client_addr = (peer.get("address") or "").strip() or _client_interface_address(peer)
        if "," in client_addr:
            # берём только IPv4 Address для клиентского conf
            v4 = next((p.strip() for p in client_addr.split(",") if ":" not in p.split("/")[0]), None)
            if v4:
                client_addr = v4
        lines = [
            "[Interface]",
            f"PrivateKey = {peer['private_key']}",
            f"Address = {client_addr}",
            f"DNS = {dns}",
            "MTU = 1280",
        ]
        lines += [
            "",
            "[Peer]",
            f"PublicKey = {server_pub}",
        ]
        if peer.get("preshared_key"):
            lines.append(f"PresharedKey = {peer['preshared_key']}")
        lines += [
            f"Endpoint = {endpoint}",
            "AllowedIPs = 0.0.0.0/0",
            "PersistentKeepalive = 25",
            "",
        ]
        return "\n".join(lines)

    def import_wg_quick(
        self,
        cfg: dict,
        *,
        conf_text: str | None = None,
        conf_path: str | None = None,
        replace_peers: bool = False,
    ) -> dict[str, Any]:
        """Импорт серверного ключа и peers из wg-quick conf (клиентские .conf не трогаем)."""
        if conf_text:
            parsed = import_wg.parse_wg_quick_conf(conf_text)
        elif conf_path:
            parsed = import_wg.parse_wg_quick_file(conf_path)
        else:
            return {"ok": False, "error": "нужен conf_text или conf_path"}

        iface = parsed["interface"]
        pub = set_server_keys(cfg, iface["private_key"])

        suggested: dict[str, Any] = {
            "double_vpn_address": iface.get("address"),
            "double_vpn_listen_port": iface.get("listen_port"),
            "double_vpn_iface": _iface(cfg),
        }

        if replace_peers:
            store.clear_peers(cfg)

        imported = []
        for p in parsed["peers"]:
            row = store.upsert_peer_by_public_key(
                cfg,
                name=p["name"],
                public_key=p["public_key"],
                address=p["address"],
                private_key=None,
                preshared_key=p.get("preshared_key"),
                allowed_ips=p.get("allowed_ips"),
            )
            imported.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "public_key": row["public_key"],
                    "address": row["address"],
                    "has_preshared_key": bool(row.get("preshared_key")),
                }
            )

        sync = self.sync_peers(cfg) if _iface_exists(_iface(cfg)) else {"ok": True, "skipped": True}

        return {
            "ok": True,
            "server_public_key": pub,
            "imported_peers": imported,
            "peer_count": len(imported),
            "suggested_toml": {k: v for k, v in suggested.items() if v is not None and v != ""},
            "migration_note": (
                "Остановите wg-quick@wg0 перед POST /double-vpn/start: "
                "systemctl disable --now wg-quick@wg0. "
                "Выставьте в switcher.toml listen_port/address/endpoint как в suggested_toml "
                "(endpoint = host:port, которым уже пользуются клиенты). "
                "Существующие клиентские .conf менять не нужно."
            ),
            "sync": sync,
            "source_path": parsed.get("source_path"),
        }
