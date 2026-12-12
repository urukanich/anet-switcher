"""
Проверки для переключения: доступность ANet (handshake), совпадение egress IP с сервером.
Обновление client.toml и перезапуск anet-client.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlparse, urlunparse

NONCE_LEN = 12
UDP_TIMEOUT = 10.0

# Кэш резолва hostname для egress_check_url (анти DNS-блип).
EGRESS_DNS_CACHE_TTL_SEC = 3600
_egress_dns_lock = threading.Lock()
_egress_dns_cache: dict[str, tuple[str, float]] = {}  # hostname -> (ip, monotonic_ts)

try:
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
except ImportError:
    ChaCha20Poly1305 = None


def _varint_encode(n: int) -> bytes:
    out = []
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _encode_bytes_field(tag: int, data: bytes) -> bytes:
    return bytes([(tag << 3) | 2]) + _varint_encode(len(data)) + data


def _encode_dh_client_exchange(public_key: bytes, client_signed_dh_key: bytes, client_public_key: bytes) -> bytes:
    inner = (
        _encode_bytes_field(1, public_key)
        + _encode_bytes_field(2, client_signed_dh_key)
        + _encode_bytes_field(3, client_public_key)
    )
    return _encode_bytes_field(1, inner)


def _handshake_cipher_key(server_pub_key_bytes: bytes) -> bytes:
    return hashlib.sha256(server_pub_key_bytes).digest()


def _ed25519_sign_and_pubkey(private_key_b64: str):
    raw = base64.standard_b64decode(private_key_b64.strip())
    if len(raw) != 32:
        raise ValueError("Ed25519 private key must be 32 bytes")
    try:
        from nacl.encoding import RawEncoder
        from nacl.signing import SigningKey

        sk = SigningKey(raw)
        return sk.verify_key.encode(encoder=RawEncoder), sk
    except ImportError:
        pass
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    sk = Ed25519PrivateKey.from_private_bytes(raw)
    pub = sk.public_key()
    return pub.public_bytes(Encoding.Raw, PublicFormat.Raw), sk


def _sign_dh_key(signing_key, dh_pub: bytes) -> bytes:
    out = signing_key.sign(dh_pub)
    if hasattr(out, "signature"):
        return bytes(out.signature)
    return bytes(out)


def _x25519_ephemeral() -> tuple[bytes, bytes]:
    try:
        from nacl.public import PrivateKey

        priv = PrivateKey.generate()
        return bytes(priv), bytes(priv.public_key)
    except Exception:
        pass
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    priv = X25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv.private_bytes_raw(), pub


def _wrap_handshake_datagram(payload: bytes) -> bytes:
    """
    ANet ≥0.7: UDP handshake всегда с 2-байтовым frag-заголовком [index][total]
    (даже при frag_enabled=false → index=0, total=1). Без него MultiKeyAnetUdpSocket
    / DatagramReassembler молча отбрасывает пакет → таймаут в диагностике.
    Ответ Phase II сервер шлёт без этого заголовка (сырой UDP).
    """
    return bytes((0, 1)) + payload


def _unwrap_handshake_datagram(data: bytes) -> bytes:
    """Снять frag-заголовок, если ответ случайно обёрнут (total==1); иначе вернуть как есть."""
    if len(data) >= 2 and data[0] == 0 and data[1] == 1 and len(data) > 2 + NONCE_LEN:
        # Эвристика: после снятия должен остаться nonce(12)+tag≥16
        inner = data[2:]
        if len(inner) >= NONCE_LEN + 16:
            return inner
    return data


def normalize_probe_via_iface(raw: str | None) -> str | None:
    """
    Явный raw для сокета: off/false → None; непустой iface → как есть.
    Пустая строка здесь тоже None (резолв default underlay — в ``resolve_probe_via_iface``).
    """
    s = (raw or "").strip()
    if not s or s.lower() in ("0", "off", "false", "no", "-"):
        return None
    return s


def resolve_probe_via_iface(cfg: dict | None) -> str | None:
    """
    Underlay iface для проб пула. По умолчанию **включён** (не через ANet TUN):
    ``probe_via_iface`` → иначе ``double_vpn_lan_iface`` → ``eth0``.
    Явно ``off`` / ``false`` — пробы по default route (могут уйти в TUN).
    """
    cfg = cfg or {}
    raw = str(cfg.get("probe_via_iface") or "").strip()
    if raw.lower() in ("0", "off", "false", "no", "-"):
        return None
    if raw:
        return raw
    lan = str(cfg.get("double_vpn_lan_iface") or "").strip()
    return lan or "eth0"


def iface_ipv4_addrs(iface: str) -> list[str]:
    """IPv4-адреса на iface (`ip -4 -o addr show`)."""
    iface = (iface or "").strip()
    if not iface:
        return []
    try:
        r = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "dev", iface],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode != 0:
        return []
    out: list[str] = []
    for line in (r.stdout or "").splitlines():
        parts = line.split()
        if "inet" in parts:
            i = parts.index("inet")
            if i + 1 < len(parts):
                cidr = parts[i + 1]
                out.append(cidr.split("/", 1)[0])
    return out


def bind_socket_to_iface(sock: socket.socket, iface: str) -> None:
    """
    Привязать сокет к underlay iface: SO_BINDTODEVICE (Linux) или bind на IPv4 iface.
    При неудаче — OSError (проба должна явно упасть, без тихого ухода в TUN).
    """
    iface = (iface or "").strip()
    if not iface:
        return
    bindtodevice = getattr(socket, "SO_BINDTODEVICE", None)
    if bindtodevice is not None:
        try:
            sock.setsockopt(socket.SOL_SOCKET, bindtodevice, (iface + "\0").encode("utf-8"))
            return
        except OSError:
            pass
    addrs = iface_ipv4_addrs(iface)
    if not addrs:
        raise OSError(f"не удалось привязать к iface {iface!r}: нет IPv4 / SO_BINDTODEVICE")
    sock.bind((addrs[0], 0))


def open_tcp_via_iface(
    host: str,
    port: int,
    *,
    timeout: float,
    via_iface: str | None = None,
) -> socket.socket:
    """TCP connect с опциональной привязкой к underlay iface (для Paramiko sock= / TCP RTT)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        iface = normalize_probe_via_iface(via_iface)
        if iface:
            bind_socket_to_iface(sock, iface)
        sock.connect((host, int(port)))
        return sock
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise


