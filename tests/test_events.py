# -*- coding: utf-8 -*-
from events import configure_event_history, emit, history_max, list_events


def test_emit_fills_ring_newest_first():
    configure_event_history(100)
    emit("switch", True, {"from": "a", "to": "b"})
    emit("apply", False, {"error": "x"})
    evs = list_events()
    assert len(evs) >= 2
    assert evs[0]["kind"] == "apply"
    assert evs[0]["ok"] is False
    assert evs[1]["kind"] == "switch"
    assert evs[1]["ok"] is True
    assert "at" in evs[0]


def test_history_max_zero_disables_ring():
    configure_event_history(0)
    assert history_max() == 0
    emit("switch", True, {})
    assert list_events() == []


def test_emit_respects_cfg_history_max(base_cfg):
    base_cfg["event_history_max"] = 2
    emit("a", True, {}, cfg=base_cfg)
    emit("b", True, {}, cfg=base_cfg)
    emit("c", True, {}, cfg=base_cfg)
    kinds = [e["kind"] for e in list_events()]
    assert kinds == ["c", "b"]
