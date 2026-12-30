"""Tests for Adaptive TTS config-entry migration."""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_tts import async_migrate_entry
from custom_components.adaptive_tts.const import (
    CONF_UNDERLYING_TTS_ENTITY,
    DOMAIN,
)


@pytest.mark.asyncio
async def test_v1_migration_removes_quiet_hours_settings(hass) -> None:
    """Version 2 removes the TTS-owned quiet-hours policy from stored config."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom TTS",
        version=1,
        data={
            CONF_UNDERLYING_TTS_ENTITY: "tts.source",
            "quiet_mode": True,
            "quiet_start": "23:00:00",
            "quiet_end": "07:00:00",
            "quiet_option": "voice",
            "quiet_language": "en-GB",
        },
        options={"quiet_value": "whisper"},
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is True

    assert entry.version == 2
    assert entry.data == {CONF_UNDERLYING_TTS_ENTITY: "tts.source"}
    assert entry.options == {}


@pytest.mark.asyncio
async def test_v2_migration_is_noop(hass) -> None:
    """Current entries are not rewritten on subsequent setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom TTS",
        version=2,
        minor_version=2,
        data={CONF_UNDERLYING_TTS_ENTITY: "tts.source"},
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is True
    assert entry.version == 2
    assert entry.data == {CONF_UNDERLYING_TTS_ENTITY: "tts.source"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old,expected", [({}, True), ({"use_voice_ids": False}, False)]
)
async def test_upgrade_preserves_select_automations(hass, old, expected):
    settings = {"select_languages": ["de-DE"], **old}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom",
        version=2,
        minor_version=1,
        data={CONF_UNDERLYING_TTS_ENTITY: "tts.source"},
        options={"speech_settings": settings},
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == 2
    assert entry.options["speech_settings"] == {**settings, "use_voice_ids": expected}