def check_anet_reachable(
    host: str,
    port: int,
    keys: dict,
    *,
    via_iface: str | None = None,
) -> tuple[bool, str]:
    """Проверка доступности ANet по handshake (Phase I -> Phase II). keys: private_key, server_pub_key (base64)."""
    if ChaCha20Poly1305 is None:
        return False, "нет cryptography"

    server_pub_b64 = (keys.get("server_pub_key") or "").strip().strip("\"'")
    private_key_b64 = (keys.get("private_key") or "").strip().strip("\"'")
    if not server_pub_b64 or not private_key_b64:
        return False, "нет ключей"

    try:
        server_pub_bytes = base64.standard_b64decode(server_pub_b64)
        if len(server_pub_bytes) != 32:
            return False, "неверный server_pub_key"
    except Exception as e:
        return False, f"server_pub_key: {e}"

    try:
        client_pub_bytes, signing_key = _ed25519_sign_and_pubkey(private_key_b64)
    except Exception as e:
        return False, f"ключ: {e}"

    try:
        ephem_pub = _x25519_ephemeral()[1]
    except Exception as e:
        return False, f"x25519: {e}"

    signed_dh = _sign_dh_key(signing_key, ephem_pub)
    # Message { dh_client_exchange, padding } — padding пустой ок для proto3
    msg_bytes = _encode_dh_client_exchange(ephem_pub, signed_dh, client_pub_bytes)
    key = _handshake_cipher_key(server_pub_bytes)
    import os

    nonce = os.urandom(NONCE_LEN)
    cipher = ChaCha20Poly1305(key)
    ciphertext = cipher.encrypt(nonce, msg_bytes, None)
    packet = _wrap_handshake_datagram(nonce + ciphertext)

    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(UDP_TIMEOUT)
        iface = normalize_probe_via_iface(via_iface)
        if iface:
            bind_socket_to_iface(sock, iface)
        sock.sendto(packet, (host, port))
        data = sock.recv(65535)
    except TimeoutError:
        return False, "таймаут"
    except (socket.gaierror, OSError) as e:
        return False, str(e)
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass

    data = _unwrap_handshake_datagram(data)
    if len(data) < NONCE_LEN + 16:
        return False, "короткий ответ"
    try:
        plain = cipher.decrypt(data[:NONCE_LEN], data[NONCE_LEN:], None)
    except Exception:
        return False, "ошибка расшифровки"
    if len(plain) < 2 or plain[0] != (2 << 3) | 2:
        return False, "не DhServerExchange"
    return True, "OK"


def route_output_dev(dest: str = "1.1.1.1") -> str | None:
    """Linux: имя iface для трафика до dest (`ip route get`). Иначе None."""
    dest = (dest or "").strip() or "1.1.1.1"
    try:
        r = subprocess.run(
            ["ip", "-4", "route", "get", dest],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if r.returncode != 0:
            return None
        parts = (r.stdout or "").split()
        if "dev" in parts:
            i = parts.index("dev")
            if i + 1 < len(parts):
                return parts[i + 1]
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    return None


def clear_egress_dns_cache() -> None:
    """Сброс process-wide кэша резолва (для тестов)."""
    with _egress_dns_lock:
        _egress_dns_cache.clear()


def _is_ip_literal(host: str) -> bool:
    h = (host or "").strip().strip("[]")
    if not h:
        return False
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


def _egress_dns_cache_get(hostname: str) -> str | None:
    now = time.monotonic()
    with _egress_dns_lock:
        hit = _egress_dns_cache.get(hostname)
        if not hit:
            return None
        ip, ts = hit
        if now - ts > EGRESS_DNS_CACHE_TTL_SEC:
            return None
        return ip


def _egress_dns_cache_set(hostname: str, ip: str) -> None:
    with _egress_dns_lock:
        _egress_dns_cache[hostname] = (ip, time.monotonic())


def _resolve_hostname_prefer_ipv4(hostname: str) -> str:
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    if not infos:
        raise socket.gaierror(socket.EAI_NONAME, f"no addr for {hostname}")
    v4 = [i for i in infos if i[0] == socket.AF_INET]
    chosen = (v4 or infos)[0]
    return chosen[4][0]


def _url_replace_host_with_ip(url: str, ip: str, *, port: int | None) -> str:
    p = urlparse(url)
    host = ip.strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None:
        netloc = f"{host}:{int(port)}"
    else:
        netloc = host
    path = p.path if p.path else ""
    return urlunparse((p.scheme, netloc, path, p.params, p.query, p.fragment))


def _http_get_text(
    url: str,
    timeout_sec: float,
    *,
    connect_ip: str | None = None,
    server_hostname: str | None = None,
) -> str:
    """
    GET → text. При connect_ip: коннект на IP, Host + TLS SNI = server_hostname.
    """
    import httpx

    if not connect_ip or not server_hostname or _is_ip_literal(server_hostname):
        with httpx.Client(timeout=timeout_sec) as client:
            r = client.get(url)
            r.raise_for_status()
            return (r.text or "").strip()

    p = urlparse(url)
    ip_url = _url_replace_host_with_ip(url, connect_ip, port=p.port)
    host_header = server_hostname
    if p.port and not ((p.scheme == "https" and p.port == 443) or (p.scheme == "http" and p.port == 80)):
        host_header = f"{server_hostname}:{int(p.port)}"
    with httpx.Client(timeout=timeout_sec) as client:
        r = client.request(
            "GET",
            ip_url,
            headers={"Host": host_header},
            extensions={"sni_hostname": server_hostname},
        )
        r.raise_for_status()
        return (r.text or "").strip()


def _parse_http_body(raw: bytes) -> str:
    if b"\r\n\r\n" in raw:
        head, body = raw.split(b"\r\n\r\n", 1)
    elif b"\n\n" in raw:
        head, body = raw.split(b"\n\n", 1)
    else:
        return raw.decode("utf-8", errors="replace").strip()
    status = head.split(b"\n", 1)[0].decode("ascii", errors="replace")
    parts = status.split()
    if len(parts) < 2 or not parts[1].startswith("2"):
        raise OSError(f"HTTP error: {status.strip()}")
    return body.decode("utf-8", errors="replace").strip()


def _http_get_text_via_iface(
    url: str,
    timeout_sec: float,
    via_iface: str,
    *,
    connect_ip: str | None = None,
    server_hostname: str | None = None,
) -> str:
    """GET с SO_BINDTODEVICE (трафик через TUN даже если main → underlay)."""
    import ssl

    p = urlparse(url)
    hostname = (server_hostname or p.hostname or "").strip()
    if not hostname:
        raise ValueError("no hostname")
    scheme = (p.scheme or "https").lower()
    port = p.port or (443 if scheme == "https" else 80)
    target = (connect_ip or hostname).strip()
    if target.startswith("[") and target.endswith("]"):
        target = target[1:-1]
    path = p.path if p.path else "/"
    if p.query:
        path = f"{path}?{p.query}"
    host_header = hostname
    if p.port and not ((scheme == "https" and p.port == 443) or (scheme == "http" and p.port == 80)):
        host_header = f"{hostname}:{int(p.port)}"

    sock: socket.socket | ssl.SSLSocket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_sec)
        bind_socket_to_iface(sock, via_iface)
        sock.connect((target, int(port)))
        if scheme == "https":
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=hostname)
        req = f"GET {path} HTTP/1.1\r\nHost: {host_header}\r\nUser-Agent: anet-switcher\r\nConnection: close\r\n\r\n"
        sock.sendall(req.encode("ascii"))
        chunks: list[bytes] = []
        while True:
            try:
                chunk = sock.recv(65536)
            except TimeoutError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        return _parse_http_body(b"".join(chunks))
    finally:
        try:
            sock.close()
        except OSError:
            pass


