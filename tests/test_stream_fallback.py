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
    assert entity.status.last_error["reason"] == "Audio stream interrupted"
    assert not entity.status.last_error["recovered_by"]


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


@pytest.mark.parametrize("stage", ["open", "first_audio", "after_input"])
async def test_first_audio_deadline_covers_a_stalled_provider(pair, stage):
    """Cover both handing back a response and waiting for the first byte."""
    entity, primary, backup = pair
    backup.async_supports_streaming_input = lambda: False
    stopped = asyncio.Event()

    async def hang():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def fail(request):
        if stage == "open":
            await hang()

        async def chunks():
            if stage == "after_input":
                assert (
                    "".join([p async for p in request.message_gen]) == "One two three"
                )
            await hang()
            yield b"impossible"

        return TTSAudioResponse("wav", chunks())

    primary.async_stream_tts_audio = fail
    with patch.object(type(entity), "first_audio_timeout", 0.05):
        async with asyncio.timeout(2):
            response = await entity.async_stream_tts_audio(
                TTSAudioRequest("en-US", {}, message())
            )
            assert await consume(response) == b"source-audio"
    assert stopped.is_set()
    assert backup.calls[0][0] == "One two three"


async def test_time_waiting_for_assist_does_not_spend_audio_budget(pair):
    entity, primary, backup = pair
    primary.async_supports_streaming_input = lambda: False

    async def delayed():
        yield "Hello"
        await asyncio.sleep(0.10)
        yield " there"

    with patch.object(type(entity), "first_audio_timeout", 0.04):
        result = await entity.async_stream_tts_audio(
            TTSAudioRequest("en-US", {}, delayed())
        )
        assert await consume(result) == b"source-audio"
    assert primary.calls[0][0] == "Hello there"
    assert not backup.calls


async def test_cancelled_consumer_closes_pending_source(pair):
    entity, primary, backup = pair
    primary.async_supports_streaming_input = lambda: False
    pending, closed = asyncio.Event(), asyncio.Event()

    async def source():
        try:
            yield "Hello"
            pending.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    consumer = asyncio.create_task(
        entity.async_stream_tts_audio(TTSAudioRequest("en-US", {}, source()))
    )
    await asyncio.wait_for(pending.wait(), 2)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert closed.is_set()
    assert not backup.calls


@pytest.mark.parametrize("parts", [["x" * 65537], ["x"] * 4097])
async def test_replay_limit_does_not_retry_incomplete_text(pair, parts):
    entity, primary, backup = pair

    async def source():
        for part in parts:
            yield part

    async def fail(request):
        assert [p async for p in request.message_gen] == parts
        raise HomeAssistantError("Over replay limit")

    primary.async_stream_tts_audio = fail
    with pytest.raises(HomeAssistantError, match="Over replay limit"):
        await entity.async_stream_tts_audio(TTSAudioRequest("en-US", {}, source()))
    assert not backup.calls


async def test_closed_output_releases_provider_and_input_before_returning(pair):
    entity, primary, backup = pair
    provider_closed, source_closed = asyncio.Event(), asyncio.Event()

    async def source():
        try:
            yield "Play"
            yield " more"
        finally:
            source_closed.set()

    async def stream(request):
        async def chunks():
            try:
                async for part in request.message_gen:
                    yield part.encode()
            finally:
                provider_closed.set()

        return TTSAudioResponse("mp3", chunks())

    primary.async_stream_tts_audio = stream
    result = await entity.async_stream_tts_audio(TTSAudioRequest("en-US", {}, source()))
    assert await anext(result.data_gen) == b"Play"
    await result.data_gen.aclose()
    assert provider_closed.is_set() and source_closed.is_set()
    assert not backup.calls


async def test_close_before_reading_any_audio_releases_the_primed_source(pair):
    entity, primary, _ = pair
    closed = asyncio.Event()

    async def source():
        try:
            yield "Hello"
        finally:
            closed.set()

    async def provider(request):
        async def chunks():
            yield (await anext(request.message_gen)).encode()

        return TTSAudioResponse("mp3", chunks())

    primary.async_stream_tts_audio = provider
    result = await entity.async_stream_tts_audio(TTSAudioRequest("en-US", {}, source()))
    await result.data_gen.aclose()
    assert closed.is_set()
