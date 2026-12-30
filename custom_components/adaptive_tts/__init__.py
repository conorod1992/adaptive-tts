"""Adaptive TTS integration."""

from __future__ import annotations

import asyncio
from pathlib import Path

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_entity_registry_updated_event,
    async_track_state_change_event,
)
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_SPEECH_SETTINGS,
    DATA_ENTITIES,
    DATA_FRONTEND_REGISTERED,
    DATA_SERVICES_REGISTERED,
    DOMAIN,
    PANEL_URL_PATH,
    PANEL_WEB_COMPONENT,
    PROVIDER_KEYS,
    STATIC_URL_PATH,
)
from .helpers import entry_config, is_adaptive_entity, sync_provider_ids
from .inspection import websocket_retry, websocket_simulate, websocket_subscribe
from .preview import async_register_websocket_commands
from .routing import (
    async_register_websocket_commands as async_register_routing_commands,
)
from .routing_test import (
    async_register_websocket_commands as async_register_routing_test_commands,
)
from .services import async_register_services
from .tts import async_remove_voice_override_storage

PLATFORMS = [Platform.TTS, Platform.SENSOR, Platform.SELECT]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LEGACY_QUIET_KEYS = (
    "quiet_mode",
    "quiet_start",
    "quiet_end",
    "quiet_option",
    "quiet_language",
    "quiet_value",
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up shared Adaptive TTS frontend and backend resources."""
    domain_data = hass.data.setdefault(
        DOMAIN,
        {
            DATA_ENTITIES: {},
            DATA_FRONTEND_REGISTERED: False,
            DATA_SERVICES_REGISTERED: False,
        },
    )
    domain_data.setdefault(DATA_ENTITIES, {})
    domain_data.setdefault(DATA_FRONTEND_REGISTERED, False)
    domain_data.setdefault(DATA_SERVICES_REGISTERED, False)

    if not domain_data[DATA_FRONTEND_REGISTERED]:
        frontend_path = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL_PATH, str(frontend_path), cache_headers=False)]
        )
        await panel_custom.async_register_panel(
            hass=hass,
            frontend_url_path=PANEL_URL_PATH,
            config_panel_domain=DOMAIN,
            webcomponent_name=PANEL_WEB_COMPONENT,
            module_url=f"{STATIC_URL_PATH}/adaptive-tts-root-panel.js",
            require_admin=True,
        )
        async_register_websocket_commands(hass)
        websocket_api.async_register_command(hass, websocket_simulate)
        websocket_api.async_register_command(hass, websocket_retry)
        websocket_api.async_register_command(hass, websocket_subscribe)
        async_register_routing_commands(hass)
        async_register_routing_test_commands(hass)
        domain_data[DATA_FRONTEND_REGISTERED] = True

    if not domain_data[DATA_SERVICES_REGISTERED]:
        async_register_services(hass)
        domain_data[DATA_SERVICES_REGISTERED] = True

    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Remove quiet-hours settings from config entries created before version 2."""
    if entry.version > 2 or (entry.version == 2 and entry.minor_version >= 2):
        return True

    data = dict(entry.data)
    options = dict(entry.options)
    # Preserve 2.4 select.select_option strings on existing dashboards.
    if entry.version == 2:
        settings = dict(entry_config(entry).get(CONF_SPEECH_SETTINGS, {}))
        settings.setdefault("use_voice_ids", True)
        options[CONF_SPEECH_SETTINGS] = settings
    for key in _LEGACY_QUIET_KEYS:
        data.pop(key, None)
        options.pop(key, None)

    hass.config_entries.async_update_entry(
        entry,
        data=data,
        options=options,
        version=2,
        minor_version=2,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up an Adaptive TTS config entry."""
    sync_provider_ids(hass, entry)
    config = entry_config(entry)
    providers = [config[key] for key in PROVIDER_KEYS if config.get(key)]
    if not providers or len(providers) != len(set(providers)):
        raise ConfigEntryError("Select distinct primary and backup TTS providers")
    if any(is_adaptive_entity(hass, provider_id) for provider_id in providers):
        raise ConfigEntryError(
            "Adaptive TTS entities cannot wrap other Adaptive TTS entities"
        )

    # Companion platforms bind to the already loaded wrapper.
    devices = dr.async_get(hass)
    identifier = (DOMAIN, entry.entry_id)
    previous_device = devices.async_get_device_by_identifier(identifier, entry.entry_id)
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.TTS])
    # Seed the new device from the 2.4 TTS entity. Current Core requires
    # the main entity without a separate name to inherit its device area.
    if not previous_device and (
        device := devices.async_get_device_by_identifier(identifier, entry.entry_id)
    ):
        registry = er.async_get(hass)
        tts_id = registry.async_get_entity_id("tts", DOMAIN, entry.entry_id)
        if (
            tts_id
            and (item := registry.async_get(tts_id))
            and item.area_id
            and not device.area_id
        ):
            assigned = devices.async_update_device(device.id, area_id=item.area_id)
            if assigned and assigned.area_id == item.area_id and not item.name:
                registry.async_update_entity(tts_id, area_id=None)
    await hass.config_entries.async_forward_entry_setups(
        entry, [Platform.SENSOR, Platform.SELECT]
    )

    @callback
    def _async_underlying_state_changed(event) -> None:
        entity = hass.data.get(DOMAIN, {}).get(DATA_ENTITIES, {}).get(entry.entry_id)
        if entity is not None:
            entity.refresh_capabilities()
            entity.async_write_ha_state()
            entity.status.refresh(
                catalog_changed=event is None
                or (
                    event.data["entity_id"] == entity.underlying_entity_id
                    and (
                        event.data.get("old_state") is None
                        or event.data.get("new_state") is None
                        or event.data["old_state"].state == "unavailable"
                        or event.data["new_state"].state == "unavailable"
                        or event.data["old_state"].attributes
                        != event.data["new_state"].attributes
                    )
                )
            )

    @callback
    def _registry_updated(event) -> None:
        if event.data.get("old_entity_id") or event.data["action"] == "create":
            sync_provider_ids(hass, entry)

    for provider_id in providers:
        entry.async_on_unload(
            async_track_state_change_event(
                hass, provider_id, _async_underlying_state_changed
            )
        )
        entry.async_on_unload(
            async_track_entity_registry_updated_event(
                hass, provider_id, _registry_updated
            )
        )

    # Providers can finish loading while the companion platforms are starting.
    # Subscribe first, then reconcile state and the dropdown's cached catalogue.
    _async_underlying_state_changed(None)

    update_lock = asyncio.Lock()

    async def _updated(hass: HomeAssistant, updated: ConfigEntry) -> None:
        """Keep speech, one-shot state and entity IDs live across routing edits."""
        async with update_lock:
            entity = hass.data[DOMAIN][DATA_ENTITIES].get(updated.entry_id)
            if entity is None:
                return
            current = entry_config(updated)
            if (
                device := devices.async_get_device_by_identifier(
                    identifier, entry.entry_id
                )
            ) and device.name != updated.title:
                devices.async_update_device(device.id, name=updated.title)
            if any(current.get(key) != config.get(key) for key in PROVIDER_KEYS):
                await hass.config_entries.async_reload(updated.entry_id)
            else:
                await entity.async_update_routing()

    entry.async_on_unload(entry.add_update_listener(_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an Adaptive TTS config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN][DATA_ENTITIES].pop(entry.entry_id, None)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove storage owned by a permanently deleted config entry."""
    await async_remove_voice_override_storage(hass, entry)
