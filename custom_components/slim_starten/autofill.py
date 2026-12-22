"""Vul de instellingen van een apparaat in op basis van een bestaand apparaat."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_ARMED_STATES,
    CONF_ENERGY_ENTITY,
    CONF_NAME,
    CONF_OFF_DELAY_MINUTES,
    CONF_POWER_ENTITY,
    CONF_PROGRAM_ENTITY,
    CONF_RUNNING_ABOVE_W,
    CONF_RUNNING_STATES,
    CONF_STATUS_ENTITY,
    DEFAULT_OFF_DELAY_MINUTES,
    DEFAULT_RUNNING_ABOVE_W,
)

# Per integratie: veld -> (domein, translation_key), plus vaste waarden.
KNOWN: dict[str, tuple[dict[str, tuple[str, str]], dict[str, str]]] = {
    "home_connect": (
        {
            CONF_STATUS_ENTITY: ("sensor", "operation_state"),
            CONF_PROGRAM_ENTITY: ("select", "active_program"),
        },
        {
            CONF_RUNNING_STATES: "run, pause, actionrequired",
            CONF_ARMED_STATES: "delayedstart",
        },
    ),
    "miele": (
        {
            CONF_STATUS_ENTITY: ("sensor", "status"),
            CONF_PROGRAM_ENTITY: ("sensor", "program_id"),
            CONF_ENERGY_ENTITY: ("sensor", "energy_consumption"),
        },
        {CONF_RUNNING_STATES: "in_use, pause, rinse_hold"},
    ),
}


def suggest(hass: HomeAssistant, device_id: str) -> dict[str, Any]:
    """Voorstel voor de velden; de gebruiker controleert ze in de volgende stap."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return {}
    found: dict[str, Any] = {CONF_NAME: device.name_by_user or device.name or ""}
    entities = er.async_entries_for_device(er.async_get(hass), device_id)
    for entity in entities:
        fields, fixed = KNOWN.get(entity.platform, ({}, {}))
        for field, (domain, key) in fields.items():
            if entity.domain == domain and entity.translation_key == key:
                found[field] = entity.entity_id
                if field == CONF_STATUS_ENTITY:
                    found.update(fixed)
    for entity in entities:
        device_class = entity.device_class or entity.original_device_class
        if entity.domain == "sensor" and device_class == "power":
            found.setdefault(CONF_POWER_ENTITY, entity.entity_id)
    if CONF_POWER_ENTITY in found and CONF_STATUS_ENTITY not in found:
        # Slimme stekker: draaien herkennen aan het vermogen.
        found[CONF_RUNNING_ABOVE_W] = DEFAULT_RUNNING_ABOVE_W
        found[CONF_OFF_DELAY_MINUTES] = DEFAULT_OFF_DELAY_MINUTES
    return found
