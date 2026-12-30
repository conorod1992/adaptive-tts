"""Exercise policy changes at the HA service, registry and speech boundaries."""

from datetime import timedelta

import pytest
from homeassistant.components import tts
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
)

from custom_components.adaptive_tts.const import (
    CONF_BACKUP,
    CONF_ROUTING_RULES,
    DATA_ENTITIES,
    DOMAIN,
)
from custom_components.adaptive_tts.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.adaptive_tts.preview import create_preview
from tests_real_ha.providers import BACKUP, PRIMARY, rule


def get(hass, entry):
    return hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]


async def speak(hass, entity, message="Hello", language="en-US", options=None):
    stream = tts.async_create_stream(hass, entity.entity_id, language, options)
    stream.async_set_message(message)
    return await audio(stream)


async def audio(stream):
    return b"".join([x async for x in stream.async_stream_result()])


async def set_voice(hass, entity, duration="next_request", **kw):
    await hass.services.async_call(
        DOMAIN,
        "set_voice_override",
        {
            "entity_id": entity.entity_id,
            "voice": "soft",
            "language": "en-US",
            "duration": duration,
            **kw,
        },
        blocking=True,
    )


@pytest.mark.parametrize("streaming", [False, True])
async def test_assist_prepared_before_tool_call(hass, wrapper, streaming):
    """Late one-shot must beat a cached answer and never leak to the next turn."""
    entry, sources = wrapper
    entity = get(hass, entry)
    source = sources[PRIMARY]
    if streaming:

        async def generate(request):
            async def parts():
                text = "".join([p async for p in request.message_gen])
                yield (
                    await source.async_get_tts_audio(
                        text, request.language, request.options
                    )
                )[1]

            return tts.TTSAudioResponse("mp3", parts())

        source.async_supports_streaming_input = lambda: True
        source.async_stream_tts_audio = generate
    assert await speak(hass, entity) == b"default"
    prepared = tts.async_create_stream(hass, entity.entity_id)
    assert prepared.supports_streaming_input is streaming
    await set_voice(hass, entity)
    if streaming:

        async def text():
            yield "Hel"
            yield "lo"

        prepared.async_set_message_stream(text())
    else:
        prepared.async_set_message("Hello")
    assert await audio(prepared) == b"soft"
    assert entity.next_voice_override is None
    assert await speak(hass, entity) == b"default"
    assert len(source.calls) == 2


async def test_one_speak_action_shares_audio(hass, wrapper):
    entry, sources = wrapper
    entity = get(hass, entry)
    await set_voice(hass, entity)
    played = {}

    async def play(call):
        # The media_source integration passes the identifier without its scheme.
        uri = call.data["media_content_id"]
        assert uri.startswith("media-source://tts/-stream-/")
        media_id = uri.removeprefix("media-source://tts/")
        for target in call.data["entity_id"]:
            played[target] = await tts.async_get_media_source_audio(hass, media_id)

    hass.services.async_register("media_player", "play_media", play)
    players = ["media_player.left", "media_player.right"]
    await hass.services.async_call(
        "tts",
        "speak",
        {
            "entity_id": entity.entity_id,
            "message": "Announcement",
            "media_player_entity_id": players,
            "cache": False,
        },
        blocking=True,
    )
    assert played == {player: ("mp3", b"soft") for player in players}
    assert len(sources[PRIMARY].calls) == 1
    assert await speak(hass, entity, "Announcement") == b"default"


