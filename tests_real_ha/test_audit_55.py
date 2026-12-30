"""Regression tests for concurrent speech, stream health and cooldowns."""

import asyncio

import pytest
from homeassistant.components.tts import (
    TTSAudioRequest,
    TTSAudioResponse,
    async_create_stream,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.adaptive_tts.const import (
    CONF_BACKUP,
    CONF_SPEECH_SETTINGS,
    DOMAIN,
)
from tests_real_ha.providers import BACKUP, PRIMARY
from tests_real_ha.test_controls import configure
from tests_real_ha.test_voice_lifecycle import audio, set_voice, speak


async def pair(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(
        hass,
        entry,
        **{CONF_BACKUP: BACKUP, CONF_SPEECH_SETTINGS: {"first_audio_timeout": 1}},
    )
    sources[PRIMARY].rejected.add("default")
    for text in ("One", "Two"):
        assert await speak(hass, entity, text) == b"piper"
    assert entity.status.cooling("primary")
    return entity, sources


async def test_slow_working_backup_survives_primary_cooldown(hass, wrapper):
    entity, sources = await pair(hass, wrapper)
    original = sources[BACKUP].async_get_tts_audio

    async def slow(*args):
        await asyncio.sleep(1.25)
        return await original(*args)

    sources[BACKUP].async_get_tts_audio = slow
    assert await speak(hass, entity, "Third") == b"piper"


async def test_rename_preserves_primary_cooldown(hass, wrapper):
    entity, sources = await pair(hass, wrapper)
    since = entity.status.current["backup_since"]
    retry = entity.status.current["retry_at"]
    hass.config_entries.async_update_entry(wrapper[0], title="New name")
    await hass.async_block_till_done()
    assert await speak(hass, entity, "Third") == b"piper"
    assert len(sources[PRIMARY].calls) == 2
    assert entity.status.current["backup_since"] == since
    assert entity.status.current["retry_at"] == retry
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"{wrapper[0].entry_id}_provider_failed"
    )
    assert issue.translation_placeholders["name"] == "New name"


async def test_repeated_interrupted_streams_record_provider_failure(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})

    async def stream(request):
        async def chunks():
            yield b"start"
            raise ConnectionError()

        return TTSAudioResponse("mp3", chunks())

    sources[PRIMARY].async_supports_streaming_input = lambda: True
    sources[PRIMARY].async_stream_tts_audio = stream
    for _ in range(2):
        with pytest.raises(HomeAssistantError):
            await entity.async_get_tts_audio("Partial", "en-US", {})
    assert entity.status.last_error["reason"] == "Audio stream interrupted"
    assert entity.status.current["primary_error"]
    assert ir.async_get(hass).async_get_issue(
        DOMAIN, f"{entry.entry_id}_provider_failed"
    )
    assert not sources[BACKUP].calls
    assert await speak(hass, entity, "New message") == b"piper"


async def test_slow_default_survives_rejected_rule_cooldown(hass, wrapper):
    entity = await configure(
        hass, wrapper[0], **{CONF_SPEECH_SETTINGS: {"first_audio_timeout": 1}}
    )
    source = wrapper[1][PRIMARY]
    hass.states.async_set("input_boolean.night", "on")
    source.rejected.add("soft")
    original = source.async_get_tts_audio

    async def slow(message, language, options):
        if options.get("voice") == "default":
            await asyncio.sleep(1.25)
        return await original(message, language, options)

    source.async_get_tts_audio = slow
    for i in range(3):
        assert await speak(hass, entity, str(i)) == b"default", i


async def test_required_override_does_not_share_rule_fallback(hass, wrapper):
    entry, sources = wrapper
    hass.states.async_set("input_boolean.night", "on")
    entity = await configure(
        hass, entry, **{CONF_SPEECH_SETTINGS: {"override_failure": "require_voice"}}
    )
    source = sources[PRIMARY]
    source.rejected.add("soft")
    original = source.async_get_tts_audio
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(message, language, options):
        if options["voice"] == "soft":
            entered.set()
            await release.wait()
        return await original(message, language, options)

    source.async_get_tts_audio = slow
    async with asyncio.timeout(5):
        first = async_create_stream(hass, entity.entity_id, "en-US", {})
        first.async_set_message("Identical")
        await entered.wait()
        await set_voice(hass, entity, "until_changed")
        assert entity.resolve_request("en-US", {}).reason == "Persistent override"
        second = async_create_stream(hass, entity.entity_id, "en-US", {})
        second.async_set_message("Identical")
        release.set()
        assert await audio(first) == b"default"
        with pytest.raises(HomeAssistantError):
            await audio(second)


async def test_required_voice_keeps_healthy_cache_separate(hass, wrapper):
    entry, sources = wrapper
    hass.states.async_set("input_boolean.night", "on")
    entity = await configure(
        hass, entry, **{CONF_SPEECH_SETTINGS: {"override_failure": "require_voice"}}
    )
    assert await speak(hass, entity) == b"soft"
    await set_voice(hass, entity, "until_changed")
    assert await speak(hass, entity) == b"soft"
    assert await speak(hass, entity) == b"soft"
    await entity.async_clear_voice_override()
    assert await speak(hass, entity) == b"soft"
    assert len(sources[PRIMARY].calls) == 2


async def test_backup_failure_can_still_probe_cooling_primary(hass, wrapper):
    entity, sources = await pair(hass, wrapper)
    sources[PRIMARY].rejected.clear()
    sources[BACKUP].rejected.add("piper")
    assert await speak(hass, entity, "Probe") == b"default"
    assert len(sources[BACKUP].calls) == 3
    assert not entity.status.current["primary_error"]
    assert not entity.status.current["backup_since"]


@pytest.mark.parametrize("disconnect", [True, False])
async def test_incomplete_input_or_listener_disconnect_is_neutral(
    hass, wrapper, disconnect
):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})

    async def message():
        yield "First sentence."
        raise ValueError("Text source stopped")

    async def stream(request):
        async def chunks():
            async for part in request.message_gen:
                yield part.encode()

        return TTSAudioResponse("mp3", chunks())

    sources[PRIMARY].async_supports_streaming_input = lambda: True
    sources[PRIMARY].async_stream_tts_audio = stream
    for _ in range(2):
        result = await entity.async_stream_tts_audio(
            TTSAudioRequest("en-US", {}, message())
        )
        assert await anext(result.data_gen) == b"First sentence."
        if disconnect:
            await result.data_gen.aclose()
        else:
            with pytest.raises(ValueError, match="Text source stopped"):
                await anext(result.data_gen)
    assert not entity.status.last_error
    assert not entity.status.current["primary_error"]
    assert not sources[BACKUP].calls
