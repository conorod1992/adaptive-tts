"""Pytest configuration for Adaptive TTS Real HA acceptance tests."""

from unittest.mock import patch

import pytest
from homeassistant.components import tts
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_tts.const import (
    CONF_ROUTING_RULES,
    CONF_UNDERLYING_TTS_ENTITY,
    DOMAIN,
)
from tests_real_ha.providers import BACKUP, PRIMARY, Provider, rule

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations in every Real HA acceptance test."""


@pytest.fixture
async def wrapper(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(hass, "homeassistant", {})
    registry = er.async_get(hass)
    sources = {PRIMARY: Provider("default"), BACKUP: Provider("piper")}
    for entity_id, source in sources.items():
        name = entity_id.split(".")[1]
        registry.async_get_or_create("tts", "fixture", name, suggested_object_id=name)
        source.hass = hass
        hass.states.async_set(entity_id, "idle")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kitchen",
        version=2,
        minor_version=2,
        data={CONF_UNDERLYING_TTS_ENTITY: PRIMARY},
        options={CONF_ROUTING_RULES: [rule()]},
    )
    entry.add_to_hass(hass)
    original = tts.get_engine_instance

    def lookup(hass, key):
        return sources.get(key) or original(hass, key)

    with (
        patch(
            "custom_components.adaptive_tts.helpers.get_engine_instance",
            side_effect=lookup,
        ),
        patch(
            "custom_components.adaptive_tts.preview.get_engine_instance",
            side_effect=lookup,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        hass.data[tts.DATA_TTS_MANAGER].use_file_cache = False
        yield entry, sources
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
