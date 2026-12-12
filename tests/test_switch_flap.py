"""D.10: детект flap A→B→A в switch_history."""

from __future__ import annotations

from anet_switcher.switch_flap import FLAP_WINDOW_SEC, compute_flap_report


def test_no_flap_empty_or_one_way():
    now = 1_000_000.0
    assert compute_flap_report([], now=now) == {
        "flap": False,
        "flap_count": 0,
        "last_flap_at": None,
    }
    hist = [
        {"at": now - 10, "from": "a:1", "to": "b:1"},
        {"at": now - 5, "from": "b:1", "to": "c:1"},
    ]
    r = compute_flap_report(hist, now=now)
    assert r["flap"] is False
    assert r["flap_count"] == 0


def test_one_round_trip_in_window():
    now = 1_000_000.0
    hist = [
        {"at": now - 60, "from": "a:1", "to": "b:1"},
        {"at": now - 30, "from": "b:1", "to": "a:1"},
    ]
    r = compute_flap_report(hist, now=now)
    assert r["flap"] is True
    assert r["flap_count"] == 1
    assert r["last_flap_at"] == now - 30


def test_expired_window_no_flap():
    now = 1_000_000.0
    hist = [
        {"at": now - FLAP_WINDOW_SEC - 120, "from": "a:1", "to": "b:1"},
        {"at": now - FLAP_WINDOW_SEC - 60, "from": "b:1", "to": "a:1"},
    ]
    r = compute_flap_report(hist, now=now)
    assert r["flap"] is False
    assert r["flap_count"] == 0
    assert r["last_flap_at"] is None


def test_multiple_pairs_count():
    now = 1_000_000.0
    hist = [
        {"at": now - 200, "from": "a:1", "to": "b:1"},
        {"at": now - 180, "from": "b:1", "to": "a:1"},
        {"at": now - 100, "from": "a:1", "to": "c:1"},
        {"at": now - 80, "from": "c:1", "to": "a:1"},
    ]
    r = compute_flap_report(hist, now=now)
    assert r["flap"] is True
    assert r["flap_count"] == 2
    assert r["last_flap_at"] == now - 80


def test_status_includes_flap(client, base_cfg, monkeypatch):
    import anet_switcher.main as main_mod

    now = 1_000_000.0
    with main_mod._state_lock:
        main_mod._state["switch_history"] = [
            {"at": now - 40, "from": "10.0.0.1:8443", "to": "10.0.0.2:8443"},
            {"at": now - 10, "from": "10.0.0.2:8443", "to": "10.0.0.1:8443"},
        ]
    monkeypatch.setattr(
        "anet_switcher.switch_flap.time.time",
        lambda: now,
    )
    monkeypatch.setattr("anet_switcher.main.load_config", lambda: dict(base_cfg))
    r = client.get("/status")
    assert r.status_code == 200
    data = r.json()
    assert data["flap"] is True
    assert data["flap_count"] == 1
    assert data["last_flap_at"] == now - 10
