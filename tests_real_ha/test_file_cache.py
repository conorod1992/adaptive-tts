"""Exercise Home Assistant's actual TTS cache loader, memory and disk indexes."""

import asyncio
from pathlib import Path

import pytest
from homeassistant.components import tts

from custom_components.adaptive_tts.const import CONF_BACKUP
from tests_real_ha.providers import BACKUP, PRIMARY
from tests_real_ha.test_voice_lifecycle import audio, get, set_voice, speak


async def cache_files(hass, manager):
    return await hass.async_add_executor_job(
        lambda: set(Path(manager.cache_dir).iterdir())
    )


async def cold_start(hass, entry, manager):
    """Reload the integration and rebuild Core's indexes from the disk files."""
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await hass.config_entries.async_reload(entry.entry_id)
    manager.mem_cache.clear()
    manager.file_cache.clear()
    await manager.async_init_cache()
    return get(hass, entry)


@pytest.mark.parametrize("selection", ["route", "persistent", "backup"])
async def test_file_cache_survives_reload_and_unrelated_failures(
    hass, wrapper, selection
):
    entry, sources = wrapper
    primary = sources[PRIMARY]
    if selection == "route":
        hass.states.async_set("input_boolean.night", "on")
    if selection == "backup":
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_BACKUP: BACKUP}
        )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    if selection == "persistent":
        await set_voice(hass, entity, "until_changed")

    manager = hass.data[tts.DATA_TTS_MANAGER]
    manager.use_file_cache = True
    expected = b"default" if selection == "backup" else b"soft"
    for index in range(10):
        assert await speak(hass, entity, f"Keep {index}") == expected
    await hass.async_block_till_done(wait_background_tasks=True)
    files = await cache_files(hass, manager)
    assert len(files) == len(manager.file_cache) == 10
    assert len(primary.calls) == 10
    entity = await cold_start(hass, entry, manager)
    for index in range(10):
        assert await speak(hass, entity, f"Keep {index}") == expected
    assert len(primary.calls) == 10

    primary.rejected.add(expected.decode())
    fallback = b"piper" if selection == "backup" else b"default"
    assert await speak(hass, entity, "Retry only me") == fallback
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await cache_files(hass, manager) == files
    primary.rejected.clear()
    before = len(primary.calls)
    for index in range(10):
        assert await speak(hass, entity, f"Keep {index}") == expected
    assert len(primary.calls) == before
    assert await speak(hass, entity, "Retry only me") == expected
    assert len(primary.calls) == before + 1
    entity = await cold_start(hass, entry, manager)
    assert len(manager.file_cache) == 11
    assert await speak(hass, entity, "Retry only me") == expected
    assert len(primary.calls) == before + 1


async def test_pending_override_and_outage_do_not_leave_unusable_files(hass, wrapper):
    entry, sources = wrapper
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BACKUP: BACKUP}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    manager = hass.data[tts.DATA_TTS_MANAGER]
    manager.use_file_cache = True
    await set_voice(hass, entity)
    assert await speak(hass, entity) == b"soft"
    sources[PRIMARY]._attr_available = False
    assert await speak(hass, entity) == b"piper"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not await cache_files(hass, manager)
    sources[PRIMARY]._attr_available = True
    assert await speak(hass, entity) == b"default"


async def test_late_fallback_cannot_overwrite_newer_healthy_result(hass, wrapper):
    """Simulate memory and URL eviction while the backup is still synthesizing."""
    entry, sources = wrapper
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BACKUP: BACKUP}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    manager = hass.data[tts.DATA_TTS_MANAGER]
    manager.use_file_cache = True
    started, resume = asyncio.Event(), asyncio.Event()

    async def stalled(*_args):
        started.set()
        await resume.wait()
        return "mp3", b"backup"

    sources[BACKUP].async_get_tts_audio = stalled
    sources[PRIMARY].rejected.add("default")
    first = tts.async_create_stream(hass, entity.entity_id)
    first.async_set_message("Race")
    try:
        async with asyncio.timeout(5):
            await started.wait()
            manager.mem_cache.clear()
            manager.token_to_stream.pop(first.token)
            sources[PRIMARY].rejected.clear()
            assert await speak(hass, entity, "Race") == b"default"
    finally:
        resume.set()
    assert await audio(first) == b"backup"
    assert await audio(first) == b"backup"  # A second listener keeps the same result.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(manager.mem_cache) == len(manager.file_cache) == 1
    assert len(await cache_files(hass, manager)) == 1
    entity = await cold_start(hass, entry, manager)
    assert await speak(hass, entity, "Race") == b"default"
    assert len(sources[PRIMARY].calls) == 2


async def test_cache_depends_on_winning_audio_only(hass, wrapper):
    from custom_components.adaptive_tts.const import (
        CONF_ROUTING_RULES,
        CONF_SPEECH_SETTINGS,
    )
    from tests_real_ha.providers import rule
    from tests_real_ha.test_controls import configure

    entry, sources = wrapper
    hass.states.async_set("input_boolean.night", "on")
    entity = get(hass, entry)
    assert await speak(hass, entity) == b"soft"
    for routes in [
        [rule(name="Renamed")],
        [rule(id="first", enabled=False), rule()],
        [rule(), rule(id="second", voice="other")],
    ]:
        entity = await configure(
            hass,
            entry,
            **{
                CONF_ROUTING_RULES: routes,
                CONF_BACKUP: BACKUP,
                CONF_SPEECH_SETTINGS: {"backup_voices": {"en-US": "other"}},
            },
        )
        assert await speak(hass, entity) == b"soft"
        assert len(sources[PRIMARY].calls) == 1
    entity = await configure(hass, entry, **{CONF_ROUTING_RULES: [rule(speed=0.8)]})
    assert await speak(hass, entity) == b"soft"
    assert len(sources[PRIMARY].calls) == 2
