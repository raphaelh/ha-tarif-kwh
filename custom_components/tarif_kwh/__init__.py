"""Tarif kWh : prix du kWh du Tarif Bleu (TRVE), publiés par raphaelh/tarif-kwh."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import CONF_OPTION, DOMAIN, OPTIONS, reglages
from .coordinator import TarifKwhCoordinator, stockage

PLATFORMS = [Platform.SENSOR]

type TarifKwhConfigEntry = ConfigEntry[TarifKwhCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: TarifKwhConfigEntry) -> bool:
    coordinator = TarifKwhCoordinator(hass, entry, reglages(entry)[CONF_OPTION])
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_recharger))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TarifKwhConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: TarifKwhConfigEntry) -> None:
    """Efface les alertes, et les caches de toutes les options : elle a pu changer dans « Configurer »."""
    for domaine, alerte in list(ir.async_get(hass).issues):
        if domaine == DOMAIN:
            ir.async_delete_issue(hass, DOMAIN, alerte)
    for option in OPTIONS:
        await stockage(hass, option).async_remove()


async def _recharger(hass: HomeAssistant, entry: TarifKwhConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
