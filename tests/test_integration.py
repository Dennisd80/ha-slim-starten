"""Opzet, subentry en een gesimuleerde run in een echte Home Assistant."""

from datetime import timedelta

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.slim_starten.const import DOMAIN, SUBENTRY_APPLIANCE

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
