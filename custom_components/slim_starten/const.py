"""Constanten voor Slim Starten."""

from __future__ import annotations

DOMAIN = "slim_starten"
SUBENTRY_APPLIANCE = "appliance"

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.data"

# Hoofdinstellingen
CONF_PRICE_ENTITY = "price_entity"
CONF_PRICE_ATTRIBUTE = "price_attribute"
CONF_TIMELINE_ENTITY = "timeline_entity"
CONF_PHASE_1 = "phase_power_1"
CONF_PHASE_2 = "phase_power_2"
CONF_PHASE_3 = "phase_power_3"
CONF_FUSE_AMPS = "fuse_amps"
CONF_MARGIN_PCT = "margin_pct"
CONF_RTE = "rte"
CONF_RESERVE_SOC = "reserve_soc"
CONF_NET_METERING_UNTIL = "net_metering_until"

DEFAULT_PRICE_ATTRIBUTE = "outlook_quarters"
DEFAULT_FUSE_AMPS = 25
DEFAULT_MARGIN_PCT = 10
DEFAULT_RTE = 0.82
DEFAULT_RESERVE_SOC = 20
DEFAULT_NET_METERING_UNTIL = "2027-01-01"

# Per apparaat
CONF_NAME = "name"
CONF_STATUS_ENTITY = "status_entity"
CONF_RUNNING_STATES = "running_states"
CONF_ARMED_ENTITY = "armed_entity"
CONF_ARMED_STATES = "armed_states"
CONF_PROGRAM_ENTITY = "program_entity"
CONF_POWER_ENTITY = "power_entity"
CONF_ENERGY_ENTITY = "energy_entity"
CONF_RUNNING_ABOVE_W = "running_above_w"
CONF_OFF_DELAY_MINUTES = "off_delay_minutes"
CONF_DISTURB_ENTITIES = "disturb_entities"
CONF_DEVICE = "device"
CONF_PHASE = "phase"
CONF_MAX_DELAY_HOURS = "max_delay_hours"
CONF_FINISH_BEFORE = "finish_before"
CONF_QUIET_START = "quiet_start"
CONF_QUIET_END = "quiet_end"
CONF_DEFAULT_KWH = "default_kwh"
CONF_DEFAULT_MINUTES = "default_minutes"

DEFAULT_MAX_DELAY_HOURS = 24
DEFAULT_RUNNING_ABOVE_W = 20
DEFAULT_OFF_DELAY_MINUTES = 5
# Zo lang moet het vermogen boven de drempel blijven voor er een run begint.
RESUME_HOLD_SECONDS = 60
"""Zo lang moet het vermogen na een stille periode weer boven de drempel zijn."""
RESUME_BUSY_SHARE = 1 / 3
"""Of zo vaak: aandeel metingen boven de drempel binnen de afsluittijd."""
START_HOLD_SECONDS = 90
DEFAULT_KWH = 1.0
DEFAULT_MINUTES = 180

PHASE_NONE = "none"
PHASES = [PHASE_NONE, "1", "2", "3"]

# Status van een apparaat in de planner
STATE_IDLE = "inactief"
STATE_ARMED = "klaargezet"
STATE_RUNNING = "bezig"

SAMPLE_SECONDS = 30
BASELINE_WINDOW_SECONDS = 20 * 60
BACKFILL_DAYS = 30
MIN_RUN_SECONDS = 10 * 60
MIN_RUN_KWH = 0.05
MAX_DECISIONS = 20
MAX_RUNS = 40
HORIZON_QUARTERS = 144

SIGNAL_UPDATE = f"{DOMAIN}_update"
