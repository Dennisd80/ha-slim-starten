"""Opzet, subentry en een gesimuleerde run in een echte Home Assistant."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.slim_starten.autofill import suggest
from custom_components.slim_starten.const import DOMAIN, SUBENTRY_APPLIANCE
from custom_components.slim_starten.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.slim_starten.summary import summary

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

    registry = dr.async_get(hass)
    entities = er.async_get(hass)
    hub_entity = entities.async_get("sensor.slim_starten_effective_price")
    appliance = entities.async_get(status.entity_id)
    assert registry.async_get(appliance.device_id).via_device_id == hub_entity.device_id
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
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["step_id"] == "details"
    # Zonder status of vermogensdrempel is draaien niet te herkennen.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "X", "phase": "1"}
    )
    assert result["errors"] == {"base": "status_needed"}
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


async def test_smart_plug_detection(hass: HomeAssistant) -> None:
    """Droger op een slimme stekker: start en einde aan het vermogen herkend."""
    _price_state(hass)

    def power(watts) -> None:
        hass.states.async_set(
            "sensor.droger_power", str(watts), {"unit_of_measurement": "W"}
        )

    power(0)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"price_entity": PRICE, "price_attribute": "outlook_quarters"},
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_APPLIANCE,
                title="Droger",
                unique_id=None,
                data={
                    "name": "Droger",
                    "power_entity": "sensor.droger_power",
                    "running_above_w": 20,
                    "off_delay_minutes": 5,
                    "phase": "none",
                    "max_delay_hours": 24,
                    "default_kwh": 1.5,
                    "default_minutes": 120,
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    app = next(iter(runtime.appliances.values()))
    clock = {"t": dt_util.utcnow().timestamp()}

    def ticks(seconds: int) -> None:
        for _ in range(seconds // 30):
            clock["t"] += 30
            with patch(
                "custom_components.slim_starten.runtime.time_module.time",
                return_value=clock["t"],
            ):
                runtime._handle_tick(dt_util.now())

    ticks(60)
    # Even een piek (trommel draait los): geen run.
    power(300)
    ticks(60)
    power(0)
    ticks(60)
    assert app.state == "inactief"
    assert app.decision is None

    power(800)
    ticks(3600)
    assert app.state == "bezig"
    assert app.decision["moment"] == "gestart"
    # Verbinding weg en een korte pauze breken de run niet af.
    hass.states.async_set("sensor.droger_power", "unavailable")
    ticks(600)
    power(2)
    ticks(120)
    power(800)
    ticks(600)
    assert app.state == "bezig"
    power(2)
    ticks(360)
    assert app.state == "inactief"
    runs = runtime._app_data(app)["runs"]
    assert len(runs) == 1
    assert 0.9 < runs[0]["kwh"] < 1.1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_plug_already_running_is_partial(hass: HomeAssistant) -> None:
    """Na een herstart midden in een run: geen nieuwe beslissing, geen run."""
    _price_state(hass)
    hass.states.async_set("sensor.droger_power", "700", {"unit_of_measurement": "W"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"price_entity": PRICE, "price_attribute": "outlook_quarters"},
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_APPLIANCE,
                title="Droger",
                unique_id=None,
                data={
                    "name": "Droger",
                    "power_entity": "sensor.droger_power",
                    "running_above_w": 20,
                    "phase": "none",
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    app = next(iter(entry.runtime_data.appliances.values()))
    entry.runtime_data._handle_tick(dt_util.now())
    assert app.state == "bezig"
    assert app.decision is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_measured_neighbour_and_disturbance(hass: HomeAssistant) -> None:
    """De wasmachine met eigen meter gaat van L1 af; de airco markeert de run."""
    _price_state(hass)
    kw = {"unit_of_measurement": "kW"}
    hass.states.async_set("sensor.l1", "2.5", kw)
    hass.states.async_set("sensor.was_w", "500", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.was", "in_use")
    hass.states.async_set("sensor.vaat", "ready")
    hass.states.async_set("sensor.compressor", "0.0")
    common = {"phase": "1", "max_delay_hours": 24}
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "price_entity": PRICE,
            "price_attribute": "outlook_quarters",
            "phase_power_1": "sensor.l1",
        },
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_APPLIANCE,
                title=name,
                unique_id=None,
                data={"name": name, "status_entity": status, **common, **extra},
            )
            for name, status, extra in (
                (
                    "Was",
                    "sensor.was",
                    {"running_states": "in_use", "power_entity": "sensor.was_w"},
                ),
                (
                    "Vaat",
                    "sensor.vaat",
                    {
                        "running_states": "run",
                        "disturb_entities": ["sensor.compressor"],
                    },
                ),
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    apps = {a.name: a for a in runtime.appliances.values()}
    hass.states.async_set("sensor.vaat", "run")
    await hass.async_block_till_done()
    assert round(runtime._appliance_kw(apps["Vaat"]), 2) == 2.0
    runtime._handle_tick(dt_util.now())
    assert "disturbed" not in apps["Vaat"].active_meta
    hass.states.async_set("sensor.compressor", "34.0")
    runtime._handle_tick(dt_util.now())
    assert apps["Vaat"].active_meta["disturbed"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_autofill(hass: HomeAssistant) -> None:
    """Een stekker en een Miele-machine worden herkend."""
    source = MockConfigEntry(domain="test")
    source.add_to_hass(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    plug = devices.async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("t", "1")}, name="Droger"
    )
    entities.async_get_or_create(
        "sensor",
        "mqtt",
        "p",
        device_id=plug.id,
        suggested_object_id="droger_power",
        original_device_class="power",
    )
    found = suggest(hass, plug.id)
    assert found == {
        "name": "Droger",
        "power_entity": "sensor.droger_power",
        "running_above_w": 20,
        "off_delay_minutes": 5,
    }
    miele = devices.async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("t", "2")}, name="Wasmachine"
    )
    for key in ("status", "program_id", "energy_consumption"):
        entities.async_get_or_create(
            "sensor",
            "miele",
            key,
            device_id=miele.id,
            suggested_object_id=f"was_{key}",
            translation_key=key,
        )
    found = suggest(hass, miele.id)
    assert found["status_entity"] == "sensor.was_status"
    assert found["energy_entity"] == "sensor.was_energy_consumption"
    assert "running_above_w" not in found


async def _setup_single(hass: HomeAssistant, data: dict):
    """Eén apparaat met minimale instellingen."""
    _price_state(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"price_entity": PRICE, "price_attribute": "outlook_quarters"},
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_APPLIANCE,
                title=data["name"],
                unique_id=None,
                data={"phase": "none", "max_delay_hours": 24, **data},
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, next(iter(entry.runtime_data.appliances.values()))


async def test_cancelled_arming_is_not_reused(hass: HomeAssistant) -> None:
    """Annuleren en later direct starten: beoordeel de start zelf."""
    hass.states.async_set("sensor.vw", "ready")
    entry, app = await _setup_single(
        hass,
        {
            "name": "Vaatwasser",
            "status_entity": "sensor.vw",
            "running_states": "run",
            "armed_states": "delayedstart",
            "default_kwh": 1.0,
            "default_minutes": 60,
        },
    )
    hass.states.async_set("sensor.vw", "delayedstart")
    await hass.async_block_till_done()
    first = app.decision
    hass.states.async_set("sensor.vw", "ready")
    await hass.async_block_till_done()
    assert first["geannuleerd"]
    planned = "sensor.vaatwasser_slim_starten_planned_start_simulation"
    assert hass.states.get(planned).state == "unknown"
    # Ruim na de annulering.
    first["geannuleerd"] = (dt_util.now() - timedelta(hours=1)).isoformat()

    hass.states.async_set("sensor.vw", "run")
    await hass.async_block_till_done()
    assert app.decision is not first
    assert app.decision["moment"] == "gestart"
    assert first.get("werkelijke_start") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_flag_dropping_just_before_start(hass: HomeAssistant) -> None:
    """Een klaargezet-sensor die vlak voor de start uitgaat annuleert niets."""
    hass.states.async_set("sensor.vw", "ready")
    hass.states.async_set("binary_sensor.klaar", "off")
    entry, app = await _setup_single(
        hass,
        {
            "name": "Vaatwasser",
            "status_entity": "sensor.vw",
            "running_states": "run",
            "armed_entity": "binary_sensor.klaar",
            "armed_states": "on",
            "default_kwh": 1.0,
            "default_minutes": 60,
        },
    )
    hass.states.async_set("binary_sensor.klaar", "on")
    await hass.async_block_till_done()
    first = app.decision
    hass.states.async_set("binary_sensor.klaar", "off")
    await hass.async_block_till_done()
    hass.states.async_set("sensor.vw", "run")
    await hass.async_block_till_done()
    assert app.decision is first
    assert first["moment"] == "klaargezet"
    assert "geannuleerd" not in first
    assert await hass.config_entries.async_unload(entry.entry_id)


async def _run_plug(hass: HomeAssistant, pattern: list[tuple[int, int]]):
    """Speel vermogens af als (watt, aantal metingen van 30 s)."""
    hass.states.async_set("sensor.stekker", "0", {"unit_of_measurement": "W"})
    entry, app = await _setup_single(
        hass,
        {
            "name": "Droger",
            "power_entity": "sensor.stekker",
            "running_above_w": 20,
            "off_delay_minutes": 5,
            "default_kwh": 1.5,
            "default_minutes": 120,
        },
    )
    clock = dt_util.utcnow().timestamp()
    states = []
    for watts, count in pattern:
        hass.states.async_set(
            "sensor.stekker", str(watts), {"unit_of_measurement": "W"}
        )
        for _ in range(count):
            clock += 30
            with patch(
                "custom_components.slim_starten.runtime.time_module.time",
                return_value=clock,
            ):
                entry.runtime_data._handle_tick(dt_util.now())
            states.append(app.state)
    return entry, app, states


async def test_anti_crease_does_not_keep_run_open(hass: HomeAssistant) -> None:
    """Elke 4 minuten 30 s draaien na afloop hoort niet bij de run."""
    crease = [(1, 7), (150, 1)] * 15
    entry, app, _ = await _run_plug(hass, [(0, 2), (700, 120), *crease])
    assert app.state == "inactief"
    runs = entry.runtime_data._app_data(app)["runs"]
    assert len(runs) == 1
    assert len(runs[0]["quarters"]) == 5  # 60 min plus de afsluittijd
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_tumbling_in_short_bursts_keeps_running(hass: HomeAssistant) -> None:
    """Een trommel die 30 s draait en 30 s stilstaat is nog bezig."""
    tumble = [(5, 1), (200, 1)] * 30
    entry, app, states = await _run_plug(hass, [(0, 2), (700, 30), *tumble])
    assert states[-1] == "bezig"
    assert not entry.runtime_data._app_data(app)["runs"]
    assert await hass.config_entries.async_unload(entry.entry_id)


DISHWASHER = {
    "name": "Vaatwasser",
    "status_entity": "sensor.vw",
    "running_states": "run",
    "armed_states": "delayedstart",
    "default_kwh": 1.0,
    "default_minutes": 60,
}


async def _restart(hass: HomeAssistant, entry, sensor_at_load: str | None):
    """Herstart: de statussensor komt pas na de integratie beschikbaar."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    if sensor_at_load is None:
        hass.states.async_remove("sensor.vw")
    else:
        hass.states.async_set("sensor.vw", sensor_at_load)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return next(iter(entry.runtime_data.appliances.values()))