def get_egress_ip(
    url: str,
    timeout_sec: float = 10.0,
    *,
    via_iface: str | None = None,
) -> tuple[bool, str]:
    """
    Возвращает (успех, текущий внешний IP или сообщение об ошибке).

    via_iface: если задан (обычно tun anet-client) — HTTP с bind к iface
    (нужно при host_on_wan, когда main default → underlay). Иначе — обычный httpx.

    Hostname в URL резолвится отдельно; при DNS-блипе используется кэш IP
    (TTL EGRESS_DNS_CACHE_TTL_SEC) с Host/SNI на исходное имя.
    """
    iface = (via_iface or "").strip()
    if iface and Path("/sys/class/net").is_dir() and not Path(f"/sys/class/net/{iface}").exists():
        return False, f"нет iface {iface}"
    try:
        p = urlparse((url or "").strip())
        hostname = p.hostname
        if not hostname:
            return False, "bad egress_check_url: no host"

        connect_ip: str | None = None
        if _is_ip_literal(hostname):
            connect_ip = hostname.strip("[]")
        else:
            try:
                connect_ip = _resolve_hostname_prefer_ipv4(hostname)
                _egress_dns_cache_set(hostname, connect_ip)
            except OSError as e:
                cached = _egress_dns_cache_get(hostname)
                if cached:
                    connect_ip = cached
                else:
                    return False, str(e)

        if iface:
            text = _http_get_text_via_iface(
                url,
                timeout_sec,
                iface,
                connect_ip=connect_ip,
                server_hostname=None if _is_ip_literal(hostname) else hostname,
            )
        elif _is_ip_literal(hostname):
            text = _http_get_text(url, timeout_sec)
        else:
            text = _http_get_text(
                url,
                timeout_sec,
                connect_ip=connect_ip,
                server_hostname=hostname,
            )
        return True, text
    except Exception as e:
        return False, str(e)


def format_host_port(host: str, port: int) -> str:
    """Собрать host:port; для голого IPv6 добавить скобки."""
    h = (host or "").strip()
    if h.startswith("[") and h.endswith("]"):
        return f"{h}:{int(port)}"
    if ":" in h:
        return f"[{h}]:{int(port)}"
    return f"{h}:{int(port)}"


def _split_host_port(addr: str) -> tuple[str, int]:
    """Только host:port / [ipv6]:port (без URL-схемы)."""
    addr = (addr or "").strip().strip("\"'")
    if ":" in addr:
        host, port = addr.rsplit(":", 1)
        return host.strip(), int(port)
    return addr, 8443


def parse_address(addr: str) -> tuple[str, int]:
    """'host:port', '[ipv6]:port' или DSN quic://… → (host, port)."""
    addr = (addr or "").strip().strip("\"'")
    if "://" in addr:
        hp = dsn_to_host_port(addr)
        if not hp:
            raise ValueError(f"bad dsn: {addr}")
        return _split_host_port(hp)
    return _split_host_port(addr)


def dsn_to_host_port(dsn: str) -> str | None:
    """
    Из DSN вида quic://host:8443 / ssh://[::1]:822 извлечь канонический host:port.
    Без схемы — вернуть нормализованный host:port, если строка похожа на адрес.
    """
    raw = (dsn or "").strip().strip("\"'")
    if not raw:
        return None
    from urllib.parse import urlparse

    if "://" not in raw:
        try:
            host, port = _split_host_port(raw)
            return format_host_port(host, port)
        except Exception:
            return None
    u = urlparse(raw)
    host = u.hostname
    if not host:
        return None
    if u.port is not None:
        port = int(u.port)
    else:
        scheme = (u.scheme or "").lower()
        port = {
            "quic": 8443,
            "ssh": 822,
            "vnc": 5900,
            "ws": 80,
            "wss": 443,
            "http": 80,
            "https": 443,
            "wrtc": 443,
        }.get(scheme, 8443)
    return format_host_port(host, port)


