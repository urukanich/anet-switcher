"""SQLite-персист событий (D.8)."""

from __future__ import annotations

from anet_switcher.event_persist import append_event, list_persisted_events
from anet_switcher.events import emit, events_persisted, history_max, list_events


def test_append_list_survives_reopen(tmp_path):
    db = tmp_path / "events.sqlite"
    cfg = {"event_persist_path": str(db), "event_persist_max": 100}
    append_event(cfg, {"at": 1.0, "kind": "switch", "ok": True, "detail": {"from": "a", "to": "b"}})
    append_event(cfg, {"at": 2.0, "kind": "apply", "ok": False, "detail": {"error": "x"}})
    evs = list_persisted_events(cfg, limit=10)
    assert [e["kind"] for e in evs] == ["apply", "switch"]
    assert evs[0]["ok"] is False
    assert evs[1]["detail"]["to"] == "b"
    # «рестарт» — новый list без in-memory
    evs2 = list_persisted_events({"event_persist_path": str(db), "event_persist_max": 100}, limit=5)
    assert len(evs2) == 2


def test_prune_keeps_newest(tmp_path):
    db = tmp_path / "events.sqlite"
    cfg = {"event_persist_path": str(db), "event_persist_max": 2}
    for i in range(5):
        append_event(cfg, {"at": float(i), "kind": f"k{i}", "ok": True, "detail": {}})
    evs = list_persisted_events(cfg, limit=10)
    assert [e["kind"] for e in evs] == ["k4", "k3"]


def test_list_filter_kind(tmp_path):
    db = tmp_path / "events.sqlite"
    cfg = {"event_persist_path": str(db), "event_persist_max": 50}
    append_event(cfg, {"at": 1.0, "kind": "switch", "ok": True, "detail": {}})
    append_event(cfg, {"at": 2.0, "kind": "apply", "ok": True, "detail": {}})
    append_event(cfg, {"at": 3.0, "kind": "switch", "ok": False, "detail": {}})
    evs = list_persisted_events(cfg, limit=10, kind="switch")
    assert len(evs) == 2
    assert all(e["kind"] == "switch" for e in evs)


def test_emit_uses_persist_when_path_set(tmp_path, base_cfg):
    db = tmp_path / "ev.sqlite"
    base_cfg["event_persist_path"] = str(db)
    base_cfg["event_persist_max"] = 100
    emit("switch", True, {"x": 1}, cfg=base_cfg)
    emit("align_egress", True, {}, cfg=base_cfg)
    assert events_persisted(base_cfg) is True
    assert history_max(base_cfg) == 100
    kinds = [e["kind"] for e in list_events(cfg=base_cfg)]
    assert kinds == ["align_egress", "switch"]
    # ring не источник — «пустой» ring не мешает
    assert list_events(limit=1, cfg=base_cfg, kind="switch")[0]["kind"] == "switch"


def test_emit_ring_when_persist_off(base_cfg):
    base_cfg["event_persist_path"] = ""
    emit("switch", True, {}, cfg=base_cfg)
    assert events_persisted(base_cfg) is False
    assert list_events(cfg=base_cfg)[0]["kind"] == "switch"