async def test_area_target_dashboard_and_scoped_clear(hass, wrapper):
    entry, _ = wrapper
    entity = get(hass, entry)
    registry = er.async_get(hass)
    area = ar.async_get(hass).async_create("Kitchen")
    device_id = registry.async_get(entity.entity_id).device_id
    dr.async_get(hass).async_update_device(device_id, area_id=area.id)
    registry.async_update_entity(PRIMARY, area_id=area.id)
    sensor = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
    )
    select = registry.async_get_entity_id("select", DOMAIN, f"{entry.entry_id}_voice")
    assert device_id and registry.async_get(select).device_id == device_id
    assert registry.async_get(sensor).device_id == device_id
    assert hass.states.get(sensor).state == "default"
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select, "option": "en-US · other"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "set_voice_override",
        {"area_id": area.id, "language": "en-US", "voice": "soft"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "soft"
    assert hass.states.get(select).state == "en-US · other"
    await hass.services.async_call(
        DOMAIN,
        "clear_voice_override",
        {"area_id": area.id, "scope": "next_request"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "other"
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select, "option": "Automatic"},
        blocking=True,
    )
    hass.states.async_set("input_boolean.night", "on")
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "soft"
    assert hass.states.get(sensor).attributes["rule"] == "Night"


async def test_timed_override_survives_reload_expires_and_stays_expired(
    hass, wrapper, freezer
):
    entry, _ = wrapper
    entity = get(hass, entry)
    until = dt_util.utcnow() + timedelta(minutes=5)
    await set_voice(hass, entity, "until", until=until.isoformat())
    assert await hass.config_entries.async_reload(entry.entry_id)
    entity = get(hass, entry)
    assert entity.persistent_voice_override.until == until
    assert await speak(hass, entity) == b"soft"
    freezer.move_to(until + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert entity.persistent_voice_override is None
    assert await speak(hass, entity) == b"default"
    assert await hass.config_entries.async_reload(entry.entry_id)
    entity = get(hass, entry)
    assert entity.persistent_voice_override is None
    with pytest.raises(HomeAssistantError):
        await set_voice(hass, entity, "until", until=until.isoformat())


async def test_rename_and_repair_recovery(hass, wrapper, freezer):
    entry, sources = wrapper
    entity = get(hass, entry)
    await set_voice(hass, entity, "until_changed")
    source = sources.pop(PRIMARY)
    sources["tts.renamed"] = source
    er.async_get(hass).async_update_entity(PRIMARY, new_entity_id="tts.renamed")
    await hass.async_block_till_done()
    entity = get(hass, entry)
    assert entity.underlying_entity_id == "tts.renamed"
    assert await speak(hass, entity) == b"soft"
    issues = ir.async_get(hass)
    key = f"{entry.entry_id}_missing_provider"
    sources.clear()
    hass.states.async_set("tts.renamed", "unavailable")
    await hass.async_block_till_done()
    assert not issues.async_get_issue(DOMAIN, key)
    freezer.tick(timedelta(minutes=3, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, key)
    sources["tts.renamed"] = source
    hass.states.async_set("tts.renamed", "idle")
    await hass.async_block_till_done()
    assert not issues.async_get_issue(DOMAIN, key)
    source.voices.remove("soft")
    hass.states.async_set("tts.renamed", "changed")
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, f"{entry.entry_id}_invalid_override")
    assert await speak(hass, entity, "Removed") == b"default"
    source.voices.append("soft")
    hass.states.async_set("tts.renamed", "idle")
    await hass.async_block_till_done()
    assert not issues.async_get_issue(DOMAIN, f"{entry.entry_id}_invalid_override")
    assert await speak(hass, entity, "Restored") == b"soft"


async def test_stale_rule_isolated_and_diagnostics_redacted(hass, wrapper):
    entry, _ = wrapper
    invalid = rule(
        id="gone",
        name="Stale",
        conditions=[{"condition": "device", "device_id": "removed"}],
    )
    disabled = {**invalid, "enabled": False, "id": "disabled", "name": "Ignored"}
    good = rule()
    good["conditions"].append(
        {
            "condition": "state",
            "entity_id": "input_boolean.off",
            "state": "on",
            "enabled": False,
        }
    )
    hass.states.async_set("input_boolean.night", "on")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ROUTING_RULES: [invalid, disabled, good]}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    assert await speak(hass, entity) == b"soft"
    assert list(entity.status.current["rule_errors"]) == ["1. Stale"]
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_invalid_rules")
    info = await async_get_config_entry_diagnostics(hass, entry)
    assert info["routing"]["invalid_count"] == 1
    assert "input_boolean" not in str(info)
    assert "Hello" not in str(info)


async def test_language_options_caller_voice_and_cache_recovery(hass, wrapper):
    entry, sources = wrapper
    source = sources[PRIMARY]
    hass.states.async_set("input_boolean.night", "on")
    rules = [rule(match_language="en", speed=0.8, style="soft", respect_voice=True)]
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ROUTING_RULES: rules}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    assert await speak(hass, entity, language="de-DE") == b"default"
    assert source.calls[-1][1] == "de-DE"
    assert await speak(hass, entity, options={"voice": "default"}) == b"default"
    assert await speak(hass, entity, options={"voice": "other"}) == b"other"
    source.rejected.add("soft")
    assert await speak(hass, entity) == b"default"
    assert source.calls[-2][2] == {"voice": "soft", "speed": 0.8, "style": "soft"}
    assert source.calls[-1][2] == {"voice": "default"}
    source.rejected.clear()
    assert await speak(hass, entity) == b"soft"
    before = len(source.calls)
    assert await speak(hass, entity) == b"soft"
    assert len(source.calls) == before
    for _ in range(2):
        await set_voice(hass, entity, "until_changed")
        assert await speak(hass, entity) == b"soft"
    assert len(source.calls) == before + 1


