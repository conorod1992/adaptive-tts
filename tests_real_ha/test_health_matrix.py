"""Cross-check first-audio deadlines against later routing and status."""

import asyncio

import pytest

from custom_components.adaptive_tts.const import CONF_BACKUP
from tests_real_ha.providers import BACKUP, PRIMARY
from tests_real_ha.test_controls import advance, configure
from tests_real_ha.test_voice_lifecycle import speak


@pytest.mark.parametrize("sdk_timeout", [False, True])
@pytest.mark.parametrize("night", [False, True])
async def test_long_delay_does_not_divert_short_speech(
    hass, wrapper, monkeypatch, night, sdk_timeout
):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    if night:
        hass.states.async_set("input_boolean.night", "on")
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.02)
    calls = []

    async def delayed(message, language, options):
        calls.append(message)
        if len(message) >= 500:
            if sdk_timeout:
                raise TimeoutError
            await asyncio.Event().wait()
        return "mp3", options["voice"].encode()

    sources[PRIMARY].async_get_tts_audio = delayed
    async with asyncio.timeout(4):
        for i in range(2):
            assert await speak(hass, entity, str(i) * 500) == b"piper"
        assert set(entity.status.current["retry_at"]) == {"long:primary"}
        assert "long messages" in entity.status.current["primary_error"]
        assert await speak(hass, entity, "Go") == (b"soft" if night else b"default")
        before = len(calls)
        assert await speak(hass, entity, "x" * 501) == b"piper"
        assert len(calls) == before
        entity.status.retry()
        assert await speak(hass, entity, "y" * 501) == b"piper"
        assert len(calls) > before


@pytest.mark.parametrize("backup", [True, False])
@pytest.mark.parametrize(
    "fault", ["stall", "refused", "cloud", "network", "credentials", "wrapped"]
)
async def test_rule_retry_evidence(hass, wrapper, monkeypatch, backup, fault):
    entry, sources = wrapper
    entity = await configure(hass, entry, **({CONF_BACKUP: BACKUP} if backup else {}))
    hass.states.async_set("input_boolean.night", "on")
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.02)
    calls = []

    class VoiceReturnError(Exception):
        pass

    async def selective(message, language, options):
        if options["voice"] == "soft":
            calls.append(message)
            if fault == "stall":
                await asyncio.Event().wait()
            if fault == "network":
                raise ConnectionError
            if fault == "cloud":
                raise VoiceReturnError
            if fault == "wrapped":
                raise VoiceReturnError from ConnectionError()
            err = RuntimeError()
            err.status_code = 403
            if fault == "credentials":
                err.body = {"code": "invalid_api_key"}
            raise err
        return "mp3", b"default"

    sources[PRIMARY].async_get_tts_audio = selective
    async with asyncio.timeout(4):
        for message in ["First", "Second", "Third"]:
            assert await speak(hass, entity, message) == b"default"
    status = entity.status.current
    assert not status["rule_errors"]
    assert not status["primary_error"]
    if fault in ("network", "credentials", "wrapped"):
        assert len(calls) == 3
        assert not status["retry_at"]
    else:
        assert len(calls) == 2
        assert next(iter(status["retry_labels"].values())).startswith("1. Night")
        entity.status.retry()
        assert not entity.status.current["retry_at"]


async def test_slow_batch_rule_no_backup(hass, wrapper, monkeypatch):
    entry, sources = wrapper
    entity = await configure(hass, entry)
    hass.states.async_set("input_boolean.night", "on")
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.05)

    async def slow(message, language, options):
        await asyncio.sleep(0.075)
        return "mp3", options["voice"].encode()

    sources[PRIMARY].async_get_tts_audio = slow
    assert await speak(hass, entity, "Quiet") == b"soft"
    assert not entity.status.last_error


async def test_quiet_recovery_does_not_claim_active_failover(hass, wrapper, freezer):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    sources[PRIMARY].rejected.add("default")
    for message in ("First", "Second"):
        assert await speak(hass, entity, message) == b"piper"
    previous = entity.status.current["last_backup_at"]
    assert entity.status.current["backup_since"]
    sources[PRIMARY].rejected.clear()
    await advance(hass, freezer, 6 * 3600)
    assert not entity.status.current["backup_since"]
    assert entity.status.current["recovery_pending"]
    assert entity.status.current["last_backup_at"] == previous
    assert len(sources[PRIMARY].calls) == 2
    assert await speak(hass, entity, "Third") == b"default"
    assert not entity.status.current["recovery_pending"]
    assert entity.status.current["last_backup_at"] == previous
