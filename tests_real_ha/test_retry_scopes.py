"""Cross-request failure accounting, recovery and override isolation."""

import asyncio
from datetime import timedelta

import pytest
from homeassistant.components.tts import TTSAudioResponse, async_create_stream
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.adaptive_tts.const import (
    CONF_BACKUP,
    CONF_SPEECH_SETTINGS,
    DOMAIN,
)
from custom_components.adaptive_tts.preview import create_preview
from tests_real_ha.providers import BACKUP, PRIMARY
from tests_real_ha.test_controls import advance, configure
from tests_real_ha.test_voice_lifecycle import set_voice, speak


class Refused(Exception):
    def __init__(self, status):
        self.status_code = status


def issue(hass, entry, key="provider_failed"):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_{key}")


@pytest.mark.parametrize("size", [40, 600])
async def test_live_and_complete_never_share_delay(hass, wrapper, monkeypatch, size):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.04)
    calls = []
    stalled = True

    async def stream(request):
        message = "".join([part async for part in request.message_gen])
        calls.append(message)
        if stalled:
            await asyncio.Event().wait()

        async def chunks():
            yield b"primary"

        return TTSAudioResponse("mp3", chunks())

    sources[PRIMARY].async_supports_streaming_input = lambda: True
    sources[PRIMARY].async_stream_tts_audio = stream

    async def live():
        async def text():
            yield "x" * size

        result = async_create_stream(hass, entity.entity_id, "en-US", {})
        result.async_set_message_stream(text())
        return b"".join([chunk async for chunk in result.async_stream_result()])

    async with asyncio.timeout(5):
        for _ in range(6):
            assert await live() == b"piper"
        assert len(calls) == 2
        assert set(entity.status.current["retry_at"]) == {"stream:primary"}
        assert "live replies" in issue(hass, entry).translation_placeholders["details"]
        stalled = False
        assert await speak(hass, entity, "Go") == b"primary"
        assert await speak(hass, entity, "Y" * 501) == b"primary"
        assert (
            await create_preview(
                hass, {"engine_id": entity.entity_id, "message": "Preview"}
            )
        )["underlying_entity_id"] == PRIMARY
        assert await live() == b"piper"
        assert len(calls) == 5
        entity.status.retry()
        assert issue(hass, entry)
        assert await live() == b"primary"
        assert not issue(hass, entry)


@pytest.mark.parametrize("fault", [401, 429, "network", "timeout", "quota"])
async def test_sparse_outage_and_failed_probes(hass, wrapper, freezer, fault):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    source = sources[PRIMARY]
    original = source.async_get_tts_audio
    calls = []

    async def fail(*args):
        calls.append(1)
        if fault == "timeout":
            raise TimeoutError
        if fault == "network":
            raise ConnectionError
        if fault == "quota":
            error = Refused(402)
            error.body = {"code": "insufficient_quota"}
            raise error
        raise Refused(fault)

    source.async_get_tts_audio = fail
    assert await speak(hass, entity, "One") == b"piper"
    start = entity.status.current["last_backup_at"]
    assert not issue(hass, entry)
    await advance(hass, freezer, 600)
    assert await speak(hass, entity, "Two") == b"piper"
    assert issue(hass, entry)
    assert len(calls) == 2
    for i, delay in enumerate((3, 6, 12, 15, 15)):
        status = entity.status.current
        assert status["backup_since"] == start
        details = issue(hass, entry).translation_placeholders["details"]
        assert (
            dt_util.as_local(dt_util.parse_datetime(start)).strftime("%Y-%m-%d %H:%M")
            in details
        )
        retry = next(iter(status["retry_at"].values()))
        assert dt_util.parse_datetime(retry) == dt_util.utcnow() + timedelta(
            minutes=delay
        )
        await advance(hass, freezer, delay * 60 + 1)
        assert not entity.status.current["backup_since"]
        assert entity.status.current["recovery_pending"]
        assert issue(hass, entry)
        assert await speak(hass, entity, f"Probe {i}") == b"piper"
    assert entity.status.current["backup_since"] == start
    assert len(calls) == 7
    source.async_get_tts_audio = original
    entity.status.retry()
    assert await speak(hass, entity, "Recovery") == b"default"
    assert not issue(hass, entry)
    assert not entity.status.current["recovery_pending"]
    source.async_get_tts_audio = fail
    assert await speak(hass, entity, "New failure") == b"piper"
    assert not issue(hass, entry)
    assert not entity.status.current["retry_at"]


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("timed", [True, False])
async def test_refused_override(hass, wrapper, freezer, strict, timed):
    entry, sources = wrapper
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP,
            CONF_SPEECH_SETTINGS: {
                "override_failure": "require_voice" if strict else "continue"
            },
        },
    )
    if timed:
        until = dt_util.utcnow() + timedelta(seconds=90)
        await set_voice(hass, entity, "until", until=until.isoformat())
    else:
        await set_voice(hass, entity, "until_changed")
    calls = []

    async def reject(message, language, options):
        calls.append(options["voice"])
        if options["voice"] == "soft":
            raise Refused(403)
        return "mp3", options["voice"].encode()

    sources[PRIMARY].async_get_tts_audio = reject
    for i in range(3):
        if strict:
            with pytest.raises(HomeAssistantError):
                await entity.async_get_tts_audio(str(i), "en-US", {})
        else:
            assert await speak(hass, entity, str(i)) == b"default"
    assert calls.count("soft") == (3 if strict else 2)
    assert calls.count("default") == (0 if strict else 3)
    assert not sources[BACKUP].calls
    assert issue(hass, entry, "override_failed")
    assert not issue(hass, entry)
    assert entity.persistent_voice_override
    assert entity.status.cooling("persistent") == (not strict)
    if timed:
        await advance(hass, freezer, 91)
        assert not entity.persistent_voice_override
    else:
        await set_voice(hass, entity, "until_changed", voice="other")
    assert not issue(hass, entry, "override_failed")
    assert not entity.status.current["retry_at"]
    assert await speak(hass, entity, "After") == (b"default" if timed else b"other")


