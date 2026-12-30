"""Shared helpers for Adaptive TTS."""

from __future__ import annotations

from typing import Any

from homeassistant.components.tts import TextToSpeechEntity
from homeassistant.components.tts.helper import get_engine_instance
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

from .const import (
    CONF_BACKUP,
    CONF_SPEECH_SETTINGS,
    CONF_UNDERLYING_TTS_ENTITY,
    DOMAIN,
    PROVIDER_KEYS,
)


def device_info(entry: ConfigEntry) -> DeviceInfo:
    """Group all three existing unique IDs on one Home Assistant service."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        entry_type=DeviceEntryType.SERVICE,
        manufacturer="Adaptive TTS",
    )


def entry_config(entry: ConfigEntry) -> dict[str, Any]:
    """Return canonical config entry data with options applied."""
    return {**entry.data, **entry.options}


def provider_errors(hass, values: dict, current: dict | None = None) -> dict:
    """Check primary and backup, allowing an unchanged offline provider."""
    errors = {}
    primary = values[CONF_UNDERLYING_TTS_ENTITY]
    for key in PROVIDER_KEYS:
        provider_id = values.get(key)
        if key == CONF_BACKUP and not provider_id:
            continue
        if key == CONF_BACKUP and provider_id == primary:
            errors[key] = "same_provider"
        elif is_adaptive_entity(hass, provider_id):
            errors[key] = "recursive_provider"
        elif (current or {}).get(key) != provider_id and get_tts_entity(
            hass, provider_id
        ) is None:
            errors[key] = "provider_not_found"
    return errors


def provider_options(hass: HomeAssistant, entry: ConfigEntry, changes: dict) -> dict:
    """Keep stable registry identities alongside the human-readable entity IDs."""
    current = entry_config(entry)
    options = dict(entry.options)
    registry = er.async_get(hass)
    for key in PROVIDER_KEYS:
        if key not in changes:
            continue
        entity_id = changes[key]
        if (
            key == CONF_BACKUP
            and entity_id != current.get(key)
            and CONF_SPEECH_SETTINGS in options
        ):
            options[CONF_SPEECH_SETTINGS] = {
                **options[CONF_SPEECH_SETTINGS],
                "backup_voices": {},
            }
        options[key] = entity_id
        registry_key = f"{key}_registry_id"
        options.pop(registry_key, None)
        if entity_id and (item := registry.async_get(entity_id)):
            options[registry_key] = item.id
    return options


def sync_provider_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Follow a rename even if the integration was unloaded at the time."""
    registry = er.async_get(hass)
    config = entry_config(entry)
    options = dict(entry.options)
    for key in PROVIDER_KEYS:
        if not (entity_id := config.get(key)):
            continue
        registry_key = f"{key}_registry_id"
        stored = config.get(registry_key)
        item = registry.async_get(stored) if stored else None
        # A re-created provider can have the same entity ID and a new
        # registry ID. Only rebind if the previous identity disappeared.
        if item is None:
            item = registry.async_get(entity_id)
        if item and item.platform != DOMAIN and item.entity_id.startswith("tts."):
            if item.entity_id != entity_id:
                options[key] = item.entity_id
            if item.id != config.get(registry_key):
                options[registry_key] = item.id
    if options != entry.options:
        hass.config_entries.async_update_entry(entry, options=options)


def get_tts_entity(hass: HomeAssistant, entity_id: str) -> TextToSpeechEntity | None:
    """Get a TTS entity using Home Assistant's supported TTS helper."""
    engine = get_engine_instance(hass, entity_id)
    return engine if isinstance(engine, TextToSpeechEntity) else None


def is_adaptive_entity(hass: HomeAssistant, entity_id: str) -> bool:
    """Return whether an entity belongs to Adaptive TTS."""
    registry_entry = er.async_get(hass).async_get(entity_id)
    if registry_entry is not None and registry_entry.platform == DOMAIN:
        return True
    engine = get_engine_instance(hass, entity_id)
    return bool(getattr(engine, "is_adaptive_tts", False))


def selectable_tts_entities(hass: HomeAssistant) -> list[str]:
    """Return selectable non-Adaptive TTS entity IDs."""
    return sorted(
        entity_id
        for entity_id in hass.states.async_entity_ids("tts")
        if not is_adaptive_entity(hass, entity_id)
        and get_tts_entity(hass, entity_id) is not None
    )
