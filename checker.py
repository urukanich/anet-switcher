# -*- coding: utf-8 -*-
"""
Проверки для переключения: доступность ANet (handshake), совпадение egress IP с сервером.
Обновление client.toml и перезапуск anet-client.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

NONCE_LEN = 12
UDP_TIMEOUT = 10.0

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
        from nacl.signing import SigningKey
        from nacl.encoding import RawEncoder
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


def check_anet_reachable(host: str, port: int, keys: dict) -> tuple[bool, str]:
    """Проверка доступности ANet по handshake (Phase I -> Phase II). keys: private_key, server_pub_key (base64)."""
    if ChaCha20Poly1305 is None:
        return False, "нет cryptography"

    server_pub_b64 = (keys.get("server_pub_key") or "").strip().strip('"\'')
    private_key_b64 = (keys.get("private_key") or "").strip().strip('"\'')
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
    msg_bytes = _encode_dh_client_exchange(ephem_pub, signed_dh, client_pub_bytes)
    key = _handshake_cipher_key(server_pub_bytes)
    import os
    nonce = os.urandom(NONCE_LEN)
    cipher = ChaCha20Poly1305(key)
    ciphertext = cipher.encrypt(nonce, msg_bytes, None)
    packet = nonce + ciphertext

    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(UDP_TIMEOUT)
        sock.sendto(packet, (host, port))
        data = sock.recv(65535)
    except socket.timeout:
        return False, "таймаут"
    except (socket.gaierror, OSError) as e:
        return False, str(e)
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass

    if len(data) < NONCE_LEN + 16:
        return False, "короткий ответ"
    try:
        plain = cipher.decrypt(data[:NONCE_LEN], data[NONCE_LEN:], None)
    except Exception:
        return False, "ошибка расшифровки"
    if len(plain) < 2 or plain[0] != (2 << 3) | 2:
        return False, "не DhServerExchange"
    return True, "OK"


def get_egress_ip(url: str, timeout_sec: float = 10.0) -> tuple[bool, str]:
    """Возвращает (успех, текущий внешний IP или сообщение об ошибке)."""
    try:
        import httpx
        r = httpx.get(url, timeout=timeout_sec)
        r.raise_for_status()
        return True, (r.text or "").strip()
    except Exception as e:
        return False, str(e)


def parse_address(addr: str) -> tuple[str, int]:
    """'host:port' -> (host, port)."""
    addr = addr.strip().strip('"\'')
    if ":" in addr:
        host, port = addr.rsplit(":", 1)
        return host.strip(), int(port)
    return addr, 8443


def get_server_ip(host: str) -> str | None:
    """Резолв хоста в один IP (для сравнения с egress)."""
    try:
        return socket.gethostbyname(host)
    except Exception:
        return None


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
) -> tuple[bool, str, str | None]:
    """Проверка SSH по TCP и баннеру SSH-. Возвращает (успех, сообщение, префикс баннера или None)."""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((host, port))
        sock.settimeout(2.0)
        data = sock.recv(100)
        sock.close()
        sock = None
        if data and b"SSH-" in data:
            prev = _ssh_banner_preview(data) if banner_preview else None
            return True, "OK", prev
        return False, "не SSH (нет баннера)", None
    except socket.timeout:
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


def read_client_toml(path: Path) -> tuple[str | None, dict | None]:
    """Читает client.toml. Возвращает (current_address, keys_dict) или (None, None)."""
    if not path.exists():
        return None, None
    text = path.read_text(encoding="utf-8", errors="replace")
    address = None
    keys = {}

    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        data = tomllib.loads(text.encode("utf-8"))
        main = data.get("main") or {}
        _q = "\"'"
        address = (main.get("address") or "").strip().strip(_q)
        k = (data.get("keys") or {})
        keys = {
            "private_key": (k.get("private_key") or "").strip().strip(_q),
            "server_pub_key": (k.get("server_pub_key") or "").strip().strip(_q),
        }
    except Exception:
        pass

    if not address:
        m = re.search(r'^\s*address\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
        if m:
            address = m.group(1).strip()
    if not keys.get("private_key") or not keys.get("server_pub_key"):
        in_keys = False
        for line in text.splitlines():
            if line.strip().startswith("[keys]"):
                in_keys = True
                continue
            if line.strip().startswith("["):
                in_keys = False
            if in_keys and "=" in line:
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"\'')
                if k == "private_key":
                    keys["private_key"] = v
                if k == "server_pub_key":
                    keys["server_pub_key"] = v

    return address or None, keys if (keys.get("private_key") and keys.get("server_pub_key")) else None


def set_client_toml_address(path: Path, new_address: str) -> bool:
    """Подменяет значение address в [main] в client.toml. new_address — без кавычек, кавычки допишутся."""
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    # Заменить первую строку address = "..." или address = '...'
    new_line = f'address = "{new_address}"'
    new_text, n = re.subn(
        r'^(\s*address\s*=\s*)["\'][^"\']*["\']',
        new_line,
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if n == 0:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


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


def restart_anet_client(service_name: str) -> tuple[bool, str]:
    """Перезапуск systemd-сервиса anet-client. Возвращает (успех, сообщение)."""
    return systemctl_action(service_name, "restart", timeout_sec=30.0)


def local_anet_client_install_report(cfg: dict) -> dict:
    """
    Локальная нода (свитчер): есть ли бинарник клиента, client.toml и ключи.
    Используйте GET /status → local_anet_client; при needs_local_client_setup — POST /servers/bootstrap/stack.
    """
    install_dir = Path((cfg.get("anet_client_install_dir") or "").strip() or "/opt/anet-client").expanduser()
    bin_name = (cfg.get("anet_client_binary_name") or "anet-client").strip()
    bin_path = install_dir / bin_name
    ctp = Path((cfg.get("client_toml_path") or "")).expanduser()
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