def replace_dsn_endpoint(dsn: str, new_host_port: str, default_scheme: str = "quic") -> str:
    """Подменить host:port в DSN, сохранив scheme / path / query / fragment."""
    from urllib.parse import urlparse

    host, port = parse_address(new_host_port)
    netloc = format_host_port(host, port)
    raw = (dsn or "").strip()
    if not raw or "://" not in raw:
        return f"{default_scheme}://{netloc}"
    u = urlparse(raw)
    scheme = (u.scheme or default_scheme).strip() or default_scheme
    path = u.path or ""
    query = f"?{u.query}" if u.query else ""
    fragment = f"#{u.fragment}" if u.fragment else ""
    return f"{scheme}://{netloc}{path}{query}{fragment}"


def host_ports_equal(a: str | None, b: str | None) -> bool:
    """Сравнение endpoint'ов (host:port / DSN) без учёта схемы."""
    if not a or not b:
        return False
    try:
        ha, pa = parse_address(a)
        hb, pb = parse_address(b)
    except Exception:
        return False

    def _norm_host(h: str) -> str:
        h = h.strip().lower()
        if h.startswith("[") and h.endswith("]"):
            return h[1:-1]
        return h

    return _norm_host(ha) == _norm_host(hb) and int(pa) == int(pb)


def get_server_ip(host: str) -> str | None:
    """Резолв хоста в один IP (для сравнения с egress)."""
    h = (host or "").strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return socket.gethostbyname(h)
    except Exception:
        return None


def server_matching_egress(servers: list[str], egress_ip: str | None) -> str | None:
    """
    Найти entry из ``servers`` (host:port / DSN), чей хост совпадает с фактическим egress IP.

    Сначала сравнение как строки (IP в списке), иначе через ``get_server_ip``.
    Возвращает каноническую запись из списка или None.
    """
    ip = (egress_ip or "").strip()
    if not ip or not servers:
        return None
    ip_l = ip.lower()
    for raw in servers:
        entry = (raw or "").strip()
        if not entry:
            continue
        try:
            h, _p = parse_address(entry)
        except Exception:
            continue
        h_norm = h.strip()
        if h_norm.startswith("[") and h_norm.endswith("]"):
            h_norm = h_norm[1:-1]
        if h_norm.lower() == ip_l:
            return entry
        resolved = get_server_ip(h)
        if resolved and resolved.strip().lower() == ip_l:
            return entry
    return None


def next_server_round_robin(servers: list[str], current: str | None) -> str | None:
    """Следующий сервер по round-robin (следующий в списке после current)."""
    if not servers:
        return None
    for i, s in enumerate(servers):
        if host_ports_equal(s, current):
            next_i = (i + 1) % len(servers)
            return servers[next_i].strip()
    return servers[0].strip() if servers else None


def pick_failover_target(
    servers: list[str],
    current: str | None,
    egress_ip: str | None,
) -> tuple[str | None, str]:
    """
    Цель для смены endpoint: если egress IP есть в ``servers`` и это не current —
    выровнять на него (``align_egress``); иначе следующий round-robin.
    """
    match = server_matching_egress(servers, egress_ip)
    if match and not host_ports_equal(match, current):
        return match.strip(), "align_egress"
    nxt = next_server_round_robin(servers, current)
    return (nxt.strip() if nxt else None), "round_robin"


TCP_TIMEOUT = 5.0


def _ssh_banner_preview(data: bytes) -> str | None:
    if not data:
        return None
    line = data.split(b"\n", 1)[0].decode("ascii", errors="replace").strip()
    if len(line) > 120:
        line = line[:117] + "..."
    return line or None


def check_ssh_banner(
    host: str,
    port: int = 22,
    timeout: float = TCP_TIMEOUT,
    *,
    banner_preview: bool = False,
    via_iface: str | None = None,
) -> tuple[bool, str, str | None]:
    """Проверка SSH по TCP и баннеру SSH-. Возвращает (успех, сообщение, префикс баннера или None)."""
    sock = None
    try:
        sock = open_tcp_via_iface(host, port, timeout=timeout, via_iface=via_iface)
        sock.settimeout(2.0)
        data = sock.recv(100)
        sock.close()
        sock = None
        if data and b"SSH-" in data:
            prev = _ssh_banner_preview(data) if banner_preview else None
            return True, "OK", prev
        return False, "не SSH (нет баннера)", None
    except TimeoutError:
        return False, "таймаут", None
    except socket.gaierror as e:
        return False, f"DNS/адрес: {e}", None
    except OSError as e:
        return False, str(e), None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _client_toml_keys_from_text(text: str, keys: dict) -> dict:
    if keys.get("private_key") and keys.get("server_pub_key"):
        return keys
    in_keys = False
    for line in text.splitlines():
        if line.strip().startswith("[keys]"):
            in_keys = True
            continue
        if line.strip().startswith("["):
            in_keys = False
        if in_keys and "=" in line:
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip("\"'")
            if k == "private_key":
                keys["private_key"] = v
            if k == "server_pub_key":
                keys["server_pub_key"] = v
    return keys


def _iter_servers_blocks(text: str) -> list[tuple[int, int, str]]:
    """
    Список (start_line, end_line, block) для каждого [[servers]]…
    end_line — индекс первой строки после блока (следующий [[servers]] или другая секция […]).
    """
    lines = text.splitlines(keepends=True)
    starts: list[int] = []
    for i, line in enumerate(lines):
        if line.strip() == "[[servers]]":
            starts.append(i)
    if not starts:
        return []
    blocks: list[tuple[int, int, str]] = []
    for j, start in enumerate(starts):
        if j + 1 < len(starts):
            end = starts[j + 1]
        else:
            end = start + 1
            while end < len(lines):
                s = lines[end].strip()
                if s.startswith("[") and s != "[[servers]]":
                    break
                end += 1
        blocks.append((start, end, "".join(lines[start:end])))
    return blocks


def _dsn_from_servers_block(block: str) -> str | None:
    m = re.search(r'^\s*dsn\s*=\s*["\']([^"\']+)["\']', block, re.MULTILINE)
    return m.group(1).strip() if m else None


