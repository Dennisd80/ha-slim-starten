"""Opzet, subentry en een gesimuleerde run in een echte Home Assistant."""

from datetime import timedelta

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.slim_starten.const import DOMAIN, SUBENTRY_APPLIANCE
from custom_components.slim_starten.diagnostics import (
    async_get_config_entry_diagnostics,
)

PRICE = "sensor.prijs"


def _price_state(hass: HomeAssistant) -> None:
    start = dt_util.now().replace(minute=0, second=0, microsecond=0)
    prices = [35.0] * 8 + [20.0] * 8 + [35.0] * 80
    hass.states.async_set(
        PRICE,
        "33",
        {
            "unit_of_measurement": "ct/kWh",
            "outlook_quarters": {
                "start": start.isoformat(),
                "minutes": 15,
                "prices": prices,
                "energy": [p / 2 for p in prices],
            },
        },
    )


async def test_flow_creates_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "price_entity": PRICE,
            "price_attribute": "outlook_quarters",
            "fuse_amps": 25,
            "margin_pct": 10,
            "rte": 0.82,
            "reserve_soc": 20,
            "net_metering_until": "2027-01-01",
        },
    )
    assert result["type"] == "create_entry"


async def test_simulated_run(hass: HomeAssistant) -> None:
    _price_state(hass)
    hass.states.async_set("sensor.vaatwasser_status", "ready")
    hass.states.async_set("sensor.vaatwasser_programma", "eco_50")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "price_entity": PRICE,
            "price_attribute": "outlook_quarters",
            "fuse_amps": 25,
            "margin_pct": 10,
            "rte": 0.82,
            "reserve_soc": 20,
            "net_metering_until": "2027-01-01",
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
                    "program_entity": "sensor.vaatwasser_programma",
                    "phase": "none",
                    "max_delay_hours": 24,
                    "default_kwh": 1.0,
                    "default_minutes": 60,
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    status = hass.states.get("sensor.vaatwasser_slim_starten_status")
    assert status is not None and status.state == "inactief"
    best = hass.states.get("sensor.vaatwasser_slim_starten_best_moment")
    assert best is not None and best.state not in ("unknown", "unavailable")
    assert float(best.attributes["besparing_als_je_wacht"]) > 0

    hass.states.async_set("sensor.vaatwasser_status", "delayedstart")
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    app = next(iter(runtime.appliances.values()))
    assert app.state == "klaargezet"
    assert app.decision["beste_start"] is not None
    best = dt_util.parse_datetime(app.decision["beste_start"])
    assert best - dt_util.now() > timedelta(minutes=30)

    hass.states.async_set("sensor.vaatwasser_status", "run")
    await hass.async_block_till_done()
    assert app.state == "bezig"
    assert app.decision["werkelijke_kosten"] is not None
    assert app.decision["verschil"] > 0

    diag = await async_get_config_entry_diagnostics(hass, entry)
    info = next(iter(diag["apparaten"].values()))
    assert info["samenvatting"]["beoordeeld"] == 1
    assert info["samenvatting"]["ander_moment"] == 1
    assert diag["kwartieren"]

    judged = hass.states.get("sensor.vaatwasser_slim_starten_judged_runs")
    assert judged is not None and judged.state == "1"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_add_appliance_subentry(hass: HomeAssistant) -> None:
    _price_state(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"price_entity": PRICE, "price_attribute": "outlook_quarters"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_APPLIANCE), context={"source": "user"}
    )
    assert result["type"] == "form"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Wasmachine",
            "status_entity": "sensor.wasmachine_programmafase",
            "running_states": "run",
            "armed_states": "programmed",
            "phase": "1",
            "max_delay_hours": 24,
            "default_kwh": 1.0,
            "default_minutes": 120,
        },
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert hass.states.get("sensor.wasmachine_slim_starten_status") is not None


async def test_start_without_arming_uses_energy_counter(hass: HomeAssistant) -> None:
    """Miele: direct gestart op de machine, energie uit de eigen teller."""
    _price_state(hass)
    hass.states.async_set("sensor.wasmachine", "off")
    hass.states.async_set(
        "sensor.wasmachine_energieverbruik", "0.0", {"unit_of_measurement": "kWh"}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"price_entity": PRICE, "price_attribute": "outlook_quarters"},
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_APPLIANCE,
                title="Wasmachine",
                unique_id=None,
                data={
                    "name": "Wasmachine",
                    "status_entity": "sensor.wasmachine",
                    "running_states": "in_use, pause",
                    "energy_entity": "sensor.wasmachine_energieverbruik",
                    "phase": "1",
                    "max_delay_hours": 24,
                    "default_kwh": 1.0,
                    "default_minutes": 120,
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    app = next(iter(entry.runtime_data.appliances.values()))

    # "programmed" komt bij Miele vaak voor zonder was: geen klaarzetting.
    hass.states.async_set("sensor.wasmachine", "programmed")
    await hass.async_block_till_done()
    assert app.state == "inactief"

    hass.states.async_set("sensor.wasmachine", "in_use")
    await hass.async_block_till_done()
    assert app.state == "bezig"
    assert app.decision["moment"] == "gestart"
    assert app.decision["werkelijke_start"] is not None

    # Verbinding kort weg midden in de run: run loopt door.
    hass.states.async_set("sensor.wasmachine", "not_connected")
    await hass.async_block_till_done()
    assert app.state == "bezig"

    hass.states.async_set(
        "sensor.wasmachine_energieverbruik", "0.4", {"unit_of_measurement": "kWh"}
    )
    entry.runtime_data._handle_tick(dt_util.now())
    assert round(app.active.kwh, 2) == 0.4
    assert await hass.config_entries.async_unload(entry.entry_id)
