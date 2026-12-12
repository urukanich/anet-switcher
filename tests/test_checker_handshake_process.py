"""Q.1: checker handshake fail-paths, wrap/unwrap, process/pid, systemctl_action."""

from __future__ import annotations

import base64
import os
import subprocess
from unittest.mock import MagicMock

from anet_switcher.anet_ed25519_keygen import generate_client_keypair
from anet_switcher.checker import (
    NONCE_LEN,
    _handshake_cipher_key,
    _pid_is_zombie,
    _pid_looks_like_client,
    _read_pid,
    _reap_pid,
    _unwrap_handshake_datagram,
    _wrap_handshake_datagram,
    check_anet_reachable,
    process_client_action,
    systemctl_action,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def test_wrap_unwrap_handshake_datagram():
    payload = b"\x00" * NONCE_LEN + b"\x11" * 20
    wrapped = _wrap_handshake_datagram(payload)
    assert wrapped[:2] == b"\x00\x01"
    assert _unwrap_handshake_datagram(wrapped) == payload
    # без заголовка / короткий — as-is
    assert _unwrap_handshake_datagram(b"ab") == b"ab"
    assert _unwrap_handshake_datagram(payload) == payload


def test_check_anet_reachable_no_keys():
    ok, msg = check_anet_reachable("10.0.0.1", 8443, {})
    assert ok is False
    assert "ключ" in msg.lower() or "нет" in msg.lower()


def test_check_anet_reachable_bad_server_pub():
    priv, _pub, _fp = generate_client_keypair()
    ok, msg = check_anet_reachable(
        "10.0.0.1",
        8443,
        {"private_key": priv, "server_pub_key": base64.b64encode(b"short").decode()},
    )
    assert ok is False
    assert "server_pub" in msg.lower() or "неверн" in msg.lower()


def test_check_anet_reachable_timeout(monkeypatch):
    priv, _pub, _fp = generate_client_keypair()
    server_pub = X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    keys = {
        "private_key": priv,
        "server_pub_key": base64.b64encode(server_pub).decode(),
    }

    class FakeSock:
        def settimeout(self, t):
            pass

        def sendto(self, data, addr):
            pass

        def recv(self, n):
            raise TimeoutError()

        def close(self):
            pass

    monkeypatch.setattr("anet_switcher.checker.socket.socket", lambda *a, **k: FakeSock())
    ok, msg = check_anet_reachable("10.0.0.1", 8443, keys)
    assert ok is False
    assert "таймаут" in msg.lower()


def test_check_anet_reachable_happy_path(monkeypatch):
    priv, _pub, _fp = generate_client_keypair()
    server_pub = X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    keys = {
        "private_key": priv,
        "server_pub_key": base64.b64encode(server_pub).decode(),
    }
    cipher_key = _handshake_cipher_key(server_pub)
    cipher = ChaCha20Poly1305(cipher_key)
    # DhServerExchange: field 2, wire type 2 → tag 0x12
    plain = bytes([(2 << 3) | 2, 0x00])
    nonce = os.urandom(NONCE_LEN)
    ct = cipher.encrypt(nonce, plain, None)
    response = nonce + ct

    class FakeSock:
        def settimeout(self, t):
            pass

        def sendto(self, data, addr):
            self._sent = data

        def recv(self, n):
            return response

        def close(self):
            pass

    monkeypatch.setattr("anet_switcher.checker.socket.socket", lambda *a, **k: FakeSock())
    ok, msg = check_anet_reachable("10.0.0.1", 8443, keys)
    assert ok is True
    assert msg == "OK"


def test_check_anet_reachable_decrypt_fail(monkeypatch):
    priv, _pub, _fp = generate_client_keypair()
    server_pub = X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    keys = {
        "private_key": priv,
        "server_pub_key": base64.b64encode(server_pub).decode(),
    }

    class FakeSock:
        def settimeout(self, t):
            pass

        def sendto(self, data, addr):
            pass

        def recv(self, n):
            return os.urandom(NONCE_LEN + 32)

        def close(self):
            pass

    monkeypatch.setattr("anet_switcher.checker.socket.socket", lambda *a, **k: FakeSock())
    ok, msg = check_anet_reachable("10.0.0.1", 8443, keys)
    assert ok is False
    assert "расшифр" in msg.lower() or "коротк" in msg.lower() or "DhServer" in msg


def test_systemctl_action_ok_fail_timeout(monkeypatch):
    assert systemctl_action("svc", "reload")[0] is False
    assert systemctl_action("", "start")[0] is False

    def ok_run(*a, **k):
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("anet_switcher.checker.subprocess.run", ok_run)
    assert systemctl_action("anet-client", "restart") == (True, "ok")

    def fail_run(*a, **k):
        return MagicMock(returncode=1, stdout="", stderr="unit failed")

    monkeypatch.setattr("anet_switcher.checker.subprocess.run", fail_run)
    ok, msg = systemctl_action("anet-client", "start")
    assert ok is False and "unit failed" in msg

    def boom(*a, **k):
        raise FileNotFoundError()

    monkeypatch.setattr("anet_switcher.checker.subprocess.run", boom)
    assert "systemctl" in systemctl_action("anet-client", "stop")[1]

    def timed(*a, **k):
        raise subprocess.TimeoutExpired(cmd="systemctl", timeout=1)

    monkeypatch.setattr("anet_switcher.checker.subprocess.run", timed)
    assert "таймаут" in systemctl_action("anet-client", "stop")[1]


def test_read_pid_and_zombie(tmp_path, monkeypatch):
    assert _read_pid(tmp_path / "missing.pid") is None
    p = tmp_path / "c.pid"
    p.write_text("\n", encoding="utf-8")
    assert _read_pid(p) is None
    p.write_text("4242\n", encoding="utf-8")
    assert _read_pid(p) == 4242
    p.write_text("not-a-pid\n", encoding="utf-8")
    assert _read_pid(p) is None

    assert _pid_is_zombie(0) is False

    z_body = "Name:\tfoo\nState:\tZ (zombie)\n"
    r_body = "Name:\tfoo\nState:\tR (running)\n"

    def fake_read_text(self, *a, **k):
        s = str(self)
        if s.endswith("/proc/9/status"):
            return z_body
        if s.endswith("/proc/10/status"):
            return r_body
        raise OSError("nope")

    monkeypatch.setattr("anet_switcher.checker.Path.read_text", fake_read_text)
    assert _pid_is_zombie(9) is True
    assert _pid_is_zombie(10) is False
    assert _pid_is_zombie(11) is False  # OSError → False


def test_reap_pid_and_looks_like_client(tmp_path, monkeypatch):
    _reap_pid(0)

    def boom_wait(*a, **k):
        raise ChildProcessError()

    monkeypatch.setattr("anet_switcher.checker.os.waitpid", boom_wait)
    _reap_pid(123)

    binary = tmp_path / "anet-client"
    binary.write_text("x", encoding="utf-8")
    assert _pid_looks_like_client(1, binary) is False

    def fake_read_bytes(self):
        if "cmdline" in str(self):
            return b"/opt/anet-client/anet-client\x00"
        raise FileNotFoundError()

    monkeypatch.setattr("anet_switcher.checker.Path.read_bytes", fake_read_bytes)
    assert _pid_looks_like_client(42, binary) is True


def test_process_start_missing_binary(tmp_path, base_cfg, monkeypatch):
    base_cfg["client_runtime"] = "process"
    base_cfg["anet_client_install_dir"] = str(tmp_path / "empty")
    base_cfg["anet_client_binary_name"] = "anet-client"
    base_cfg["anet_client_pid_file"] = str(tmp_path / "c.pid")
    base_cfg["client_toml_path"] = str(tmp_path / "client.toml")
    (tmp_path / "client.toml").write_text('[main]\naddress = "1.1.1.1:1"\n', encoding="utf-8")
    monkeypatch.setattr("anet_switcher.checker._install_sigchld_reaper", lambda: None)
    ok, msg = process_client_action(base_cfg, "start")
    assert ok is False
    assert "бинарник" in msg.lower() or "нет" in msg.lower()


def test_process_start_rejects_bad_action(base_cfg):
    ok, msg = process_client_action(base_cfg, "reload")
    assert ok is False