def _client_toml_has_servers_dsn(text: str) -> bool:
    """True, если есть хотя бы один [[servers]] с непустым dsn."""
    for _s, _e, block in _iter_servers_blocks(text):
        dsn = _dsn_from_servers_block(block)
        if dsn and dsn.strip():
            return True
    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        data = tomllib.loads(text)
        for item in data.get("servers") or []:
            if isinstance(item, dict) and (item.get("dsn") or "").strip():
                return True
    except Exception:
        pass
    return False


def _detect_client_dsn_scheme(text: str, default: str = "quic") -> str:
    """Угадать схему DSN по legacy [transport] mode, иначе default."""
    m = re.search(
        r'^\s*mode\s*=\s*["\'](quic|ssh|vnc|websocket|ws|wss|ahttp)["\']',
        text,
        re.MULTILINE | re.IGNORECASE,
    )
    if not m:
        return default
    mode = m.group(1).lower()
    return {
        "quic": "quic",
        "ssh": "ssh",
        "vnc": "vnc",
        "websocket": "ws",
        "ws": "ws",
        "wss": "wss",
        "ahttp": "https",
    }.get(mode, default)


def entry_dsn_scheme(entry: str, default: str = "quic") -> str:
    """Схема из quic://host:port; иначе default (обычно client_toml_dsn_scheme)."""
    raw = (entry or "").strip()
    if "://" not in raw:
        return (default or "quic").strip() or "quic"
    from urllib.parse import urlparse

    scheme = (urlparse(raw).scheme or "").strip().lower()
    return scheme or ((default or "quic").strip() or "quic")


def canonical_server_endpoint(entry: str) -> str | None:
    """Для API/сравнений: всегда host:port (DSN в switcher.toml тоже принимается)."""
    s = (entry or "").strip()
    if not s:
        return None
    try:
        h, p = parse_address(s)
        return format_host_port(h, p)
    except Exception:
        return None


