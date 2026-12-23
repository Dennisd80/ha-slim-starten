"""Sensoren van Slim Starten: alleen uitlezen, niets sturen."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SlimStartenConfigEntry
from .const import DOMAIN, SIGNAL_UPDATE, STATE_ARMED, STATE_IDLE, STATE_RUNNING
from .planner import QUARTER
from .runtime import ApplianceRuntime, SlimStartenRuntime
from .summary import summary

PRICE_UNIT = "EUR/kWh"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SlimStartenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    runtime = entry.runtime_data
    # Het hoofdapparaat moet bestaan voordat de apparaten ernaar verwijzen.
    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Slim starten",
        manufacturer="Dennisd80",
        model="Planner (simulatie)",
    )
    runtime.hub_device_id = hub.id
    async_add_entities([EffectivePriceSensor(runtime)])
    for subentry_id, app in runtime.appliances.items():
        async_add_entities(
            [
                ApplianceStatusSensor(runtime, app),
                PlannedStartSensor(runtime, app),
                ExpectedCostSensor(runtime, app),
                ProfileSensor(runtime, app),
                SimulatedSavingSensor(runtime, app),
                JudgedRunsSensor(runtime, app),
                BestMomentSensor(runtime, app),
            ],
            config_subentry_id=subentry_id,
        )


class _Base(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime: SlimStartenRuntime) -> None:
        self.runtime = runtime

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_UPDATE}_{self.runtime.entry.entry_id}",
                self._handle_update,
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


class EffectivePriceSensor(_Base):
    """Effectieve prijs van een kWh extra verbruik, nu en per kwartier."""

    _attr_translation_key = "effective_price"
    _attr_native_unit_of_measurement = PRICE_UNIT
    _attr_suggested_display_precision = 3
    _unrecorded_attributes = frozenset({"kwartieren"})

    def __init__(self, runtime: SlimStartenRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_effective_price"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.entry.entry_id)},
            name="Slim starten",
            manufacturer="Dennisd80",
            model="Planner (simulatie)",
        )

    @property
    def native_value(self) -> float | None:
        current = self._current()
        if current is None or current.cost_per_kwh is None:
            return None
        return round(current.cost_per_kwh, 4)

    def _current(self):
        now = dt_util.now()
        for cost in self.runtime.quarter_costs:
            if cost.start <= now < cost.start + QUARTER:
                return cost
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        current = self._current()
        return {
            "modus": "simulatie",
            "bron_nu": current.source if current else None,
            "netprijs_nu": round(current.price, 4)
            if current and current.price
            else None,
            "accuwaarde": round(self.runtime.battery_value, 4)
            if self.runtime.battery_value is not None
            else None,
            "rendement": self.runtime.params.rte,
            "faselimiet_kw": self.runtime.phase_limit_kw,
            "kwartieren": [
                {
                    "start": cost.start.isoformat(),
                    "netprijs": round(cost.price, 4)
                    if cost.price is not None
                    else None,
                    "effectief": round(cost.cost_per_kwh, 4)
                    if cost.cost_per_kwh is not None
                    else None,
                    "bron": cost.source,
                }
                for cost in self.runtime.quarter_costs
                if cost.price is not None
            ],
        }


class _ApplianceBase(_Base):
    def __init__(self, runtime: SlimStartenRuntime, app: ApplianceRuntime, key: str):
        super().__init__(runtime)
        self.app = app
        self._attr_translation_key = key
        self._attr_unique_id = f"{app.subentry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, app.subentry_id)},
            name=f"{app.name} slim starten",
            manufacturer="Slim starten",
            model="Apparaat (simulatie)",
            via_device_id=runtime.hub_device_id,
        )

    @property
    def decision(self) -> dict[str, Any] | None:
        """De lopende beslissing, anders de laatste die niet geannuleerd is."""
        current = self.app.decision
        if current is not None and not current.get("geannuleerd"):
            return current
        decisions = self.runtime._app_data(self.app)["decisions"]
        return next((d for d in reversed(decisions) if not d.get("geannuleerd")), None)


class ApplianceStatusSensor(_ApplianceBase):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [STATE_IDLE, STATE_ARMED, STATE_RUNNING]

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "status")

    @property
    def native_value(self) -> str:
        return self.app.state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "programma": self.app.program,
            "klaargezet": self.app.armed_at.isoformat() if self.app.armed_at else None,
            "fase": self.app.phase,
            "historie": self.app.backfill_status,
            "modus": "simulatie",
        }


class PlannedStartSensor(_ApplianceBase):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "planned_start")

    @property
    def native_value(self) -> datetime | None:
        decision = self.decision
        if not decision or not decision.get("beste_start"):
            return None
        return dt_util.parse_datetime(decision["beste_start"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        decision = self.decision or {}
        return {
            "klaargezet": decision.get("klaargezet"),
            "deadline": decision.get("deadline"),
            "reden": decision.get("reden"),
            "werkelijke_start": decision.get("werkelijke_start"),
        }


class ExpectedCostSensor(_ApplianceBase):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"
    _attr_suggested_display_precision = 2
    _unrecorded_attributes = frozenset({"opties"})

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "expected_cost")

    @property
    def native_value(self) -> float | None:
        decision = self.decision
        return decision.get("beste_kosten") if decision else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        decision = self.decision or {}
        return {
            "nu_starten": decision.get("nu_kosten"),
            "werkelijk": decision.get("werkelijke_kosten"),
            "opties": decision.get("opties", []),
        }


class ProfileSensor(_ApplianceBase):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset({"kwartieren", "runs"})

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "profile")

    @property
    def native_value(self) -> float | None:
        profile = self.app.profile
        return round(profile.kwh, 3) if profile else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        profile = self.app.profile
        runs = self.runtime._app_data(self.app)["runs"]
        return {
            "programma": profile.program if profile else None,
            "bron": profile.source if profile else None,
            "aantal_runs": profile.runs if profile else 0,
            "minuten": profile.minutes if profile else None,
            "piek_kw": round(profile.peak_kw, 2) if profile else None,
            "kwartieren": profile.quarters if profile else [],
            "runs": [
                {
                    "start": r.get("start"),
                    "programma": r.get("program"),
                    "kwh": r.get("kwh"),
                    "bron": r.get("source"),
                }
                for r in runs[-10:]
            ],
        }


class SimulatedSavingSensor(_ApplianceBase):
    """Verschil tussen hoe het nu ging en wat de planner had gekozen."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"
    _attr_suggested_display_precision = 3
    _unrecorded_attributes = frozenset({"beslissingen"})

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "simulated_saving")

    @property
    def native_value(self) -> float:
        return round(self.runtime._app_data(self.app).get("total_saving", 0.0), 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        decisions = self.runtime._app_data(self.app)["decisions"]
        return {
            "beslissingen": [
                {
                    key: d.get(key)
                    for key in (
                        "klaargezet",
                        "programma",
                        "beste_start",
                        "beste_kosten",
                        "werkelijke_start",
                        "werkelijke_kosten",
                        "verschil",
                        "reden",
                    )
                }
                for d in decisions[-10:]
            ]
        }


class JudgedRunsSensor(_ApplianceBase):
    """Hoeveel runs de planner al heeft kunnen beoordelen, en met welk resultaat."""

    _attr_native_unit_of_measurement = "runs"

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "judged_runs")

    def _summary(self) -> dict[str, Any]:
        return summary(self.runtime._app_data(self.app)["decisions"])

    @property
    def native_value(self) -> int:
        return self._summary()["beoordeeld"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {k: v for k, v in self._summary().items() if k != "beoordeeld"}


class BestMomentSensor(_ApplianceBase):
    """Goedkoopste startmoment in de komende periode, ook zonder klaarzetten."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, runtime, app):
        super().__init__(runtime, app, "best_moment")

    @property
    def native_value(self) -> datetime | None:
        plan = self.app.outlook
        return plan.best.start if plan and plan.best else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        plan = self.app.outlook
        if plan is None or plan.best is None:
            return {"reden": plan.reason if plan else "apparaat staat klaar of draait"}
        saving = plan.saving
        return {
            "kosten": round(plan.best.cost, 3),
            "nu_starten": round(plan.now.cost, 3) if plan.now else None,
            "besparing_als_je_wacht": round(saving, 3) if saving is not None else None,
            "eind": plan.best.end.isoformat(),
            "deadline": plan.deadline.isoformat(),
            "reden": plan.reason,
        }
