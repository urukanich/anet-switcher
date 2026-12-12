"""Детект flap: быстрый round-trip A→B→A в switch_history."""

from __future__ import annotations

import time
from typing import Any

# Окно для пары A→B / B→A (секунды).
FLAP_WINDOW_SEC = 900


def compute_flap_report(
    switch_history: list[dict[str, Any]] | None,
    *,
    now: float | None = None,
    window_sec: float = FLAP_WINDOW_SEC,
) -> dict[str, Any]:
    """
    По хронологическому switch_history [{at, from, to}, …].

    Flap-пара: соседние A→B и B→A, оба at в пределах window_sec от now.
    """
    hist = list(switch_history or [])
    t_now = float(now if now is not None else time.time())
    window = max(0.0, float(window_sec))
    cutoff = t_now - window

    pairs: list[tuple[float, float]] = []  # (at_first, at_return)
    for i in range(len(hist) - 1):
        a = hist[i]
        b = hist[i + 1]
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        try:
            at_a = float(a.get("at") or 0)
            at_b = float(b.get("at") or 0)
        except (TypeError, ValueError):
            continue
        from_a = str(a.get("from") or "")
        to_a = str(a.get("to") or "")
        from_b = str(b.get("from") or "")
        to_b = str(b.get("to") or "")
        if not from_a or not to_a or from_a == to_a:
            continue
        if from_a == to_b and to_a == from_b and at_a >= cutoff and at_b >= cutoff:
            pairs.append((at_a, at_b))

    flap_count = len(pairs)
    last_flap_at: float | None = pairs[-1][1] if pairs else None
    return {
        "flap": flap_count > 0,
        "flap_count": flap_count,
        "last_flap_at": last_flap_at,
    }
