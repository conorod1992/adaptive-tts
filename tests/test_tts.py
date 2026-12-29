"""Tests for the Adaptive TTS entity."""

from typing import Any, ClassVar
from unittest.mock import patch

import pytest
from homeassistant.components.tts import TextToSpeechEntity, TTSAudioRequest, Voice
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_tts.const import (
    CACHE_POLICY_OPTION,
    CONF_UNDERLYING_TTS_ENTITY,
    DATA_ENTITIES,
    DOMAIN,
)
from custom_components.adaptive_tts.tts import (
    AdaptiveTTSEntity,
    async_setup_entry,
)


class MockTTS(TextToSpeechEntity):
    """Controllable underlying TTS entity."""

    _attr_name = "Source TTS"
    _attr_default_language = "en-US"
    _attr_supported_languages: ClassVar = ["en-US", "en-GB"]
    _attr_supported_options: ClassVar = ["voice", "speed", "format"]
    _attr_default_options: ClassVar = {"voice": "normal", "format": "mp3"}

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def async_get_supported_voices(self, language: str) -> list[Voice] | None:
        return [Voice("normal", "Normal"), Voice("whisper", "Whisper")]

    async def async_get_tts_audio(self, message, language, options):
        self.calls.append((message, language, dict(options)))
        return "mp3", b"source-audio"


def make_entry() -> MockConfigEntry:
    """Create an Adaptive TTS config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom TTS",
        data={CONF_UNDERLYING_TTS_ENTITY: "tts.source"},
    )


def attach(entity: AdaptiveTTSEntity, hass, source: MockTTS) -> None:
    """Attach an entity and patch its provider lookup through a caller context."""
    entity.hass = hass
    source.hass = hass


@pytest.mark.asyncio
async def test_entity_is_created(hass) -> None:
    """Platform setup creates one Adaptive TTS entity."""
    entry = make_entry()
    hass.data[DOMAIN] = {DATA_ENTITIES: {}}
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert len(added) == 1
    assert isinstance(added[0], AdaptiveTTSEntity)
    assert hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id] is added[0]


@pytest.mark.asyncio
async def test_normal_audio_is_returned_unchanged_and_options_preserved(hass) -> None:
    """Normal mode delegates bytes unchanged and preserves unrelated options."""
    source = MockTTS()
    entity = AdaptiveTTSEntity(make_entry())
    attach(entity, hass, source)
    with patch(
        "custom_components.adaptive_tts.tts.get_tts_entity", return_value=source
    ):
        extension, data = await entity.async_get_tts_audio(
            "hello", "en-US", {"voice": "normal", "speed": "fast"}
        )
    assert (extension, data) == ("mp3", b"source-audio")
    assert source.calls == [
        ("hello", "en-US", {"voice": "normal", "format": "mp3", "speed": "fast"})
    ]


def test_missing_underlying_entity(hass) -> None:
    """A missing provider produces a useful Home Assistant error."""
    entity = AdaptiveTTSEntity(make_entry())
    entity.hass = hass
    with (
        patch("custom_components.adaptive_tts.tts.get_tts_entity", return_value=None),
        pytest.raises(HomeAssistantError, match="not available"),
    ):
        entity.resolve_request("en-US", {})


@pytest.mark.asyncio
async def test_provider_home_assistant_error_is_preserved(hass) -> None:
    """Useful Home Assistant provider errors propagate without replacement."""
    source = MockTTS()
    provider_error = HomeAssistantError("provider quota exhausted")

    async def fail(message, language, options):
        raise provider_error

    source.async_get_tts_audio = fail
    entity = AdaptiveTTSEntity(make_entry())
    attach(entity, hass, source)
    with (
        patch("custom_components.adaptive_tts.tts.get_tts_entity", return_value=source),
        pytest.raises(HomeAssistantError) as raised,
    ):
        await entity.async_get_tts_audio("hello", "en-US", {})
    assert raised.value is provider_error


def test_missing_provider_has_no_fake_english_capabilities(hass) -> None:
    """An unavailable wrapper does not advertise invented English support."""
    entity = AdaptiveTTSEntity(make_entry())
    entity.hass = hass
    with patch("custom_components.adaptive_tts.tts.get_tts_entity", return_value=None):
        assert entity.available is False
        assert entity.default_language == ""
        assert entity.supported_languages == []


@pytest.mark.asyncio
async def test_cache_fingerprint_does_not_leak_through_stream_fallback(hass) -> None:
    """Wrapper-only metadata is removed before fallback streaming delegation."""
    source = MockTTS()
    entity = AdaptiveTTSEntity(make_entry())
    attach(entity, hass, source)

    async def message_gen():
        yield "hello"

    with patch(
        "custom_components.adaptive_tts.tts.get_tts_entity", return_value=source
    ):
        response = await entity.async_stream_tts_audio(
            TTSAudioRequest(
                "en-US",
                {
                    CACHE_POLICY_OPTION: entity.default_options[CACHE_POLICY_OPTION],
                    "speed": "slow",
                },
                message_gen(),
            )
        )
        assert b"".join([chunk async for chunk in response.data_gen]) == b"source-audio"
    assert CACHE_POLICY_OPTION not in source.calls[0][2]
