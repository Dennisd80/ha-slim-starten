"""Runtime van Slim Starten: runs vastleggen, profielen leren en simuleren.

Deze versie leest alleen. Er wordt nergens een service aangeroepen, niets
geschakeld en geen melding verstuurd: de planner rekent uit wat hij zou doen en
legt dat vast naast wat er werkelijk gebeurde.
"""

from __future__ import annotations

import logging
import time as time_module
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    BACKFILL_DAYS,
    BASELINE_WINDOW_SECONDS,
    CONF_ARMED_ENTITY,
    CONF_ARMED_STATES,
    CONF_DEFAULT_KWH,
    CONF_DEFAULT_MINUTES,
    CONF_DISTURB_ENTITIES,
    CONF_ENERGY_ENTITY,
    CONF_FINISH_BEFORE,
    CONF_FUSE_AMPS,
    CONF_MARGIN_PCT,
    CONF_MAX_DELAY_HOURS,
    CONF_NAME,
    CONF_NET_METERING_UNTIL,
    CONF_OFF_DELAY_MINUTES,
    CONF_PHASE,
    CONF_PHASE_1,
    CONF_PHASE_2,
    CONF_PHASE_3,
    CONF_POWER_ENTITY,
    CONF_PRICE_ATTRIBUTE,
    CONF_PRICE_ENTITY,
    CONF_PROGRAM_ENTITY,
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_RESERVE_SOC,
    CONF_RTE,
    CONF_RUNNING_ABOVE_W,
    CONF_RUNNING_STATES,
    CONF_STATUS_ENTITY,
    CONF_TIMELINE_ENTITY,
    DEFAULT_KWH,
    DEFAULT_MAX_DELAY_HOURS,
    DEFAULT_MINUTES,
    DEFAULT_NET_METERING_UNTIL,
    DEFAULT_OFF_DELAY_MINUTES,
    DEFAULT_PRICE_ATTRIBUTE,
    DEFAULT_RESERVE_SOC,
    DEFAULT_RTE,
    HORIZON_QUARTERS,
    MAX_DECISIONS,
    MAX_RUNS,
    MIN_RUN_KWH,
    MIN_RUN_SECONDS,
    PHASE_NONE,
    RESUME_BUSY_SHARE,
    RESUME_HOLD_SECONDS,
    SAMPLE_SECONDS,
    SIGNAL_UPDATE,
    START_HOLD_SECONDS,
    STATE_ARMED,
    STATE_IDLE,
    STATE_RUNNING,
    STORAGE_KEY,
    STORAGE_VERSION,
    SUBENTRY_APPLIANCE,
)
from .planner import (
    CostParams,
    Plan,
    Quarter,
    QuarterCost,
    battery_value,
    deadline_for,
    evaluate_start,
    plan_run,
    quarter_costs,
)
from .profiles import (
    SOURCE_MEASURED,
    SOURCE_PHASE,
    Profile,
    RunAccumulator,
    build_profile,
    percentile,
    plausible,
)
from .sources import (
    house_profile,
    merge_quarters,
    parse_price_quarters,
    parse_timeline,
    solar_quarters_from_wh_hours,
)

_LOGGER = logging.getLogger(__name__)

# Geen echte statuswissel: verbinding weg of onbekend.
IGNORED_STATES = (STATE_UNAVAILABLE, STATE_UNKNOWN, "not_connected")
PHASE_KEYS = {"1": CONF_PHASE_1, "2": CONF_PHASE_2, "3": CONF_PHASE_3}
# Statussen waarin een storend apparaat stroom gebruikt; getallen: boven nul.
ACTIVE_STATES = {"on", "run", "running", "in_use", "heating", "cooling"}
HOUSE_PROFILE_ENTITY = "sensor.omnibattery_expected_home_consumption_profile"
# Een aparte klaargezet-sensor kan vlak voor de start al uit gaan.
CANCEL_GRACE = timedelta(minutes=2)


def split_states(value: str | None) -> set[str]:
    return {part.strip() for part in (value or "").split(",") if part.strip()}


def parse_time(value: Any) -> time | None:
    if not value:
        return None
    try:
        return time.fromisoformat(str(value))
    except ValueError:
        return None


def _cancelled_before(decision: dict[str, Any], moment: datetime) -> bool:
    cancelled = dt_util.parse_datetime(decision.get("geannuleerd") or "")
    return cancelled is not None and cancelled < moment


