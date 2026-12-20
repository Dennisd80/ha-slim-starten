"""Samenvatting van de beoordeelde runs."""

from __future__ import annotations

from typing import Any

from homeassistant.util import dt as dt_util


def summary(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """Samenvatting van de beoordeelde runs (beslissing met werkelijke start)."""
    judged = [
        d
        for d in decisions
        if d.get("werkelijke_start") and d.get("verschil") is not None
    ]
    differs = 0
    for decision in judged:
        best = dt_util.parse_datetime(decision.get("beste_start") or "")
        actual = dt_util.parse_datetime(decision.get("werkelijke_start") or "")
        if (
            best
            and actual
            and abs((best - actual).total_seconds()) > 15 * 60
            and decision["verschil"] >= 0.01
        ):
            differs += 1
    total = sum(d["verschil"] for d in judged)
    return {
        "beoordeeld": len(judged),
        "ander_moment": differs,
        "totaal_verschil": round(total, 3),
        "gemiddeld_verschil": round(total / len(judged), 3) if judged else None,
        "grootste_verschil": max((d["verschil"] for d in judged), default=None),
    }