def _normalize_host_port_list(entries: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in entries or []:
        hp = canonical_server_endpoint(str(raw) if raw is not None else "")
        if not hp:
            continue
        key = hp.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(hp)
    return out


def _servers_entries_with_schemes(
    entries: list[str],
    *,
    default_scheme: str = "quic",
) -> list[tuple[str, str]]:
    """Уникальные (host:port, scheme) с сохранением порядка; схема из DSN или default."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in entries or []:
        s = (raw or "").strip()
        if not s:
            continue
        hp = canonical_server_endpoint(s)
        if not hp:
            continue
        key = hp.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append((hp, entry_dsn_scheme(s, default_scheme)))
    return out


def _format_auto_servers_blocks(
    ordered: list[tuple[str, str]],
    *,
    timeout_secs: int = 10,
) -> str:
    """ordered: список (host:port, scheme)."""
    lines = [
        "",
        "# --- anet-switcher: автосозданы блоки servers для нового anet-client ---",
        "",
    ]
    for i, (hp, scheme) in enumerate(ordered):
        sch = (scheme or "quic").strip() or "quic"
        dsn = f"{sch}://{hp}"
        lines.append("[[servers]]")
        lines.append(f'name = "node-{i + 1}"')
        lines.append(f'dsn = "{dsn}"')
        lines.append(f"timeout_secs = {int(timeout_secs)}")
        lines.append("")
    return "\n".join(lines)


def analyze_client_toml_text(text: str) -> dict:
    """
    Мягкая проверка формата client.toml под anet-client ≥0.7.
    Не отвергает legacy: только флаги и warnings (обратная совместимость).
    """
    has_servers = _client_toml_has_servers_dsn(text or "")
    has_legacy = bool(re.search(r'^\s*address\s*=\s*["\'][^"\']+["\']', text or "", re.MULTILINE))
    warnings: list[str] = []
    if not has_servers:
        warnings.append(
            "нет [[servers]] с dsn — anet-client ≥0.7 требует непустой список; "
            "свитчер допишет блоки из servers (ensure / apply-client / цикл проверки)"
        )
    return {
        "has_servers_dsn": has_servers,
        "has_legacy_address": has_legacy,
        "warnings": warnings,
    }


def _insert_servers_chunk(text: str, chunk: str) -> str:
    """Вставить блоки [[servers]] перед [keys], иначе после [main], иначе в конец."""
    chunk = chunk if chunk.endswith("\n") else chunk + "\n"
    m_keys = re.search(r"^\[keys\]", text, re.MULTILINE)
    if m_keys:
        return text[: m_keys.start()] + chunk + text[m_keys.start() :]
    m_main = re.search(r"^\[main\]\s*$", text, re.MULTILINE)
    if m_main:
        # конец секции [main]: следующая строка, начинающаяся с [
        rest_start = m_main.end()
        m_next = re.search(r"^\[", text[rest_start:], re.MULTILINE)
        if m_next:
            at = rest_start + m_next.start()
            return text[:at] + chunk + text[at:]
    if text and not text.endswith("\n"):
        text += "\n"
    return text + chunk


def ensure_client_toml_servers(
    path: Path,
    servers: list[str] | None = None,
    *,
    active: str | None = None,
    dsn_scheme: str | None = None,
    timeout_secs: int = 10,
) -> dict:
    """
    Если в client.toml нет [[servers]] с dsn — дописать блоки по списку servers
    (host:port из switcher.toml). active (если задан) ставится первым.

    Не трогает уже существующие [[servers]]. Возвращает
    {ok, changed, count, error?}.
    """
    if not path.exists():
        return {"ok": False, "changed": False, "count": 0, "error": "client.toml не найден"}
    text = path.read_text(encoding="utf-8", errors="replace")
    if _client_toml_has_servers_dsn(text):
        n = sum(1 for _s, _e, b in _iter_servers_blocks(text) if _dsn_from_servers_block(b))
        return {"ok": True, "changed": False, "count": n}

    default_scheme = (dsn_scheme or "").strip() or _detect_client_dsn_scheme(text)
    pool = _servers_entries_with_schemes(list(servers or []), default_scheme=default_scheme)
    active_hp = None
    active_scheme = default_scheme
    if active and str(active).strip():
        active_raw = str(active).strip()
        active_hp = canonical_server_endpoint(active_raw)
        active_scheme = entry_dsn_scheme(active_raw, default_scheme)
    if not active_hp:
        # legacy address / первый dsn из файла
        cur, _ = read_client_toml(path)
        active_hp = cur
        active_scheme = default_scheme

    ordered: list[tuple[str, str]] = []
    if active_hp:
        ordered.append((active_hp, active_scheme))
    for hp, sch in pool:
        if not any(host_ports_equal(hp, x[0]) for x in ordered):
            ordered.append((hp, sch))
    if not ordered:
        return {
            "ok": False,
            "changed": False,
            "count": 0,
            "error": "не из чего собрать [[servers]] (пустой servers и нет address)",
        }

    chunk = _format_auto_servers_blocks(ordered, timeout_secs=timeout_secs)
    new_text = _insert_servers_chunk(text, chunk)
    path.write_text(new_text, encoding="utf-8")
    return {
        "ok": True,
        "changed": True,
        "count": len(ordered),
        "scheme": ordered[0][1],
    }


def read_client_toml(path: Path) -> tuple[str | None, dict | None]:
    """
    Читает client.toml. Возвращает (current_address host:port, keys_dict) или (None, None).

    Приоритет текущего сервера:
    1) первый блок [[servers]] → dsn (новый формат ANet);
    2) [main] address (legacy).
    API и switcher.toml по-прежнему оперируют host:port без схемы.
    """
    if not path.exists():
        return None, None
    text = path.read_text(encoding="utf-8", errors="replace")
    address = None
    keys: dict = {}

    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        data = tomllib.loads(text)
        _q = "\"'"
        servers = data.get("servers") or []
        if isinstance(servers, list) and servers:
            first = servers[0] if isinstance(servers[0], dict) else {}
            dsn = (first.get("dsn") or "").strip().strip(_q)
            if dsn:
                address = dsn_to_host_port(dsn)
        if not address:
            main = data.get("main") or {}
            raw_addr = (main.get("address") or "").strip().strip(_q)
            if raw_addr:
                address = dsn_to_host_port(raw_addr) or raw_addr
        k = data.get("keys") or {}
        keys = {
            "private_key": (k.get("private_key") or "").strip().strip(_q),
            "server_pub_key": (k.get("server_pub_key") or "").strip().strip(_q),
        }
        # per-server override на первой ноде — для handshake свитчера
        if isinstance(servers, list) and servers and isinstance(servers[0], dict):
            spk = (servers[0].get("server_pub_key") or "").strip().strip(_q)
            if spk:
                keys["server_pub_key"] = spk
    except Exception:
        pass

    if not address:
        blocks = _iter_servers_blocks(text)
        if blocks:
            dsn = _dsn_from_servers_block(blocks[0][2])
            if dsn:
                address = dsn_to_host_port(dsn)
    if not address:
        m = re.search(r'^\s*address\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
        if m:
            raw = m.group(1).strip()
            address = dsn_to_host_port(raw) or raw

    keys = _client_toml_keys_from_text(text, keys)
    return address or None, keys if (keys.get("private_key") and keys.get("server_pub_key")) else None


def set_client_toml_address(
    path: Path,
    new_address: str,
    *,
    servers_pool: list[str] | None = None,
    dsn_scheme: str | None = None,
) -> bool:
    """
    Выставить активный сервер в client.toml как host:port (как в switcher.toml / API).

    Новый формат: при наличии [[servers]] нужный endpoint ставится первым
    (reorder) либо обновляется dsn у первого блока (схема/path/query сохраняются).
    Если [[servers]] нет — при переданном servers_pool (или хотя бы new_address)
    блоки создаются автоматически через ensure_client_toml_servers.
    Legacy: подмена [main] address.
    Если есть и то и другое — обновляются оба (двойная запись на переходный период).
    """
    if not path.exists():
        return False
    new_address = (new_address or "").strip().strip("\"'")
    if not new_address:
        return False
    # нормализуем к host:port
    try:
        h, p = parse_address(new_address)
        new_address = format_host_port(h, p)
    except Exception:
        return False

    text = path.read_text(encoding="utf-8", errors="replace")
    if not _client_toml_has_servers_dsn(text):
        pool = list(servers_pool or [])
        ens = ensure_client_toml_servers(
            path,
            pool,
            active=new_address,
            dsn_scheme=dsn_scheme,
        )
        if not ens.get("ok") and not re.search(r'^\s*address\s*=\s*["\'][^"\']*["\']', text, re.MULTILINE):
            return False
        text = path.read_text(encoding="utf-8", errors="replace")

    original = text
    servers_ok = False

    blocks = _iter_servers_blocks(text)
    if blocks:
        match_i = None
        for i, (_s, _e, block) in enumerate(blocks):
            dsn = _dsn_from_servers_block(block)
            if dsn and host_ports_equal(dsn_to_host_port(dsn), new_address):
                match_i = i
                break
        lines = text.splitlines(keepends=True)
        first_start = blocks[0][0]
        last_end = blocks[-1][1]
        if match_i is not None and match_i != 0:
            order = [match_i] + [i for i in range(len(blocks)) if i != match_i]
            middle = "".join(blocks[i][2] for i in order)
            text = "".join(lines[:first_start]) + middle + "".join(lines[last_end:])
            servers_ok = True
        elif match_i == 0:
            servers_ok = True
        else:
            # целевого блока нет — правим dsn первого, сохраняя scheme
            old_dsn = _dsn_from_servers_block(blocks[0][2]) or ""
            new_dsn = replace_dsn_endpoint(old_dsn, new_address)
            new_block, n = re.subn(
                r'^(\s*dsn\s*=\s*)["\'][^"\']*["\']',
                rf'\1"{new_dsn}"',
                blocks[0][2],
                count=1,
                flags=re.MULTILINE,
            )
            if n == 0:
                # нет строки dsn — вставим после заголовка
                blines = blocks[0][2].splitlines(keepends=True)
                if blines:
                    insert = f'dsn = "{new_dsn}"\n'
                    new_block = blines[0] + insert + "".join(blines[1:])
                    n = 1
            if n:
                b0_end = blocks[0][1]
                text = "".join(lines[:first_start]) + new_block + "".join(lines[b0_end:])
                servers_ok = True

    # legacy [main] address — если ключ есть в файле
    has_legacy_address = bool(re.search(r'^\s*address\s*=\s*["\'][^"\']*["\']', text, re.MULTILINE))
    if has_legacy_address:
        new_text, n = re.subn(
            r'^(\s*address\s*=\s*)["\'][^"\']*["\']',
            f'address = "{new_address}"',
            text,
            count=1,
            flags=re.MULTILINE,
        )
        if n:
            text = new_text
            servers_ok = True

    if not blocks and not has_legacy_address:
        return False
    if blocks and not servers_ok and not has_legacy_address:
        return False
    if text == original:
        # уже нужный primary (или нечего менять) — успех без записи
        return bool(servers_ok)
    path.write_text(text, encoding="utf-8")
    return True


def normalize_client_runtime(raw: str | None) -> str:
    p = (raw or "systemd").strip().lower()
    if p not in ("systemd", "process"):
        return "systemd"
    return p


def systemctl_action(service_name: str, action: str, timeout_sec: float = 60.0) -> tuple[bool, str]:
    """Локально: systemctl start|stop|restart. Возвращает (успех, сообщение)."""
    action = (action or "").strip().lower()
    if action not in ("start", "stop", "restart"):
        return False, "action: start, stop или restart"
    svc = (service_name or "").strip()
    if not svc:
        return False, "пустое имя сервиса"
    try:
        r = subprocess.run(
            ["systemctl", action, svc],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        if r.returncode == 0:
            return True, "ok"
        return False, r.stderr or r.stdout or f"exit {r.returncode}"
    except FileNotFoundError:
        return False, "systemctl не найден"
    except subprocess.TimeoutExpired:
        return False, "таймаут"
    except Exception as e:
        return False, str(e)


def _client_pid_path(cfg: dict) -> Path:
    raw = (cfg.get("anet_client_pid_file") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path("/var/run/anet-client.pid")


def _client_binary_path(cfg: dict) -> Path:
    install_dir = Path((cfg.get("anet_client_install_dir") or "/opt/anet-client").strip()).expanduser()
    bin_name = (cfg.get("anet_client_binary_name") or "anet-client").strip() or "anet-client"
    return install_dir / bin_name


def _read_pid(pid_file: Path) -> int | None:
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        return int(raw.split()[0])
    except (OSError, ValueError):
        return None


def _pid_is_zombie(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("State:"):
                # State: Z (zombie)
                parts = line.split()
                return len(parts) >= 2 and parts[1].startswith("Z")
    except OSError:
        return False
    return False


def _reap_pid(pid: int) -> None:
    """Снять zombie, если мы родитель (Popen без wait)."""
    if pid <= 0:
        return
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    except OSError:
        pass


def _install_sigchld_reaper() -> None:
    """Авто-reap детей process-runtime (иначе zombie после kill/exit)."""
    if getattr(_install_sigchld_reaper, "_done", False):
        return

    def _handler(signum, frame):  # noqa: ARG001
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            except OSError:
                break
            if pid <= 0:
                break

    try:
        signal.signal(signal.SIGCHLD, _handler)
        _install_sigchld_reaper._done = True  # type: ignore[attr-defined]
    except (ValueError, OSError):
        # не в main thread / платформа без SIGCHLD
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _pid_is_zombie(pid):
        _reap_pid(pid)
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _pid_looks_like_client(pid: int, binary: Path) -> bool:
    """
    Перед SIGTERM/SIGKILL убедиться, что PID похож на anet-client.
    PID 1 и «чужие» процессы не трогаем. Без /proc (macOS) — только запрет PID≤1.
    """
    if pid <= 1:
        return False
    bin_name = binary.name
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        text = cmdline.replace(b"\x00", b" ").decode("utf-8", errors="ignore")
        if bin_name and bin_name in text:
            return True
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
            if bin_name and bin_name in exe:
                return True
        except OSError:
            pass
        return False
    except FileNotFoundError:
        # нет /proc — не блокируем (dev/macOS), но PID 1 уже отсеян
        return True
    except OSError:
        return False


def _matching_client_pids(binary: Path) -> list[int]:
    """Живые (не zombie) PID, похожие на anet-client — для зачистки orphan'ов."""
    out: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return out
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if _pid_is_zombie(pid):
            _reap_pid(pid)
            continue
        if _pid_looks_like_client(pid, binary):
            out.append(pid)
    return out