def power_kw(state_value: str | None, unit: str | None) -> float | None:
    """Vermogen in kW uit een sensorwaarde in W of kW."""
    try:
        value = float(state_value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if (unit or "").lower() == "w":
        return value / 1000
    if (unit or "").lower() == "mw":
        return value * 1000
    return value


@dataclass
class ApplianceRuntime:
    """Toestand van één apparaat."""

    subentry_id: str
    config: dict[str, Any]
    state: str = STATE_IDLE
    program: str | None = None
    armed_at: datetime | None = None
    active: RunAccumulator | None = None
    active_meta: dict[str, Any] = field(default_factory=dict)
    decision: dict[str, Any] | None = None
    profile: Profile | None = None
    backfill_status: str = "wacht"
    outlook: Plan | None = None
    # Statusentiteiten waarvan al een echte waarde gelezen is.
    seen_entities: set[str] = field(default_factory=set)
    # Alleen bij herkennen op vermogen.
    pending: RunAccumulator | None = None
    seen_idle: bool = False
    below_since: float | None = None
    above_since: float | None = None
    window_samples: int = 0
    window_busy: int = 0

    @property
    def name(self) -> str:
        return self.config.get(CONF_NAME, "Apparaat")

    @property
    def watched_entities(self) -> list[str]:
        """Status- en klaargezet-entiteit, zonder dubbele."""
        status = self.config.get(CONF_STATUS_ENTITY)
        armed = self.config.get(CONF_ARMED_ENTITY)
        return list(dict.fromkeys(e for e in (status, armed) if e))

    @property
    def phase(self) -> str:
        return str(self.config.get(CONF_PHASE) or PHASE_NONE)

    @property
    def running_above_kw(self) -> float | None:
        """Drempel als draaien herkend wordt aan het vermogen, anders None."""
        watts = self.config.get(CONF_RUNNING_ABOVE_W)
        if not watts or not self.config.get(CONF_POWER_ENTITY):
            return None
        return float(watts) / 1000


class SlimStartenRuntime:
    """Alles wat de integratie bijhoudt, voor alle apparaten samen."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.config: dict[str, Any] = {**entry.data, **entry.options}
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.data: dict[str, Any] = {"appliances": {}}
        self.appliances: dict[str, ApplianceRuntime] = {}
        self._phase_buffers: dict[str, deque[tuple[float, float]]] = {
            key: deque() for key in PHASE_KEYS
        }
        self._unsubs: list = []
        self._quarters: list[Quarter] = []
        self._quarters_at: float = 0.0
        self.quarter_costs: list[QuarterCost] = []
        self._solar: dict[datetime, float] = {}
        self._outlook_at: float = 0.0
        self.battery_value: float | None = None
        self.hub_device_id: str | None = None

    # ------------------------------------------------------------------ setup

    async def async_setup(self) -> None:
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self.data = stored
        self.data.setdefault("appliances", {})
        for stored_app in self.data["appliances"].values():
            stored_app["runs"] = [r for r in stored_app.get("runs", []) if plausible(r)]
        for subentry in self.entry.subentries.values():
            if subentry.subentry_type == SUBENTRY_APPLIANCE:
                self._add_appliance(subentry)

        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._handle_tick, timedelta(seconds=SAMPLE_SECONDS)
            )
        )
        await self._async_refresh_solar()
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._async_refresh_solar, timedelta(minutes=15)
            )
        )
        self.refresh_quarters(force=True)
        for app in self.appliances.values():
            self._sync_initial_state(app)
            if not self._app_data(app).get("backfilled"):
                self.entry.async_create_background_task(
                    self.hass,
                    self._async_backfill(app),
                    f"slim_starten backfill {app.name}",
                )
            else:
                app.backfill_status = "klaar"
        # Pas na de beginstand luisteren, zonder await ertussen.
        tracked = {
            entity
            for app in self.appliances.values()
            for entity in app.watched_entities
        }
        if tracked:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, sorted(tracked), self._handle_state_event
                )
            )
        self._refresh_outlook()

    async def async_unload(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self._store.async_save(self.data)

    def _add_appliance(self, subentry: ConfigSubentry) -> None:
        app = ApplianceRuntime(subentry.subentry_id, dict(subentry.data))
        self.appliances[subentry.subentry_id] = app
        self._refresh_profile(app)

    def _app_data(self, app: ApplianceRuntime) -> dict[str, Any]:
        return self.data["appliances"].setdefault(
            app.subentry_id,
            {"runs": [], "decisions": [], "backfilled": False, "total_saving": 0.0},
        )

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self.data, 30)

    def _notify(self) -> None:
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{self.entry.entry_id}")

    # ------------------------------------------------------------- settings

    @property
    def params(self) -> CostParams:
        return CostParams(
            rte=float(self.config.get(CONF_RTE, DEFAULT_RTE)),
            battery_reserve_soc=float(
                self.config.get(CONF_RESERVE_SOC, DEFAULT_RESERVE_SOC)
            ),
        )

    @property
    def net_metering_until(self) -> date:
        try:
            return date.fromisoformat(
                str(
                    self.config.get(CONF_NET_METERING_UNTIL, DEFAULT_NET_METERING_UNTIL)
                )
            )
        except ValueError:
            return date(2027, 1, 1)

    @property
    def phase_limit_kw(self) -> float:
        amps = float(self.config.get(CONF_FUSE_AMPS, 25))
        margin = float(self.config.get(CONF_MARGIN_PCT, 10)) / 100
        return round(amps * (1 - margin) * 230 / 1000, 2)

    # ------------------------------------------------------------- quarters

    def refresh_quarters(self, force: bool = False) -> list[Quarter]:
        """Bouw de kwartieren opnieuw op uit prijs- en planbron (max. elke 5 min)."""
        now_ts = time_module.monotonic()
        if not force and self._quarters and now_ts - self._quarters_at < 300:
            return self._quarters
        parse = dt_util.parse_datetime
        prices: dict = {}
        price_entity = self.config.get(CONF_PRICE_ENTITY)
        if price_entity and (state := self.hass.states.get(price_entity)):
            attribute = state.attributes.get(
                self.config.get(CONF_PRICE_ATTRIBUTE) or DEFAULT_PRICE_ATTRIBUTE
            )
            prices = parse_price_quarters(
                attribute, state.attributes.get("unit_of_measurement"), parse
            )
        timeline: dict = {}
        timeline_entity = self.config.get(CONF_TIMELINE_ENTITY)
        if timeline_entity and (state := self.hass.states.get(timeline_entity)):
            timeline = parse_timeline(dict(state.attributes), parse)
        fallback = None
        if state := self.hass.states.get(HOUSE_PROFILE_ENTITY):
            fallback = house_profile(dict(state.attributes))
        self._quarters = merge_quarters(
            prices,
            timeline,
            from_time=dt_util.now(),
            count=HORIZON_QUARTERS,
            net_metering_until=self.net_metering_until,
            house_fallback=fallback,
            solar_fallback=self._solar or None,
        )
        self._quarters_at = now_ts
        self.quarter_costs = quarter_costs(self._quarters, self.params)
        self.battery_value = battery_value(self._quarters, self.params)
        return self._quarters

    async def _async_refresh_solar(self, _now: datetime | None = None) -> None:
        """Zonverwachting per kwartier uit alle Forecast.Solar-vlakken."""
        try:
            from homeassistant.components.forecast_solar.energy import (
                async_get_solar_forecast,
            )
        except ImportError:
            return
        combined: dict[datetime, float] = {}
        for entry in self.hass.config_entries.async_entries("forecast_solar"):
            try:
                forecast = await async_get_solar_forecast(self.hass, entry.entry_id)
            except Exception:  # noqa: BLE001 - een ontbrekende verwachting is geen fout
                continue
            if not forecast:
                continue
            for start, kwh in solar_quarters_from_wh_hours(
                forecast.get("wh_hours", {}), dt_util.parse_datetime
            ).items():
                combined[start] = combined.get(start, 0.0) + kwh
        self._solar = combined
        self._quarters_at = 0.0

    # ------------------------------------------------------------- sampling

    def _phase_kw(self, phase: str) -> float | None:
        entity = self.config.get(PHASE_KEYS.get(phase, ""))
        if not entity or not (state := self.hass.states.get(entity)):
            return None
        return power_kw(state.state, state.attributes.get("unit_of_measurement"))

    def _appliance_kw(self, app: ApplianceRuntime) -> float | None:
        """Vermogen van het apparaat zelf, gemeten of afgeleid uit de fase."""
        entity = app.config.get(CONF_POWER_ENTITY)
        if entity:
            state = self.hass.states.get(entity)
            if state is None:
                return None
            return power_kw(state.state, state.attributes.get("unit_of_measurement"))
        if app.phase == PHASE_NONE:
            return None
        phase_kw = self._phase_kw(app.phase)
        if phase_kw is None:
            return None
        baseline = app.active_meta.get("baseline_kw", 0.0)
        return max(phase_kw - baseline - self._measured_kw(app.phase), 0.0)

    def _measured_kw(self, phase: str) -> float:
        """Vermogen van de apparaten op deze fase met een eigen meter."""
        return sum(
            self._appliance_kw(app) or 0.0
            for app in self.appliances.values()
            if app.phase == phase and app.config.get(CONF_POWER_ENTITY)
        )

    def _disturbed(self, app: ApplianceRuntime) -> bool:
        """Draait er een ongemeten apparaat mee op dezelfde fase?"""
        for entity in app.config.get(CONF_DISTURB_ENTITIES) or []:
            state = self.hass.states.get(entity)
            if state is None or state.state in IGNORED_STATES:
                continue
            if state.state in ACTIVE_STATES:
                return True
            try:
                if float(state.state) > 0:
                    return True
            except ValueError:
                continue
        return False

    def _track_power_state(self, app: ApplianceRuntime, now_ts: float) -> None:
        """Herken start en einde aan het vermogen (slimme stekker)."""
        threshold = app.running_above_kw
        if threshold is None or (value := self._appliance_kw(app)) is None:
            return
        if value > threshold:
            if app.state == STATE_RUNNING:
                if app.below_since is None:
                    return
                # Na een stille periode betekent één stootje nog niet "draait
                # weer": dat moet aanhouden, of vaak genoeg terugkomen.
                app.window_samples += 1
                app.window_busy += 1
                if app.above_since is None:
                    app.above_since = now_ts
                if now_ts - app.above_since >= RESUME_HOLD_SECONDS:
                    app.below_since = app.above_since = None
                else:
                    self._finish_if_quiet(app, now_ts)
                return
            if not app.seen_idle:
                # Draaide al voor we meekeken: niet volledig te meten.
                app.state = STATE_RUNNING
                app.active_meta = {"partial": True}
                return
            if app.pending is None:
                app.pending = RunAccumulator(now_ts)
                return
            app.pending.add(now_ts, value)
            if now_ts - app.pending.start_ts >= START_HOLD_SECONDS:
                pending, app.pending = app.pending, None
                self._start_run(app, pending)
            return
        app.seen_idle = True
        app.pending = None
        app.above_since = None
        if app.state != STATE_RUNNING:
            return
        if app.below_since is None:
            app.below_since = now_ts
            app.window_samples = app.window_busy = 0
        app.window_samples += 1
        self._finish_if_quiet(app, now_ts)

    def _finish_if_quiet(self, app: ApplianceRuntime, now_ts: float) -> None:
        """Rond de run af als het lang genoeg (vrijwel) stil is.

        Antikreuk draait zelden (ruim onder een derde van de tijd) en houdt de
        run niet open; een trommel die met korte stoten wast wel.
        """
        assert app.below_since is not None
        delay = float(
            app.config.get(CONF_OFF_DELAY_MINUTES) or DEFAULT_OFF_DELAY_MINUTES
        )
        if now_ts - app.below_since < delay * 60:
            return
        busy = app.window_busy >= app.window_samples * RESUME_BUSY_SHARE
        app.below_since = app.above_since = None
        if not busy:
            self._finish_run(app)

    def _energy_kwh(self, app: ApplianceRuntime) -> float | None:
        """Stand van de energieteller van het apparaat (kWh), bijv. Miele."""
        entity = app.config.get(CONF_ENERGY_ENTITY)
        if not entity or not (state := self.hass.states.get(entity)):
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        if (state.attributes.get("unit_of_measurement") or "").lower() == "wh":
            value /= 1000
        return value

    @callback
    def _handle_tick(self, _now: datetime) -> None:
        now_ts = time_module.time()
        for phase, buffer in self._phase_buffers.items():
            value = self._phase_kw(phase)
            if value is not None:
                buffer.append((now_ts, max(value - self._measured_kw(phase), 0.0)))
            while buffer and buffer[0][0] < now_ts - BASELINE_WINDOW_SECONDS:
                buffer.popleft()
        for app in self.appliances.values():
            self._track_power_state(app, now_ts)
            if app.active is None:
                continue
            if self._disturbed(app):
                app.active_meta["disturbed"] = True
            if app.config.get(CONF_ENERGY_ENTITY):
                total = self._energy_kwh(app)
                last = app.active_meta.get("energy_kwh")
                if total is not None:
                    if last is not None and total >= last:
                        app.active.add_energy(now_ts, total - last)
                    app.active_meta["energy_kwh"] = total
                continue
            value = self._appliance_kw(app)
            if value is not None:
                app.active.add(now_ts, value)
        self.refresh_quarters()
        if now_ts - self._outlook_at >= 300:
            self._outlook_at = now_ts
            self._refresh_outlook()
        self._notify()

    def _refresh_outlook(self) -> None:
        """Beste moment voor elk apparaat dat nu niet klaarstaat of draait."""
        now = dt_util.now()
        for app in self.appliances.values():
            app.outlook = (
                self.plan_for(app, now, force=False)
                if app.state == STATE_IDLE
                else None
            )

    # ------------------------------------------------------------- states

    def _sync_initial_state(self, app: ApplianceRuntime) -> None:
        for entity_id in app.watched_entities:
            self._sync_entity(app, entity_id)

    def _sync_entity(self, app: ApplianceRuntime, entity_id: str) -> None:
        """Neem de stand over van een entiteit die voor het eerst leesbaar is.

        Na een herstart laden andere integraties soms later dan deze. Wat een
        sensor dan als eerste meldt is geen wisseling maar de stand van zaken.
        """
        state = self.hass.states.get(entity_id)
        if state is None or state.state in IGNORED_STATES:
            return
        app.seen_entities.add(entity_id)
        status_entity = app.config.get(CONF_STATUS_ENTITY)
        armed_entity = app.config.get(CONF_ARMED_ENTITY) or status_entity
        if (
            entity_id == status_entity
            and app.running_above_kw is None
            and state.state in split_states(app.config.get(CONF_RUNNING_STATES))
        ):
            # De lopende run is niet volledig te meten.
            app.state = STATE_RUNNING
            app.active_meta = {"partial": True}
            return
        if (
            entity_id == armed_entity
            and app.state == STATE_IDLE
            and state.state in split_states(app.config.get(CONF_ARMED_STATES))
        ):
            self._resume_or_arm(app)

    def _resume_or_arm(self, app: ApplianceRuntime) -> None:
        """Na een herstart: dezelfde klaarzetting, geen nieuwe beslissing."""
        decisions = self._app_data(app)["decisions"]
        last = decisions[-1] if decisions else None
        if (
            last
            and last.get("werkelijke_start") is None
            and not last.get("geannuleerd")
        ):
            deadline = dt_util.parse_datetime(last.get("deadline") or "")
            if deadline is None or dt_util.now() <= deadline:
                app.state = STATE_ARMED
                app.decision = last
                app.program = last.get("programma")
                app.armed_at = dt_util.parse_datetime(last.get("klaargezet") or "")
                return
        self._arm(app)

    @callback
    def _handle_state_event(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new_state = event.data["new_state"]
        if new_state is None or new_state.state in IGNORED_STATES:
            return
        for app in self.appliances.values():
            if entity_id in app.watched_entities and entity_id not in app.seen_entities:
                self._sync_entity(app, entity_id)
                continue
            running_states = split_states(app.config.get(CONF_RUNNING_STATES))
            armed_states = split_states(app.config.get(CONF_ARMED_STATES))
            status_entity = app.config.get(CONF_STATUS_ENTITY)
            armed_entity = app.config.get(CONF_ARMED_ENTITY) or status_entity
            if entity_id == status_entity and app.running_above_kw is None:
                if new_state.state in running_states and app.state != STATE_RUNNING:
                    self._start_run(app)
                elif (
                    new_state.state not in running_states and app.state == STATE_RUNNING
                ):
                    self._finish_run(app)
            if entity_id == armed_entity and app.state != STATE_RUNNING:
                if new_state.state in armed_states and app.state != STATE_ARMED:
                    self._arm(app)
                elif new_state.state not in armed_states and app.state == STATE_ARMED:
                    self._cancel_arming(app)
        self._notify()

    def _cancel_arming(self, app: ApplianceRuntime) -> None:
        """Niet meer klaargezet en niet gestart: deze beslissing vervalt."""
        app.state = STATE_IDLE
        app.armed_at = None
        app.program = None
        if app.decision and app.decision.get("werkelijke_start") is None:
            app.decision["geannuleerd"] = dt_util.now().isoformat()
            self._save()

    def _current_program(self, app: ApplianceRuntime) -> str | None:
        entity = app.config.get(CONF_PROGRAM_ENTITY)
        if not entity or not (state := self.hass.states.get(entity)):
            return None
        if state.state in (*IGNORED_STATES, ""):
            return None
        return state.state

    def _refresh_profile(self, app: ApplianceRuntime) -> None:
        app.profile = build_profile(
            self._app_data(app)["runs"],
            app.program,
            float(app.config.get(CONF_DEFAULT_KWH, DEFAULT_KWH)),
            int(app.config.get(CONF_DEFAULT_MINUTES, DEFAULT_MINUTES)),
        )

    def plan_for(
        self, app: ApplianceRuntime, now: datetime | None = None, force: bool = True
    ) -> Plan:
        """Wat de planner zou doen als dit apparaat nu klaargezet wordt."""
        now = now or dt_util.now()
        self._refresh_profile(app)
        quarters = self.refresh_quarters(force=force)
        quiet = None
        begin = parse_time(app.config.get(CONF_QUIET_START))
        end = parse_time(app.config.get(CONF_QUIET_END))
        if begin and end:
            quiet = (begin, end)
        assert app.profile is not None
        deadline = deadline_for(
            now,
            timedelta(
                hours=float(
                    app.config.get(CONF_MAX_DELAY_HOURS, DEFAULT_MAX_DELAY_HOURS)
                )
            ),
            parse_time(app.config.get(CONF_FINISH_BEFORE)),
            # Een kwartier extra: starten kan pas op het volgende kwartier.
            timedelta(minutes=app.profile.minutes + 15),
        )
        return plan_run(
            now, app.profile.quarters, quarters, self.params, deadline, quiet
        )

    def _arm(self, app: ApplianceRuntime) -> None:
        now = dt_util.now()
        app.state = STATE_ARMED
        app.armed_at = now
        app.program = self._current_program(app)
        self._make_decision(app, now, "klaargezet")

    def _make_decision(self, app: ApplianceRuntime, now: datetime, moment: str) -> None:
        """Leg vast wat de planner op dit moment zou kiezen."""
        plan = self.plan_for(app, now)
        app.decision = {
            "klaargezet": now.isoformat(),
            "programma": app.program,
            "profiel_bron": app.profile.source if app.profile else None,
            "deadline": plan.deadline.isoformat(),
            "reden": plan.reason,
            "beste_start": plan.best.start.isoformat() if plan.best else None,
            "beste_kosten": round(plan.best.cost, 3) if plan.best else None,
            "nu_kosten": round(plan.now.cost, 3) if plan.now else None,
            "opties": [option.as_dict() for option in plan.options],
            "werkelijke_start": None,
            "werkelijke_kosten": None,
            "verschil": None,
            "moment": moment,
        }
        decisions = self._app_data(app)["decisions"]
        decisions.append(app.decision)
        del decisions[:-MAX_DECISIONS]
        _LOGGER.info(
            "%s %s: zou starten om %s (%.2f euro, nu %.2f euro, %s)",
            app.name,
            moment,
            app.decision["beste_start"],
            app.decision["beste_kosten"] or 0,
            app.decision["nu_kosten"] or 0,
            plan.reason,
        )
        self._save()

    def _start_run(
        self, app: ApplianceRuntime, pending: RunAccumulator | None = None
    ) -> None:
        now = dt_util.now()
        now_ts = time_module.time()
        if app.program is None:
            app.program = self._current_program(app)
        baseline = 0.0
        if (
            not app.config.get(CONF_POWER_ENTITY)
            and not app.config.get(CONF_ENERGY_ENTITY)
            and app.phase != PHASE_NONE
        ):
            values = [
                v
                for ts, v in self._phase_buffers.get(app.phase, [])
                if ts < now_ts - 30
            ]
            baseline = percentile(values, 0.2) or 0.0
        app.active = pending or RunAccumulator(now_ts)
        measured = bool(
            app.config.get(CONF_ENERGY_ENTITY) or app.config.get(CONF_POWER_ENTITY)
        )
        app.active_meta = {
            "start": dt_util.as_local(
                dt_util.utc_from_timestamp(app.active.start_ts)
            ).isoformat(),
            "program": app.program,
            "baseline_kw": baseline,
            "energy_kwh": self._energy_kwh(app),
            "source": SOURCE_MEASURED if measured else SOURCE_PHASE,
        }
        if (
            app.decision is None
            or app.decision.get("werkelijke_start") is not None
            or _cancelled_before(app.decision, now - CANCEL_GRACE)
        ):
            # Geen klaarzetting gezien (bijvoorbeeld direct gestart op de
            # machine): beoordeel de start alsof hij nu klaargezet werd.
            self._make_decision(app, now, "gestart")
        app.state = STATE_RUNNING
        if app.decision is not None and app.decision.get("werkelijke_start") is None:
            # Klaargezet-vlag viel net voor de start weg: toch geen annulering.
            app.decision.pop("geannuleerd", None)
            self._refresh_profile(app)
            assert app.profile is not None
            quarters = self.refresh_quarters(force=True)
            option = evaluate_start(
                now,
                app.profile.quarters,
                {q.start: q for q in quarters},
                self.battery_value,
                self.params,
            )
            app.decision["werkelijke_start"] = now.isoformat()
            if option is not None:
                app.decision["werkelijke_kosten"] = round(option.cost, 3)
                if app.decision.get("beste_kosten") is not None:
                    diff = option.cost - app.decision["beste_kosten"]
                    app.decision["verschil"] = round(diff, 3)
                    stored = self._app_data(app)
                    stored["total_saving"] = round(
                        stored.get("total_saving", 0.0) + diff, 3
                    )
            self._save()

    def _finish_run(self, app: ApplianceRuntime) -> None:
        accumulator = app.active
        meta = app.active_meta
        app.active = None
        app.active_meta = {}
        app.state = STATE_IDLE
        app.armed_at = None
        program = meta.get("program") or app.program
        app.program = None
        decision, app.decision = app.decision, None
        if accumulator is None or meta.get("partial"):
            return
        too_short = time_module.time() - accumulator.start_ts < MIN_RUN_SECONDS
        too_little = accumulator.kwh < MIN_RUN_KWH
        # Zonder eigen meter zegt weinig verbruik niets over de run zelf.
        if too_short or (too_little and app.running_above_kw is not None):
            self._discard_decision(app, decision)
        if too_short or too_little:
            return
        self._store_run(
            app,
            {
                "start": meta.get("start"),
                "program": program,
                "quarters": [round(q, 4) for q in accumulator.quarters],
                "kwh": round(accumulator.kwh, 3),
                "source": meta.get("source", SOURCE_MEASURED),
                **({"verstoord": True} if meta.get("disturbed") else {}),
            },
        )

    def _discard_decision(
        self, app: ApplianceRuntime, decision: dict[str, Any] | None
    ) -> None:
        """Geen echte run: de beoordeling en het verschil weer weghalen."""
        stored = self._app_data(app)
        if decision is None or decision not in stored["decisions"]:
            return
        stored["decisions"].remove(decision)
        if decision.get("verschil") is not None:
            stored["total_saving"] = round(
                stored.get("total_saving", 0.0) - decision["verschil"], 3
            )
        self._save()

    def _store_run(self, app: ApplianceRuntime, run: dict[str, Any]) -> None:
        if not plausible(run):
            _LOGGER.info(
                "%s: run van %s overgeslagen (onmogelijk verbruik)",
                app.name,
                run.get("start"),
            )
            return
        runs = self._app_data(app)["runs"]
        if any(existing.get("start") == run.get("start") for existing in runs):
            return
        runs.append(run)
        runs.sort(key=lambda r: r.get("start") or "")
        del runs[:-MAX_RUNS]
        self._refresh_profile(app)
        self._save()

    # ------------------------------------------------------------- backfill

    async def _async_backfill(self, app: ApplianceRuntime) -> None:
        """Lees eerdere runs uit de recorder, zodat er meteen een profiel is."""
        from homeassistant.components.recorder import get_instance, history
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )

        app.backfill_status = "bezig"
        self._notify()
        status_entity = app.config.get(CONF_STATUS_ENTITY)
        energy_entity = app.config.get(CONF_ENERGY_ENTITY)
        power_entity = energy_entity or app.config.get(CONF_POWER_ENTITY)
        if not power_entity and app.phase != PHASE_NONE:
            power_entity = self.config.get(PHASE_KEYS[app.phase])
        if app.running_above_kw is not None or not status_entity or not power_entity:
            # Zonder statushistorie leert de planner vanaf de eerste run.
            app.backfill_status = "leert vanaf nu"
            return
        running_states = split_states(app.config.get(CONF_RUNNING_STATES))
        end = dt_util.utcnow()
        start = end - timedelta(days=BACKFILL_DAYS)
        try:
            recorder = get_instance(self.hass)
            changes = await recorder.async_add_executor_job(
                history.state_changes_during_period,
                self.hass,
                start,
                end,
                status_entity,
                True,
            )
            program_changes: dict = {}
            if app.config.get(CONF_PROGRAM_ENTITY):
                program_changes = await recorder.async_add_executor_job(
                    history.state_changes_during_period,
                    self.hass,
                    start,
                    end,
                    app.config[CONF_PROGRAM_ENTITY],
                    True,
                )
            stats = await recorder.async_add_executor_job(
                statistics_during_period,
                self.hass,
                start,
                end,
                {power_entity},
                "5minute",
                None,
                {"change"} if energy_entity else {"mean"},
            )
        except Exception:  # noqa: BLE001 - backfill mag de integratie nooit breken
            _LOGGER.exception("Inlezen van de historie voor %s is mislukt", app.name)
            app.backfill_status = "mislukt"
            self._notify()
            return

        periods = []
        run_start = None
        for state in changes.get(status_entity, []):
            if state.state in IGNORED_STATES:
                continue
            if state.state in running_states and run_start is None:
                run_start = state.last_changed
            elif state.state not in running_states and run_start is not None:
                periods.append((run_start, state.last_changed))
                run_start = None

        unit = None
        if power_state := self.hass.states.get(power_entity):
            unit = power_state.attributes.get("unit_of_measurement")
        if energy_entity:
            # Teller: kWh per 5 minuten, omgerekend naar gemiddeld vermogen.
            rows = [
                (float(row["start"]), max(float(row["change"]), 0.0) * 12)
                for row in stats.get(power_entity, [])
                if row.get("change") is not None
            ]
        else:
            rows = [
                (float(row["start"]), power_kw(row.get("mean"), unit))
                for row in stats.get(power_entity, [])
                if row.get("mean") is not None
            ]
        programs = [
            (s.last_changed, s.state)
            for s in program_changes.get(app.config.get(CONF_PROGRAM_ENTITY, ""), [])
            if s.state not in (*IGNORED_STATES, "")
        ]
        derived = not (energy_entity or app.config.get(CONF_POWER_ENTITY))
        added = 0
        for begin, finish in periods:
            run = runs_from_rows(rows, begin, finish, derived)
            if run is None:
                continue
            program = None
            for changed, value in programs:
                if (
                    begin - timedelta(hours=12)
                    <= changed
                    <= begin + timedelta(minutes=5)
                ):
                    program = value
            run["program"] = program
            run["start"] = dt_util.as_local(begin).isoformat()
            run["source"] = SOURCE_PHASE if derived else SOURCE_MEASURED
            run["historie"] = True
            self._store_run(app, run)
            added += 1
        self._app_data(app)["backfilled"] = True
        app.backfill_status = f"klaar ({added} runs)"
        _LOGGER.info("%s: %s runs uit de historie ingelezen", app.name, added)
        self._save()
        self._notify()


def runs_from_rows(
    rows: list[tuple[float, float | None]],
    begin: datetime,
    finish: datetime,
    derived: bool,
) -> dict[str, Any] | None:
    """Maak een run (kWh per kwartier) van gemiddelden per 5 minuten.

    ``rows`` zijn (begintijd in seconden, vermogen in kW). Bij een afgeleide
    meting (fase) gaat de basis eraf: het laagste gemiddelde in het halfuur voor
    de start.
    """
    start_ts = begin.timestamp()
    end_ts = finish.timestamp()
    if end_ts - start_ts < MIN_RUN_SECONDS:
        return None
    baseline = 0.0
    if derived:
        before = [
            kw
            for ts, kw in rows
            if kw is not None and start_ts - 1800 <= ts < start_ts - 300
        ]
        if not before:
            return None
        baseline = min(before)
    quarters: list[float] = []
    for ts, kw in rows:
        if kw is None or ts < start_ts - 300 or ts >= end_ts:
            continue
        overlap = min(ts + 300, end_ts) - max(ts, start_ts)
        if overlap <= 0:
            continue
        index = int((max(ts, start_ts) - start_ts) // 900)
        while len(quarters) <= index:
            quarters.append(0.0)
        quarters[index] += max(kw - baseline, 0.0) * overlap / 3600
    total = sum(quarters)
    if total < MIN_RUN_KWH:
        return None
    return {"quarters": [round(q, 4) for q in quarters], "kwh": round(total, 3)}
