"""Slim Starten: grote verbruikers op het goedkoopste moment, met eigen zon.

Versie 0.1 is een simulatie: de integratie leest prijzen, het accuplan en de
apparaten, leert profielen en rekent uit wanneer ze had willen starten. Ze
schakelt niets en stuurt geen meldingen.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .runtime import SlimStartenRuntime

PLATFORMS: list[Platform] = [Platform.SENSOR]

type SlimStartenConfigEntry = ConfigEntry[SlimStartenRuntime]


async def async_setup_entry(hass: HomeAssistant, entry: SlimStartenConfigEntry) -> bool:
    runtime = SlimStartenRuntime(hass, entry)
    await runtime.async_setup()
    entry.runtime_data = runtime
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: SlimStartenConfigEntry
) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_unload()
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: SlimStartenConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