def _set_at(hass: HomeAssistant, state: str, timestamp: float) -> None:
    """Zet de status van de vaatwasser op een gekozen moment."""
    with patch(
        "custom_components.slim_starten.runtime.time_module.time",
        return_value=timestamp,
    ):
        hass.states.async_set("sensor.vw", state)


@pytest.mark.parametrize("sensor_at_load", [None, "unavailable"])
async def test_restart_keeps_arming_when_sensor_loads_late(
    hass: HomeAssistant, sensor_at_load: str | None
) -> None:
    hass.states.async_set("sensor.vw", "ready")
    entry, app = await _setup_single(hass, DISHWASHER)
    hass.states.async_set("sensor.vw", "delayedstart")
    await hass.async_block_till_done()
    armed_at = app.decision["klaargezet"]

    app = await _restart(hass, entry, sensor_at_load)
    assert app.state == "inactief"
    hass.states.async_set("sensor.vw", "delayedstart")
    await hass.async_block_till_done()

    assert app.state == "klaargezet"
    assert app.decision["klaargezet"] == armed_at
    assert len(entry.runtime_data._app_data(app)["decisions"]) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_late_sensor_already_running_is_partial(hass: HomeAssistant) -> None:
    """Al bezig als de sensor verschijnt: niet te meten, dus niet leren."""
    hass.states.async_set("sensor.vw", "ready")
    entry, app = await _setup_single(hass, DISHWASHER)
    app = await _restart(hass, entry, None)
    hass.states.async_set("sensor.vw", "run")
    await hass.async_block_till_done()
    assert app.state == "bezig"
    assert app.decision is None
    hass.states.async_set("sensor.vw", "ready")
    await hass.async_block_till_done()
    assert not entry.runtime_data._app_data(app)["runs"]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("minutes", "judged"), [(3, 0), (60, 1)])