async def test_backup_is_opt_in_and_does_not_pollute_cache_or_preview(hass, wrapper):
    entry, sources = wrapper
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BACKUP: BACKUP}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    source = sources[PRIMARY]
    source.rejected.add("default")
    assert await speak(hass, entity, options={"speed": "fast"}) == b"piper"
    assert sources[BACKUP].calls[-1][2] == {"voice": "piper"}
    result = await create_preview(
        hass, {"engine_id": entity.entity_id, "message": "Test"}
    )
    assert result["underlying_entity_id"] == BACKUP
    assert result["options"]["voice"] == "piper"
    source.rejected.clear()
    assert entity.status.cooling("primary")
    entity.status.retry()
    assert await speak(hass, entity, options={"speed": "fast"}) == b"default"
    sources.pop(PRIMARY)
    hass.states.async_set(PRIMARY, "unavailable")
    await hass.async_block_till_done()
    assert entity.available
    assert await speak(hass, entity) == b"piper"


@pytest.mark.parametrize("selection", ["override", "fixed", "dynamic"])
async def test_removed_and_restored_voice_never_reuses_wrong_audio(
    hass, wrapper, selection
):
    """The same message should follow the current catalog in both directions."""
    entry, sources = wrapper
    entity = get(hass, entry)
    language = "en-US"
    if selection == "override":
        await set_voice(hass, entity, "until_changed")
    else:
        if selection == "dynamic":
            language = "de-DE"
            hass.config_entries.async_update_entry(
                entry,
                options={**entry.options, CONF_ROUTING_RULES: [rule(language=None)]},
            )
        hass.states.async_set("input_boolean.night", "on")
        await hass.async_block_till_done()
    assert await speak(hass, entity, language=language) == b"soft"
    source = sources[PRIMARY]
    source.voices.remove("soft")
    assert await speak(hass, entity, language=language) == b"default"
    assert await speak(hass, entity, "During outage", language) == b"default"
    source.voices.append("soft")
    assert await speak(hass, entity, language=language) == b"soft"
    assert await speak(hass, entity, "During outage", language) == b"soft"


async def test_backup_copes_with_missing_primary_and_different_locale(hass, wrapper):
    """A pipeline's primary voice and locale must not prevent a backup attempt."""
    entry, sources = wrapper
    backup = sources[BACKUP]
    backup._attr_supported_languages = ["en-GB"]
    backup._attr_default_language = "en-GB"
    backup._attr_supported_options = []
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BACKUP: BACKUP}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    await set_voice(hass, entity, "until_changed")
    primary = sources.pop(PRIMARY)
    hass.states.async_set(PRIMARY, "unavailable")
    await hass.async_block_till_done()
    assert await speak(hass, entity, options={"voice": "other"}) == b"piper"
    assert backup.calls == [("Hello", "en-GB", {"voice": "piper"})]
    assert entity.status.current["reason"] == "Backup provider"
    sources[PRIMARY] = primary
    hass.states.async_set(PRIMARY, "idle")
    await hass.async_block_till_done()
    assert await speak(hass, entity, options={"voice": "other"}) == b"soft"


