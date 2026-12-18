"""Diagnostiek: alles wat de planner bijhoudt, om de simulatie te beoordelen."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import SlimStartenConfigEntry
from .summary import summary


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SlimStartenConfigEntry
) -> dict[str, Any]:
    runtime = entry.runtime_data
    runtime.refresh_quarters(force=True)
    appliances = {}
    for subentry_id, app in runtime.appliances.items():
        stored = runtime._app_data(app)
        profile = app.profile
        appliances[subentry_id] = {
            "naam": app.name,
            "instellingen": app.config,
            "status": app.state,
            "programma": app.program,
            "historie": app.backfill_status,
            "profiel": {
                "programma": profile.program,
                "bron": profile.source,
                "runs": profile.runs,
                "kwh": round(profile.kwh, 3),
                "kwartieren": profile.quarters,
            }
            if profile
            else None,
            "samenvatting": summary(stored.get("decisions", [])),
            "beslissingen": stored.get("decisions", []),
            "runs": stored.get("runs", []),
        }
    return {
        "instellingen": runtime.config,
        "accuwaarde": runtime.battery_value,
        "rendement": runtime.params.rte,
        "faselimiet_kw": runtime.phase_limit_kw,
        "kwartieren": [
            {
                "start": cost.start.isoformat(),
                "netprijs": cost.price,
                "effectief": cost.cost_per_kwh,
                "bron": cost.source,
            }
            for cost in runtime.quarter_costs
        ],
        "apparaten": appliances,
    }
