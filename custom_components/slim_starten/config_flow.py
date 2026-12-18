"""Configuratie via de UI: eerst de bronnen, daarna per apparaat een subentry."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ARMED_ENTITY,
    CONF_ARMED_STATES,
    CONF_DEFAULT_KWH,
    CONF_DEFAULT_MINUTES,
    CONF_ENERGY_ENTITY,
    CONF_FINISH_BEFORE,
    CONF_FUSE_AMPS,
    CONF_MARGIN_PCT,
    CONF_MAX_DELAY_HOURS,
    CONF_NAME,
    CONF_NET_METERING_UNTIL,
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
    CONF_RUNNING_STATES,
    CONF_STATUS_ENTITY,
    CONF_TIMELINE_ENTITY,
    DEFAULT_FUSE_AMPS,
    DEFAULT_KWH,
    DEFAULT_MARGIN_PCT,
    DEFAULT_MAX_DELAY_HOURS,
    DEFAULT_MINUTES,
    DEFAULT_NET_METERING_UNTIL,
    DEFAULT_PRICE_ATTRIBUTE,
    DEFAULT_RESERVE_SOC,
    DEFAULT_RTE,
    DEFAULT_RUNNING_STATES,
    DOMAIN,
    PHASES,
    SUBENTRY_APPLIANCE,
)

SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
ANY_ENTITY = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain=["sensor", "binary_sensor", "select", "input_select", "input_boolean"]
    )
)


def _number(minimum: float, maximum: float, step: float, unit: str | None = None):
    config = selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _main_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_PRICE_ENTITY): SENSOR,
            vol.Required(
                CONF_PRICE_ATTRIBUTE, default=DEFAULT_PRICE_ATTRIBUTE
            ): selector.TextSelector(),
            vol.Optional(CONF_TIMELINE_ENTITY): SENSOR,
            vol.Optional(CONF_PHASE_1): SENSOR,
            vol.Optional(CONF_PHASE_2): SENSOR,
            vol.Optional(CONF_PHASE_3): SENSOR,
            vol.Required(CONF_FUSE_AMPS, default=DEFAULT_FUSE_AMPS): _number(
                6, 80, 1, "A"
            ),
            vol.Required(CONF_MARGIN_PCT, default=DEFAULT_MARGIN_PCT): _number(
                0, 50, 1, "%"
            ),
            vol.Required(CONF_RTE, default=DEFAULT_RTE): _number(0.5, 1.0, 0.01),
            vol.Required(CONF_RESERVE_SOC, default=DEFAULT_RESERVE_SOC): _number(
                0, 100, 1, "%"
            ),
            vol.Required(
                CONF_NET_METERING_UNTIL, default=DEFAULT_NET_METERING_UNTIL
            ): selector.DateSelector(),
        }
    )


class SlimStartenConfigFlow(ConfigFlow, domain=DOMAIN):
    """Eén planner per Home Assistant."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title="Slim starten", data=user_input)
        return self.async_show_form(step_id="user", data_schema=_main_schema())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SlimStartenOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_APPLIANCE: ApplianceSubentryFlow}


class SlimStartenOptionsFlow(OptionsFlow):
    """Bronnen en instellingen later aanpassen."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(_main_schema(), current),
        )


def _appliance_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_NAME): selector.TextSelector(),
            vol.Required(CONF_STATUS_ENTITY): ANY_ENTITY,
            vol.Required(
                CONF_RUNNING_STATES, default=DEFAULT_RUNNING_STATES
            ): selector.TextSelector(),
            vol.Optional(CONF_ARMED_ENTITY): ANY_ENTITY,
            vol.Optional(CONF_ARMED_STATES): selector.TextSelector(),
            vol.Optional(CONF_PROGRAM_ENTITY): ANY_ENTITY,
            vol.Optional(CONF_ENERGY_ENTITY): SENSOR,
            vol.Optional(CONF_POWER_ENTITY): SENSOR,
            vol.Required(CONF_PHASE, default="none"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=PHASES,
                    translation_key="phase",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_MAX_DELAY_HOURS, default=DEFAULT_MAX_DELAY_HOURS
            ): _number(1, 48, 1, "h"),
            vol.Optional(CONF_FINISH_BEFORE): selector.TimeSelector(),
            vol.Optional(CONF_QUIET_START): selector.TimeSelector(),
            vol.Optional(CONF_QUIET_END): selector.TimeSelector(),
            vol.Required(CONF_DEFAULT_KWH, default=DEFAULT_KWH): _number(
                0.1, 10, 0.1, "kWh"
            ),
            vol.Required(CONF_DEFAULT_MINUTES, default=DEFAULT_MINUTES): _number(
                15, 600, 15, "min"
            ),
        }
    )


class ApplianceSubentryFlow(ConfigSubentryFlow):
    """Een apparaat toevoegen of aanpassen."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=user_input[CONF_NAME], data=user_input)
        return self.async_show_form(step_id="user", data_schema=_appliance_schema())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=user_input[CONF_NAME],
                data=user_input,
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _appliance_schema(), dict(subentry.data)
            ),
        )