async def test_cached_playback_does_not_confirm_recovery(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    assert await speak(hass, entity, "Cached") == b"default"
    sources[PRIMARY].rejected.add("default")
    for message in ("One", "Two"):
        assert await speak(hass, entity, message) == b"piper"
    before = entity.status.current
    assert issue(hass, entry)
    assert await speak(hass, entity, "Cached") == b"default"
    assert len(sources[PRIMARY].calls) == 3
    assert entity.status.current == before
    assert issue(hass, entry)


@pytest.mark.parametrize("status", [401, 403])
async def test_provider_wide_denial_does_not_blame_override(hass, wrapper, status):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    await set_voice(hass, entity, "until_changed")

    async def fail(*args):
        raise Refused(status)

    sources[PRIMARY].async_get_tts_audio = fail
    for message in ("One", "Two"):
        assert await speak(hass, entity, message) == b"piper"
    assert issue(hass, entry)
    assert not issue(hass, entry, "override_failed")
    assert set(entity.status.current["retry_at"]) == {"primary"}


async def test_override_ambiguity_window_and_one_shot(hass, wrapper, freezer):
    entry, sources = wrapper
    entity = await configure(hass, entry)
    await set_voice(hass, entity, "until_changed")
    calls = []

    async def refuse(message, language, options):
        calls.append(options["voice"])
        if options["voice"] == "soft":
            raise Refused(403)
        return "mp3", options["voice"].encode()

    sources[PRIMARY].async_get_tts_audio = refuse
    assert await speak(hass, entity, "One") == b"default"
    await advance(hass, freezer, 301)
    assert await speak(hass, entity, "Two") == b"default"
    assert not issue(hass, entry, "override_failed")
    assert await speak(hass, entity, "Three") == b"default"
    assert issue(hass, entry, "override_failed")
    await set_voice(hass, entity, voice="other")
    assert await speak(hass, entity, "Four") == b"other"
    assert await speak(hass, entity, "Five") == b"default"
    assert calls[-2:] == ["other", "default"]
    await entity.async_clear_voice_override()
    assert not issue(hass, entry, "override_failed")
    assert not entity.status.current["retry_at"]


async def test_strict_change_during_override_cooldown(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    await set_voice(hass, entity, "until_changed")
    sources[PRIMARY].rejected.add("soft")
    for message in ("First", "Second"):
        assert await speak(hass, entity, message) == b"default"
    assert entity.status.cooling("persistent")
    entity = await configure(
        hass, entry, **{CONF_SPEECH_SETTINGS: {"override_failure": "require_voice"}}
    )
    with pytest.raises(HomeAssistantError):
        await entity.async_get_tts_audio("Strict", "en-US", {})
    assert not sources[BACKUP].calls
    assert sources[PRIMARY].calls[-1][2]["voice"] == "soft"
    assert issue(hass, entry, "override_failed")


@pytest.mark.parametrize("size", [499, 500])
async def test_batch_timeout_on_stream_capable_provider(
    hass, wrapper, monkeypatch, size
):
    """Complete input still has a length when Core passes it as a generator."""
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.04)
    calls = []

    async def stream(request):
        text = "".join([part async for part in request.message_gen])
        calls.append(text)
        if len(text) == size:
            await asyncio.Event().wait()

        async def chunks():
            yield b"primary"

        return TTSAudioResponse("mp3", chunks())

    sources[PRIMARY].async_supports_streaming_input = lambda: True
    sources[PRIMARY].async_stream_tts_audio = stream
    async with asyncio.timeout(4):
        for i in range(3):
            assert await speak(hass, entity, str(i) * size) == b"piper"
        assert len(calls) == 2
        expected = "short" if size == 499 else "long"
        assert set(entity.status.current["retry_at"]) == {f"{expected}:primary"}
        assert issue(hass, entry)
        assert (
            await create_preview(
                hass, {"engine_id": entity.entity_id, "message": "P" * size}
            )
        )["underlying_entity_id"] == BACKUP
        assert len(calls) == 2
        assert await speak(hass, entity, "X" * (999 - size)) == b"primary"
        assert issue(hass, entry)


async def test_spaced_failures_reset_on_primary_success(hass, wrapper, freezer):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    source = sources[PRIMARY]
    for i in range(3):
        source.rejected.add("default")
        assert await speak(hass, entity, f"Fail {i}") == b"piper"
        assert not issue(hass, entry)
        await advance(hass, freezer, 600)
        source.rejected.clear()
        assert await speak(hass, entity, f"Good {i}") == b"default"
        assert not entity.status.current["retry_at"]
