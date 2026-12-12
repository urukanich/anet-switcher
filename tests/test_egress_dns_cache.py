"""D.9: кэш резолва для get_egress_ip."""

from __future__ import annotations

import socket
import time

import anet_switcher.checker as ch
from anet_switcher.checker import (
    EGRESS_DNS_CACHE_TTL_SEC,
    clear_egress_dns_cache,
    get_egress_ip,
)


class _FakeResp:
    def __init__(self, text: str = "203.0.113.9"):
        self.text = text

    def raise_for_status(self):
        return None


class _FakeClient:
    last_request: dict | None = None

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, **kwargs):
        _FakeClient.last_request = {"method": "GET", "url": url, **kwargs}
        return _FakeResp()

    def request(self, method, url, **kwargs):
        _FakeClient.last_request = {"method": method, "url": url, **kwargs}
        return _FakeResp()


def setup_function():
    clear_egress_dns_cache()
    _FakeClient.last_request = None


def test_ip_literal_skips_getaddrinfo(monkeypatch):
    called = []

    def boom(*a, **k):
        called.append(1)
        raise AssertionError("getaddrinfo must not be called for IP URL")

    monkeypatch.setattr(ch.socket, "getaddrinfo", boom)
    monkeypatch.setattr(ch, "httpx", type("H", (), {"Client": _FakeClient}), raising=False)
    # httpx imported inside _http_get_text — patch module attr used after import
    import httpx

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    ok, ip = get_egress_ip("https://1.2.3.4/", timeout_sec=2)
    assert ok is True
    assert ip == "203.0.113.9"
    assert called == []
    assert _FakeClient.last_request is not None
    assert "1.2.3.4" in str(_FakeClient.last_request["url"])


def test_resolve_success_caches_and_uses_sni(monkeypatch):
    monkeypatch.setattr(
        ch.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.51.100.7", 0))],
    )
    import httpx

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    ok, ip = get_egress_ip("https://api.ipify.org", timeout_sec=2)
    assert ok is True
    assert ip == "203.0.113.9"
    req = _FakeClient.last_request
    assert req is not None
    assert "198.51.100.7" in str(req["url"])
    assert req.get("headers", {}).get("Host") == "api.ipify.org"
    assert req.get("extensions", {}).get("sni_hostname") == "api.ipify.org"
    assert ch._egress_dns_cache_get("api.ipify.org") == "198.51.100.7"


def test_dns_fail_uses_fresh_cache(monkeypatch):
    ch._egress_dns_cache_set("api.ipify.org", "198.51.100.7")

    def fail(*a, **k):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(ch.socket, "getaddrinfo", fail)
    import httpx

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    ok, ip = get_egress_ip("https://api.ipify.org", timeout_sec=2)
    assert ok is True
    assert ip == "203.0.113.9"
    assert "198.51.100.7" in str(_FakeClient.last_request["url"])


def test_dns_fail_expired_cache_returns_error(monkeypatch):
    with ch._egress_dns_lock:
        ch._egress_dns_cache["api.ipify.org"] = (
            "198.51.100.7",
            time.monotonic() - EGRESS_DNS_CACHE_TTL_SEC - 10,
        )

    def fail(*a, **k):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(ch.socket, "getaddrinfo", fail)
    import httpx

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    ok, msg = get_egress_ip("https://api.ipify.org", timeout_sec=2)
    assert ok is False
    assert "Temporary failure" in msg or "name resolution" in msg.lower() or "EAI" in msg