def process_client_action(cfg: dict, action: str, timeout_sec: float = 60.0) -> tuple[bool, str]:
    """
    Локально без systemd: управление anet-client по PID-файлу (режим Docker / client_runtime=process).
    client.toml — из cfg client_toml_path (рабочий каталог = dirname или install_dir).
    """
    action = (action or "").strip().lower()
    if action not in ("start", "stop", "restart"):
        return False, "action: start, stop или restart"
    _install_sigchld_reaper()
    binary = _client_binary_path(cfg)
    pid_file = _client_pid_path(cfg)
    client_toml = Path(cfg.get("client_toml_path") or "/opt/anet-client/client.toml").expanduser()
    workdir = client_toml.parent if client_toml.parent.is_dir() else binary.parent

    def _stop_pid(pid: int) -> tuple[bool, str]:
        if not _pid_alive(pid):
            _reap_pid(pid)
            return True, "already stopped"
        if not _pid_looks_like_client(pid, binary):
            return False, f"PID {pid} не похож на {binary.name} — сигнал не отправлен"
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            return False, f"SIGTERM: {e}"
        deadline = time.time() + min(float(timeout_sec), 60.0)
        while time.time() < deadline:
            if not _pid_alive(pid):
                _reap_pid(pid)
                return True, "ok"
            time.sleep(0.2)
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        deadline_kill = time.time() + 5.0
        while time.time() < deadline_kill:
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
        _reap_pid(pid)
        return True, "killed"

    def _stop() -> tuple[bool, str]:
        pid = _read_pid(pid_file)
        msgs: list[str] = []
        if pid is not None:
            ok, msg = _stop_pid(pid)
            msgs.append(msg)
            if not ok:
                return False, msg
        # orphan'ы без pidfile / после сбоя (типичный источник zombie + второй процесс)
        for opid in _matching_client_pids(binary):
            if pid is not None and opid == pid:
                continue
            ok, msg = _stop_pid(opid)
            msgs.append(f"orphan {opid}: {msg}")
            if not ok:
                return False, f"orphan {opid}: {msg}"
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        return True, "; ".join(msgs) if msgs else "already stopped"

    def _start() -> tuple[bool, str]:
        if not binary.is_file():
            return False, f"нет бинарника {binary}"
        pid = _read_pid(pid_file)
        if pid is not None and _pid_alive(pid) and _pid_looks_like_client(pid, binary):
            return True, "already running"
        # pidfile устарел / zombie — убрать и не оставлять orphan
        if pid is not None:
            _reap_pid(pid)
            try:
                pid_file.unlink(missing_ok=True)
            except OSError:
                pass
        leftovers = _matching_client_pids(binary)
        if leftovers:
            for opid in leftovers:
                ok, msg = _stop_pid(opid)
                if not ok:
                    return False, f"не удалось убрать orphan {opid}: {msg}"
        try:
            pid_file.parent.mkdir(parents=True, exist_ok=True)
            log_path = workdir / "anet-client.process.log"
            logf = open(log_path, "a", encoding="utf-8")  # noqa: SIM115 — живёт с процессом
            proc = subprocess.Popen(
                [str(binary)],
                cwd=str(workdir),
                stdout=logf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            pid_file.write_text(str(proc.pid) + "\n", encoding="utf-8")
            time.sleep(0.3)
            if proc.poll() is not None:
                _reap_pid(proc.pid)
                return False, f"процесс сразу вышел (code={proc.returncode}), см. {log_path}"
            return True, "ok"
        except Exception as e:
            return False, str(e)

    if action == "stop":
        return _stop()
    if action == "start":
        return _start()
    ok_s, msg_s = _stop()
    if not ok_s:
        return False, f"stop: {msg_s}"
    ok_a, msg_a = _start()
    if not ok_a:
        return False, f"start: {msg_a}"
    return True, "ok"


def client_service_action(cfg: dict, action: str, timeout_sec: float = 60.0) -> tuple[bool, str]:
    """Единая точка start|stop|restart локального anet-client (systemd или process)."""
    runtime = normalize_client_runtime(cfg.get("client_runtime"))
    if runtime == "process":
        return process_client_action(cfg, action, timeout_sec=timeout_sec)
    svc = (cfg.get("anet_service_name") or "anet-client").strip()
    return systemctl_action(svc, action, timeout_sec=timeout_sec)


def restart_anet_client(cfg_or_service: dict | str, service_name: str | None = None) -> tuple[bool, str]:
    """
    Перезапуск anet-client.
    Предпочтительно: restart_anet_client(cfg).
    Совместимость: restart_anet_client(\"anet-client\") → только systemd.
    После успеха — reapply host_on_wan (anet снова кладёт /1 в main).
    """
    if isinstance(cfg_or_service, dict):
        ok, msg = client_service_action(cfg_or_service, "restart", timeout_sec=30.0)
        if ok:
            try:
                import time as _time

                from anet_switcher.docker_lan import maybe_reapply_docker_lan_routes
                from anet_switcher.double_vpn.routing import (
                    maybe_reapply_host_on_wan,
                    maybe_reapply_wg_endpoint_routing,
                )

                # ANet /1 и сброс fwmark появляются чуть после restart — два прохода.
                for _delay in (0.0, 0.8):
                    if _delay:
                        _time.sleep(_delay)
                    maybe_reapply_docker_lan_routes(cfg_or_service)
                    maybe_reapply_wg_endpoint_routing(cfg_or_service)
                    maybe_reapply_host_on_wan(cfg_or_service)
            except Exception:
                pass
        return ok, msg
    svc = service_name or str(cfg_or_service)
    return systemctl_action(svc, "restart", timeout_sec=30.0)


def local_anet_client_install_report(cfg: dict) -> dict:
    """
    Локальная нода (свитчер): есть ли бинарник клиента, client.toml и ключи.
    Используйте GET /status → local_anet_client; при needs_local_client_setup — POST /servers/bootstrap/stack.
    """
    install_dir = Path((cfg.get("anet_client_install_dir") or "").strip() or "/opt/anet-client").expanduser()
    bin_name = (cfg.get("anet_client_binary_name") or "anet-client").strip()
    bin_path = install_dir / bin_name
    ctp = Path(cfg.get("client_toml_path") or "").expanduser()
    vf_raw = (cfg.get("anet_client_version_file") or "").strip()
    vf_path = Path(vf_raw).expanduser() if vf_raw else None
    ssh_kp = (cfg.get("ssh_key_path") or "").strip()

    binary_present = bin_path.is_file()
    binary_executable = binary_present and os.access(bin_path, os.X_OK)
    toml_present = ctp.is_file()
    addr, keys = read_client_toml(ctp) if toml_present else (None, None)
    keys_ready = bool(keys and (keys.get("private_key") or "").strip() and (keys.get("server_pub_key") or "").strip())
    version_file_present = bool(vf_path and vf_path.is_file())
    pubkey_path = None
    pubkey_present = False
    if ssh_kp:
        kp = Path(ssh_kp).expanduser()
        pub = kp.with_name(kp.name + ".pub")
        pubkey_path = str(pub)
        pubkey_present = pub.is_file()

    needs_local_client_setup = (
        not binary_executable or not toml_present or not keys_ready or (bool(vf_raw) and not version_file_present)
    )

    return {
        "client_install_dir": str(install_dir),
        "client_binary_path": str(bin_path),
        "client_binary_present": binary_present,
        "client_binary_executable": binary_executable,
        "client_toml_path": str(ctp),
        "client_toml_present": toml_present,
        "client_keys_ready": keys_ready,
        "anet_client_version_file": vf_raw or None,
        "client_version_file_present": version_file_present,
        "ssh_key_path": ssh_kp or None,
        "ssh_pubkey_path": pubkey_path,
        "ssh_pubkey_present": pubkey_present,
        "needs_local_client_setup": needs_local_client_setup,
    }
