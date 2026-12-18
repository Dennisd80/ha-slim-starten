"""Historie inlezen met een echte recorder en de echte API-vormen."""

import inspect
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import history, statistics
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.slim_starten.const import DOMAIN, SUBENTRY_APPLIANCE


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """Recorder eerst opzetten, dan pas Home Assistant met custom integraties."""
    yield


def test_recorder_signatures_match_our_calls():
    """De backfill roept deze functies positioneel aan; dat moet passen."""
    inspect.signature(history.state_changes_during_period).bind(
        None, None, None, "sensor.x", True
    )
    inspect.signature(statistics.statistics_during_period).bind(
        None, None, None, {"sensor.x"}, "5minute", None, {"mean"}
    )


async def test_backfill_from_phase_statistics(hass: HomeAssistant) -> None:
    """Vaatwasser zonder eigen meter: run afgeleid uit fase L1."""
    now = dt_util.utcnow().replace(second=0, microsecond=0)
    start = now - timedelta(days=2)
    start = start.replace(minute=start.minute - start.minute % 5)
    end = start + timedelta(minutes=60)
    states = {
        "sensor.vaatwasser_status": [
            State(
                "sensor.vaatwasser_status",
                "delayedstart",
                last_changed=start - timedelta(hours=3),
            ),
            State("sensor.vaatwasser_status", "run", last_changed=start),
            State("sensor.vaatwasser_status", "finished", last_changed=end),
        ]
    }
    rows = []
    t0 = start.timestamp()
    for i in range(-6, 15):
        ts = t0 + i * 300
        power = 2.22 if 0 <= i < 6 else 0.02
        rows.append({"start": ts, "end": ts + 300, "mean": power})
    stats = {"sensor.power_consumed_phase_1": rows}

    hass.states.async_set(
        "sensor.power_consumed_phase_1", "0.02", {"unit_of_measurement": "kW"}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "price_entity": "sensor.prijs",
            "price_attribute": "outlook_quarters",
            "phase_power_1": "sensor.power_consumed_phase_1",
        },
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_APPLIANCE,
                title="Vaatwasser",
                unique_id=None,
                data={
                    "name": "Vaatwasser",
                    "status_entity": "sensor.vaatwasser_status",
                    "running_states": "run",
                    "armed_states": "delayedstart",
                    "phase": "1",
                    "max_delay_hours": 24,
                    "default_kwh": 1.0,
                    "default_minutes": 60,
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    with (
        patch.object(history, "state_changes_during_period", return_value=states),
        patch.object(statistics, "statistics_during_period", return_value=stats),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    app = next(iter(entry.runtime_data.appliances.values()))
    assert app.backfill_status == "klaar (1 runs)"
    runs = entry.runtime_data._app_data(app)["runs"]
    assert len(runs) == 1
    assert round(runs[0]["kwh"], 2) == 1.1  # 30 min op 2,2 kW boven de basis
    assert runs[0]["source"] == "fase"
    assert await hass.config_entries.async_unload(entry.entry_id)
