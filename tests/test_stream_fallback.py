"""Streaming fallback must never drop input, repeat speech or hide cancellation."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.tts import TTSAudioRequest, TTSAudioResponse
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_tts.const import (
    CONF_BACKUP,
    CONF_UNDERLYING_TTS_ENTITY,
    DOMAIN,
)
from custom_components.adaptive_tts.tts import AdaptiveTTSEntity

from .test_tts import MockTTS


@pytest.fixture
def pair(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Pair",
        data={CONF_UNDERLYING_TTS_ENTITY: "tts.cloud", CONF_BACKUP: "tts.local"},
    )
    entity = AdaptiveTTSEntity(entry)
    entity.hass = hass
    cloud, local = MockTTS(), MockTTS()
    for provider in [cloud, local]:
        provider.hass = hass
        provider.async_supports_streaming_input = lambda: True
    with patch(
        "custom_components.adaptive_tts.tts.get_tts_entity",
        side_effect=lambda _, key: cloud if key == "tts.cloud" else local,
    ):
        yield entity, cloud, local


async def message():
    yield "One"
    yield " two"
    yield " three"


async def consume(response):
    return b"".join([part async for part in response.data_gen])


async def test_replay_preserves_consumed_prefix_and_remaining_stream(pair):
    entity, primary, backup = pair

    async def fail(request):
        async def chunks():
            assert await anext(request.message_gen) == "One"
            assert await anext(request.message_gen) == " two"
            yield b""
            raise HomeAssistantError("Provider offline")

        return TTSAudioResponse("wav", chunks())

    async def stream(request):
        async def chunks():
            async for part in request.message_gen:
                yield part.encode()

        return TTSAudioResponse("mp3", chunks())

    primary.async_stream_tts_audio = fail
    backup.async_stream_tts_audio = stream
    result = await entity.async_stream_tts_audio(
        TTSAudioRequest("en-US", {}, message())
    )
    assert result.extension == "mp3"
    assert await consume(result) == b"One two three"


async def test_no_retry_after_first_audio(pair):
    entity, primary, backup = pair
    backup.async_supports_streaming_input = lambda: False

    async def fail(request):
        async def chunks():
            yield b"already spoken"
            raise RuntimeError("interrupted")

        return TTSAudioResponse("mp3", chunks())

    primary.async_stream_tts_audio = fail
    result = await entity.async_stream_tts_audio(
        TTSAudioRequest("en-US", {}, message())
    )
    assert await anext(result.data_gen) == b"already spoken"
    with pytest.raises(HomeAssistantError, match="interrupted"):
        await anext(result.data_gen)
    assert backup.calls == []


async def test_cancelled_input_is_not_replayed(pair):
    entity, primary, backup = pair

    async def fail(request):
        raise asyncio.CancelledError

    primary.async_stream_tts_audio = fail
    backup.async_supports_streaming_input = lambda: False
    with pytest.raises(asyncio.CancelledError):
        await entity.async_stream_tts_audio(TTSAudioRequest("en-US", {}, message()))
    assert not backup.calls


async def test_broken_input_does_not_speak_a_partial_message(pair):
    entity, primary, backup = pair
    for provider in [primary, backup]:
        provider.async_supports_streaming_input = lambda: False

    async def broken():
        yield "Never finish"
        raise RuntimeError("interrupted input")

    with pytest.raises(HomeAssistantError, match="interrupted input"):
        await entity.async_stream_tts_audio(TTSAudioRequest("en-US", {}, broken()))
    assert not primary.calls
    assert not backup.calls


async def test_different_language_backup_is_not_used(pair):
    entity, primary, backup = pair
    primary._attr_available = False
    backup._attr_supported_languages = ["de-DE"]
    backup.async_supports_streaming_input = lambda: False
    with pytest.raises(HomeAssistantError, match="does not support"):
        await entity.async_get_tts_audio("Hello", "en-US", {})
    assert not backup.calls