async def test_websocket_preserves_edits_and_rejects_stale_saves(
    hass, wrapper, hass_ws_client
):
    """Exercise provider settings and optimistic concurrency through Core."""
    entry, sources = wrapper
    entity_id = get(hass, entry).entity_id
    client = await hass_ws_client(hass)

    async def save(base, rules, **kwargs):
        await client.send_json_auto_id(
            {
                "type": "adaptive_tts/routing_save",
                "entity_id": entity_id,
                "base_rules": base,
                "rules": rules,
                **kwargs,
            }
        )
        result = await client.receive_json()
        await hass.async_block_till_done()
        return result

    base = [rule()]
    changed = [rule(name="Updated")]
    providers = {
        "primary": PRIMARY,
        "backup": PRIMARY,
        "previous_primary": PRIMARY,
        "previous_backup": None,
    }
    assert not (await save(base, changed, providers=providers))["success"]
    assert entry.options[CONF_ROUTING_RULES] == base
    providers["backup"] = BACKUP
    assert (await save(base, changed, providers=providers))["success"]
    assert get(hass, entry).provider_ids == (PRIMARY, BACKUP)
    assert not (await save(changed, [], providers=providers))["success"]
    assert not (await save(base, []))["success"]
    assert entry.options[CONF_ROUTING_RULES] == changed
    providers.update(primary=BACKUP, backup=None, previous_backup=BACKUP)
    assert (await save(changed, changed, providers=providers))["success"]
    assert get(hass, entry).provider_ids == (BACKUP, None)
    assert await speak(hass, get(hass, entry)) == b"piper"
    assert entry.options[CONF_ROUTING_RULES] == changed
    sources.clear()
    hass.states.async_set(BACKUP, "unavailable")
    await hass.async_block_till_done()
    disabled = [rule(name="Updated", enabled=False)]
    assert (await save(changed, disabled))["success"]
    assert entry.options[CONF_ROUTING_RULES] == disabled
    assert (await save(disabled, []))["success"]
    assert not entry.options.get(CONF_ROUTING_RULES)


async def test_broken_saved_condition_does_not_block_another_rule(
    hass, wrapper, hass_ws_client
):
    entry, _ = wrapper
    broken = rule(
        id="old", conditions=[{"condition": "device", "device_id": "removed"}]
    )
    original = [broken, rule()]
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ROUTING_RULES: original}
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    changed = [broken, rule(name="Renamed")]
    await client.send_json_auto_id(
        {
            "type": "adaptive_tts/routing_save",
            "entity_id": get(hass, entry).entity_id,
            "rules": changed,
            "base_rules": original,
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert entry.options[CONF_ROUTING_RULES] == changed
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_invalid_rules")


async def test_cold_start_only_backup_available(hass, wrapper):
    """Retain the configured Assist locale and ignore a provider-specific voice."""
    from homeassistant.components import assist_pipeline

    entry, sources = wrapper
    entity_id = get(hass, entry).entity_id
    pipeline = assist_pipeline.async_get_pipeline(hass)
    await assist_pipeline.async_update_pipeline(
        hass, pipeline, tts_engine=entity_id, tts_language="en-US", tts_voice="soft"
    )
    sources.pop(PRIMARY)
    sources[BACKUP]._attr_default_language = "en-GB"
    sources[BACKUP]._attr_supported_languages = ["en-GB"]
    sources[BACKUP]._attr_supported_options = []
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BACKUP: BACKUP}
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    assert await speak(hass, entity, options={"voice": "soft"}) == b"piper"
    assert sources[BACKUP].calls[-1][1:] == ("en-GB", {"voice": "piper"})


async def test_dynamic_language_does_not_raise_false_repair(hass, wrapper):
    from homeassistant.components.tts import Voice

    entry, sources = wrapper
    source = sources[PRIMARY]
    source.async_get_supported_voices = lambda locale: (
        [Voice("soft", "Soft")] if locale == "de-DE" else [Voice("default", "Default")]
    )
    hass.states.async_set("input_boolean.night", "on")
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_ROUTING_RULES: [rule(language=None, match_language="de")],
        },
    )
    await hass.async_block_till_done()
    entity = get(hass, entry)
    assert await speak(hass, entity) == b"default"
    assert await speak(hass, entity, language="de-DE") == b"soft"
    assert not entity.status.current["rule_errors"]
    assert not ir.async_get(hass).async_get_issue(
        DOMAIN, f"{entry.entry_id}_invalid_rules"
    )


async def test_test_conditions_ignores_broken_higher_rule(
    hass, wrapper, hass_ws_client
):
    hass.states.async_set("input_boolean.night", "on")
    stale = rule(id="old", conditions=[{"condition": "device", "device_id": "removed"}])
    target = rule()
    target["conditions"].append(
        {
            "enabled": False,
            "condition": "state",
            "entity_id": "input_boolean.off",
            "state": "on",
        }
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "adaptive_tts/routing_test",
            "rules": [stale, target],
            "target_index": 1,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["would_win"]


async def test_sensor_target_cannot_change_voice_indirectly(hass, wrapper):
    entry, _ = wrapper
    sensor = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "set_voice_override",
            {"entity_id": sensor, "voice": "soft", "language": "en-US"},
            blocking=True,
        )
    assert get(hass, entry).next_voice_override is None