async def test_only_real_runs_are_judged(
    hass: HomeAssistant, minutes: int, judged: int
) -> None:
    hass.states.async_set("sensor.vw", "ready")
    entry, app = await _setup_single(hass, DISHWASHER)
    hass.states.async_set("sensor.vw", "delayedstart")
    await hass.async_block_till_done()
    start = dt_util.utcnow().timestamp()
    _set_at(hass, "run", start)
    await hass.async_block_till_done()
    with patch(
        "custom_components.slim_starten.runtime.time_module.time",
        return_value=start + minutes * 60,
    ):
        hass.states.async_set("sensor.vw", "ready")
        await hass.async_block_till_done()

    stored = entry.runtime_data._app_data(app)
    assert summary(stored["decisions"])["beoordeeld"] == judged
    assert len(stored["decisions"]) == judged
    if not judged:
        assert stored["total_saving"] == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_short_plug_run_is_not_judged(hass: HomeAssistant) -> None:
    """Antikreuk die even als start telt, mag de teller niet ophogen."""
    entry, app, states = await _run_plug(hass, [(0, 2), (130, 6), (1, 20)])
    assert "bezig" in states
    assert app.state == "inactief"
    stored = entry.runtime_data._app_data(app)
    assert not stored["decisions"]
    assert not stored["runs"]
    assert stored["total_saving"] == 0
    assert await hass.config_entries.async_unload(entry.entry_id)
