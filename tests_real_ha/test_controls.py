"""2.5 controls exercised through the real HA services and web socket API."""

import asyncio
from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.components.tts import Voice
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.adaptive_tts.const import (
    CONF_BACKUP,
    CONF_ROUTING_RULES,
    CONF_SPEECH_SETTINGS,
    CONF_UNDERLYING_TTS_ENTITY,
    DOMAIN,
)
from custom_components.adaptive_tts.settings import speech_settings
from tests_real_ha.providers import BACKUP, PRIMARY, rule
from tests_real_ha.test_voice_lifecycle import get, set_voice, speak


async def configure(hass, entry, **opts):
    hass.config_entries.async_update_entry(entry, options={**entry.options, **opts})
    await hass.async_block_till_done()
    return get(hass, entry)


async def advance(hass, freezer, seconds):
    freezer.move_to(dt_util.utcnow() + timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_expiry_preserves_persistent_and_newer_claim(hass, wrapper, freezer):
    entry, _ = wrapper
    entity = get(hass, entry)
    await set_voice(hass, entity, "until_changed", voice="other")
    for bad in (0, 86401, 1.6, True):
        with pytest.raises(vol.Invalid):
            await set_voice(hass, entity, expires_in=bad)
    await set_voice(hass, entity, expires_in=60)
    assert entity.status.current["next_request"]["until"]
    await advance(hass, freezer, 30)
    await set_voice(hass, entity, expires_in=90)
    await advance(hass, freezer, 40)
    assert entity.next_voice_override.voice == "soft"
    await advance(hass, freezer, 51)
    assert not entity.next_voice_override
    assert entity.status.current["next_request"] is None
    assert await speak(hass, entity) == b"other"
    await set_voice(hass, entity, expires_in=30)
    assert await speak(hass, entity) == b"soft"
    await advance(hass, freezer, 31)
    assert await speak(hass, entity) == b"other"
    with pytest.raises(HomeAssistantError):
        await set_voice(hass, entity, "until_changed", expires_in=1)


async def test_repeated_override_rejection_retries_and_repairs(hass, wrapper):
    entry, sources = wrapper
    entity = get(hass, entry)
    await set_voice(hass, entity, "until_changed")
    source = sources[PRIMARY]
    source.rejected.add("soft")
    issues = ir.async_get(hass)
    key = f"{entry.entry_id}_override_failed"
    assert await speak(hass, entity) == b"default"
    assert not issues.async_get_issue(DOMAIN, key)
    assert await speak(hass, entity, "Again") == b"default"
    assert issues.async_get_issue(DOMAIN, key)
    assert entity.persistent_voice_override.voice == "soft"
    error = entity.status.current["last_error"]
    assert error["provider"] == PRIMARY
    assert error["recovered_by"] == PRIMARY
    assert error["recovery"] == "Provider default"
    source.rejected.clear()
    assert await speak(hass, entity) == b"default"
    assert issues.async_get_issue(DOMAIN, key)
    entity.status.retry()
    assert await speak(hass, entity) == b"soft"
    assert not issues.async_get_issue(DOMAIN, key)


async def test_require_voice_never_uses_backup_or_normal_voice(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP,
            CONF_SPEECH_SETTINGS: {"override_failure": "require_voice"},
        },
    )
    await set_voice(hass, entity, "until_changed")
    sources[PRIMARY].rejected.add("soft")
    with pytest.raises(HomeAssistantError):
        await entity.async_get_tts_audio("Quiet", "en-US", {})
    assert len(sources[PRIMARY].calls) == 1
    assert not sources[BACKUP].calls
    sources[PRIMARY]._attr_available = False
    with pytest.raises(HomeAssistantError):
        await entity.async_get_tts_audio("Quiet", "en-US", {})
    assert (
        entity.status.current["last_error"]["reason"] == "Primary provider unavailable"
    )
    assert not sources[BACKUP].calls
    assert entity.persistent_voice_override.voice == "soft"


async def test_backup_voices_by_resolved_locale_and_default_retry(hass, wrapper):
    entry, sources = wrapper
    backup = sources[BACKUP]
    backup._attr_supported_languages = ["en-GB", "de-DE"]
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP,
            CONF_SPEECH_SETTINGS: {
                "backup_voices": {"en-GB": "soft", "de-DE": "other"}
            },
        },
    )
    sources[PRIMARY]._attr_available = False
    assert await speak(hass, entity, language="en-US") == b"soft"
    assert (
        entity.status.current["last_error"]["reason"] == "Primary provider unavailable"
    )
    assert entity.status.current["last_error"]["recovered_by"] == BACKUP
    assert await speak(hass, entity, language="de-DE") == b"other"
    backup.rejected.add("soft")
    assert await speak(hass, entity) == b"piper"
    backup.voices.remove("other")
    assert await speak(hass, entity, language="de-DE") == b"piper"


async def test_transient_and_repeated_rule_failures_are_distinct(
    hass, wrapper, freezer
):
    entry, sources = wrapper
    hass.states.async_set("input_boolean.night", "on")
    entity = get(hass, entry)
    provider = sources[PRIMARY]
    original = provider.async_get_tts_audio

    async def fail(message, language, options):
        if options["voice"] == "soft":
            if message == "...":
                return None, None
            raise RuntimeError("Private token, do not expose this or the input")
        return await original(message, language, options)

    provider.async_get_tts_audio = fail
    assert await speak(hass, entity, "...") == b"default"
    assert entity.status.current["last_error"]["reason"] == "No audio returned"
    assert not entity.status.current["rule_errors"]
    assert await speak(hass, entity, "Private message") == b"default"
    assert "Private" not in str(entity.status.current)
    assert not entity.status.current["rule_errors"]
    assert await speak(hass, entity, "More") == b"default"
    assert entity.status.current["rule_errors"]
    await advance(hass, freezer, 301)
    assert not entity.status.current["rule_errors"]


async def test_equivalent_backup_locale_wins_over_different_accent(hass, wrapper):
    entry, sources = wrapper
    sources[BACKUP]._attr_supported_languages = ["en-GB", "en_US"]
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP,
            CONF_SPEECH_SETTINGS: {
                "backup_voices": {"en-GB": "soft", "en_US": "other"}
            },
        },
    )
    sources[PRIMARY]._attr_available = False
    assert await speak(hass, entity, language="en-US") == b"other"
    assert sources[BACKUP].calls[-1][1] == "en_US"
    # A provider changing the spelling of a locale need not lose its voice.
    sources[BACKUP]._attr_supported_languages = ["en-GB", "en-US"]
    assert await speak(hass, entity, language="en-US") == b"other"
    sources[BACKUP].rejected.add("other")
    assert await speak(hass, entity, language="en-US") == b"piper"


async def test_transport_failure_does_not_flag_a_valid_rule(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    hass.states.async_set("input_boolean.night", "on")

    async def offline(*_args):
        raise HomeAssistantError("Private provider response") from ConnectionError(
            "Do not expose transport details"
        )

    sources[PRIMARY].async_get_tts_audio = offline
    for text in ("One", "Two"):
        assert await speak(hass, entity, text) == b"piper"
    status = entity.status.current
    assert not status["rule_errors"]
    assert status["last_error"]["reason"] == "Provider connection failed"
    assert status["last_error"]["recovered_by"] == BACKUP
    assert "transport details" not in str(status)


async def test_short_provider_dropout_never_raises_issue(hass, wrapper, freezer):
    entry, sources = wrapper
    key = f"{entry.entry_id}_missing_provider"
    provider = sources[PRIMARY]
    provider._attr_available = False
    hass.states.async_set(PRIMARY, "unavailable")
    await hass.async_block_till_done()
    await advance(hass, freezer, 150)
    assert not ir.async_get(hass).async_get_issue(DOMAIN, key)
    provider._attr_available = True
    hass.states.async_set(PRIMARY, "idle")
    await hass.async_block_till_done()
    await advance(hass, freezer, 60)
    assert not ir.async_get(hass).async_get_issue(DOMAIN, key)


async def test_readded_provider_follows_future_rename(hass, wrapper):
    entry, sources = wrapper
    registry = er.async_get(hass)
    hass.states.async_remove(PRIMARY)
    registry.async_remove(PRIMARY)
    await hass.async_block_till_done()
    new = registry.async_get_or_create(
        "tts", "fixture", "replacement", suggested_object_id="primary"
    )
    assert new.entity_id == PRIMARY
    hass.states.async_set(PRIMARY, "idle")
    await hass.async_block_till_done()
    sources["tts.changed"] = sources.pop(PRIMARY)
    registry.async_update_entity(PRIMARY, new_entity_id="tts.changed")
    await hass.async_block_till_done()
    assert get(hass, entry).underlying_entity_id == "tts.changed"


async def test_entry_title_and_preserved_user_names(hass, wrapper):
    entry, _ = wrapper
    entity = get(hass, entry)
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
    )
    select = registry.async_get_entity_id("select", DOMAIN, f"{entry.entry_id}_voice")
    device_id = registry.async_get(entity.entity_id).device_id
    await set_voice(hass, entity)
    hass.config_entries.async_update_entry(entry, title="Upstairs")
    await hass.async_block_till_done()
    assert get(hass, entry) is entity
    assert entity.next_voice_override.voice == "soft"
    assert dr.async_get(hass).async_get(device_id).name == "Upstairs"
    for key in (sensor, select, entity.entity_id):
        assert "Upstairs" in hass.states.get(key).name
        assert registry.async_get(key).device_id == device_id
        assert (
            registry.async_get(key).original_name.casefold()
            == hass.states.get(key).name.casefold()
        )
    registry.async_update_entity(sensor, name="My name")
    dr.async_get(hass).async_update_device(device_id, name_by_user="My speaker")
    hass.config_entries.async_update_entry(entry, title="Office")
    await hass.async_block_till_done()
    assert registry.async_get(sensor).name == "My name"
    assert registry.async_get(sensor).original_name == "Office active voice"
    assert dr.async_get(hass).async_get(device_id).name_by_user == "My speaker"
    assert entity.name == "Office"


async def test_upgrade_preserves_registry_and_area(hass, wrapper):
    """Simulate 2.4 registry rows with no parent device and a saved voice."""
    entry, sources = wrapper
    entity = get(hass, entry)
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    ids = [
        entity.entity_id,
        registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
        ),
        registry.async_get_entity_id("select", DOMAIN, f"{entry.entry_id}_voice"),
    ]
    original = [registry.async_get(k).id for k in ids]
    old = registry.async_get(ids[0]).device_id
    area = ar.async_get(hass).async_create("Kitchen")
    await set_voice(hass, entity, "until_changed")
    assert await hass.config_entries.async_unload(entry.entry_id)
    for k in ids:
        registry.async_update_entity(k, device_id=None)
    hass.config_entries.async_update_entry(entry, minor_version=1)
    sources[PRIMARY].async_get_supported_voices = lambda language: [
        Voice("soft", "Whisper"),
        Voice("default", "Default"),
    ]
    devices.async_remove_device(old)
    registry.async_update_entity(ids[0], area_id=area.id)
    registry.async_update_entity(ids[2], name="Favourite")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [registry.async_get(k).id for k in ids] == original
    assert registry.async_get(ids[2]).name == "Favourite"
    assert len({registry.async_get(k).device_id for k in ids}) == 1
    assert devices.async_get(registry.async_get(ids[0]).device_id).area_id == area.id
    assert get(hass, entry).persistent_voice_override.voice == "soft"
    assert await speak(hass, get(hass, entry)) == b"soft"
    assert entry.minor_version == 2
    assert hass.states.get(ids[2]).state == "en-US · soft"
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": ids[2], "option": "en-US · default"},
        blocking=True,
    )
    assert get(hass, entry).persistent_voice_override.voice == "default"


async def test_filter_voice_names_and_legacy_id_choice(hass, wrapper):
    entry, sources = wrapper
    provider = sources[PRIMARY]
    provider.async_get_supported_voices = lambda lang: [
        Voice("v1", "Rachel"),
        Voice("v2", "Alex"),
        Voice("v3", "Alex"),
    ]
    entity = await configure(
        hass, entry, **{CONF_SPEECH_SETTINGS: {"select_languages": ["de-DE"]}}
    )
    select = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{entry.entry_id}_voice"
    )
    options = hass.states.get(select).attributes["options"]
    assert set(options) == {
        "Automatic",
        "de-DE · Rachel",
        "de-DE · Alex (v2)",
        "de-DE · Alex (v3)",
    }
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select, "option": "de-DE · Rachel"},
        blocking=True,
    )
    assert entity.persistent_voice_override.voice == "v1"
    assert entity.status.current["voice_name"] == "Rachel"
    assert entity.status.current["persistent"]["voice_name"] == "Rachel"
    sensor = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
    )
    assert hass.states.get(sensor).state == "Rachel"
    assert hass.states.get(sensor).attributes["voice"] == "v1"
    # Hiding a language must neither drop the active voice nor expose its ID.
    await configure(
        hass, entry, **{CONF_SPEECH_SETTINGS: {"select_languages": ["en-US"]}}
    )
    assert hass.states.get(select).state == "de-DE · Rachel"
    assert "de-DE · Alex (v2)" not in hass.states.get(select).attributes["options"]
    await configure(hass, entry, **{CONF_SPEECH_SETTINGS: {"use_voice_ids": True}})
    assert "en-US · v1" in hass.states.get(select).attributes["options"]
    assert hass.states.get(select).state == "de-DE · v1"


async def test_status_subscription_and_simulator_without_sensor(
    hass, wrapper, hass_ws_client
):
    entry, sources = wrapper
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
    )
    registry.async_update_entity(sensor, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    hass.states.async_set("input_boolean.night", "on")
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP,
            CONF_ROUTING_RULES: [
                rule(match_language="en", respect_voice=True),
                rule(id="second", match_language="de", voice="other"),
            ],
        },
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "adaptive_tts/subscribe_status", "entity_id": entity.entity_id}
    )
    reply = await client.receive_json()
    assert reply["success"]
    assert (await client.receive_json())["event"]["rule_id"] == "night"
    await set_voice(hass, entity, voice="other")
    async with asyncio.timeout(3):
        event = await client.receive_json()
        assert event["event"]["next_request"]["voice"] == "other"
    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": reply["id"]}
    )
    assert (await client.receive_json())["success"]

    async def simulate(**settings):
        await client.send_json_auto_id(
            {
                "type": "adaptive_tts/simulate",
                "entity_id": entity.entity_id,
                "language": "en-US",
                **settings,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        return response["result"]

    assert (await simulate())["selection"]["reason"] == "Next request"
    assert (await simulate(override="none"))["selection"]["rule_id"] == "night"
    assert (await simulate(override="none", language="de-DE"))["selection"][
        "rule_id"
    ] == "second"
    result = await simulate(override="none", requested_voice="default")
    assert result["selection"]["reason"] == "Requested voice"
    assert not result["warning"]
    assert (await simulate(override="none", requested_voice="bogus"))["warning"]
    assert result["backup"]["voice"] == "piper"
    assert "explicit voice" in result["rules"][0]["reason"]
    custom = await simulate(override="custom", override_voice="soft")
    assert custom["selection"]["voice"] == "soft"
    assert entity.next_voice_override.voice == "other"
    assert not entity.persistent_voice_override
    assert not sources[PRIMARY].calls and not sources[BACKUP].calls


async def test_websocket_settings_validate_and_detect_stale_drafts(
    hass, wrapper, hass_ws_client
):
    entry, _ = wrapper
    client = await hass_ws_client(hass)
    original = speech_settings(entry)

    async def save(**fields):
        await client.send_json_auto_id(
            {
                "type": "adaptive_tts/routing_save",
                "entity_id": get(hass, entry).entity_id,
                "rules": [rule()],
                "base_settings": original,
                "settings": fields,
            }
        )
        return await client.receive_json()

    for bad in [
        {"first_audio_timeout": 0},
        {"first_audio_timeout": 121},
        {"first_audio_timeout": 1.6},
        {"first_audio_timeout": True},
        {"override_failure": "bad"},
        {"backup_voices": {"de": "x"}},
    ]:
        assert not (await save(**bad))["success"]
    assert (await save(first_audio_timeout=3, override_failure="require_voice"))[
        "success"
    ]
    await hass.async_block_till_done()
    assert get(hass, entry).first_audio_timeout == 3
    assert not (await save(first_audio_timeout=10))["success"]
    assert speech_settings(entry)["override_failure"] == "require_voice"


async def test_duplicate_names_distinguish_invalid_voices(hass, wrapper):
    entry, _ = wrapper
    entity = await configure(
        hass,
        entry,
        **{
            CONF_ROUTING_RULES: [
                rule(id="first", voice="unknown"),
                rule(id="second", voice="removed"),
            ]
        },
    )
    assert list(entity.status.current["rule_errors"]) == ["1. Night", "2. Night"]


async def test_options_form_preserves_same_backup_and_resets_replaced_voices(
    hass, wrapper
):
    entry, _ = wrapper
    preferences = {"backup_voices": {"en-US": "soft"}, "first_audio_timeout": 5}
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, CONF_BACKUP: BACKUP},
        options={**entry.options, CONF_SPEECH_SETTINGS: preferences},
    )
    await hass.async_block_till_done()
    for backup in (BACKUP, None):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        user_input = {CONF_UNDERLYING_TTS_ENTITY: PRIMARY}
        if backup:
            user_input[CONF_BACKUP] = backup
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()
        assert result["type"] == "create_entry"
        settings = speech_settings(entry)
        assert settings["backup_voices"] == (
            preferences["backup_voices"] if backup else {}
        )
        assert settings["first_audio_timeout"] == 5


async def test_same_requested_and_manual_voice_use_a_distinct_normal_retry(
    hass, wrapper
):
    entry, sources = wrapper
    entity = get(hass, entry)
    await set_voice(hass, entity, expires_in=30)
    sources[PRIMARY].rejected.add("soft")
    assert (
        await speak(hass, entity, options={"voice": "soft", "speed": 0.9}) == b"default"
    )
    assert [opts for _, _, opts in sources[PRIMARY].calls] == [
        {"voice": "soft", "speed": 0.9},
        {"voice": "default", "speed": 0.9},
    ]
    assert entity.next_voice_override is None


async def test_replaced_overrides_do_not_inherit_pending_failures(hass, wrapper):
    entry, sources = wrapper
    entity = get(hass, entry)
    await set_voice(hass, entity, "until_changed")
    started, resume = asyncio.Event(), asyncio.Event()
    source = sources[PRIMARY]
    original = source.async_get_tts_audio
    source.rejected.update({"soft", "other"})

    async def delayed(message, language, options):
        if options["voice"] == "soft":
            started.set()
            await resume.wait()
        return await original(message, language, options)

    source.async_get_tts_audio = delayed
    old = asyncio.create_task(speak(hass, entity, "Before"))
    try:
        async with asyncio.timeout(5):
            await started.wait()
            await set_voice(hass, entity, "until_changed", voice="other")
    finally:
        resume.set()
    assert await old == b"default"
    assert await speak(hass, entity, "After") == b"default"
    issues = ir.async_get(hass)
    key = f"{entry.entry_id}_override_failed"
    assert not issues.async_get_issue(DOMAIN, key)
    assert await speak(hass, entity, "After again") == b"default"
    assert issues.async_get_issue(DOMAIN, key)
    await entity.async_clear_voice_override()
    assert not issues.async_get_issue(DOMAIN, key)


async def test_backoff_recovery_and_retry(hass, wrapper, freezer, hass_ws_client):
    entry, sources = wrapper
    entity = await configure(hass, entry, **{CONF_BACKUP: BACKUP})
    source = sources[PRIMARY]
    source.rejected.add("default")
    issues = ir.async_get(hass)
    key = f"{entry.entry_id}_provider_failed"
    assert await speak(hass, entity, "1") == b"piper"
    assert not issues.async_get_issue(DOMAIN, key)
    assert entity.status.current["last_backup_at"]
    assert not entity.status.current["backup_since"]
    assert await speak(hass, entity, "2") == b"piper"
    since = entity.status.current["backup_since"]
    assert since
    assert issues.async_get_issue(DOMAIN, key)
    assert await speak(hass, entity, "3") == b"piper"
    assert entity.status.current["backup_since"] == since
    assert len(source.calls) == 2
    await advance(hass, freezer, 181)
    assert not entity.status.cooling("primary")
    assert not entity.status.current["backup_since"]
    assert entity.status.current["recovery_pending"]
    assert await speak(hass, entity, "4") == b"piper"
    assert len(source.calls) == 3
    await advance(hass, freezer, 181)
    assert entity.status.cooling("primary")
    source.rejected.clear()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "adaptive_tts/retry_primary", "entity_id": entity.entity_id}
    )
    assert (await client.receive_json())["success"]
    assert len(source.calls) == 3
    assert await speak(hass, entity, "5") == b"default"
    assert not entity.status.current["backup_since"]
    assert not issues.async_get_issue(DOMAIN, key)


@pytest.mark.parametrize("default_rule", [True, False])
async def test_failing_provider_without_backup_still_speaks_on_recovery(
    hass, wrapper, default_rule
):
    entry, sources = wrapper
    entity = get(hass, entry)
    source = sources[PRIMARY]
    if default_rule:
        hass.states.async_set("input_boolean.night", "on")
        entity = await configure(
            hass, entry, **{CONF_ROUTING_RULES: [rule(voice="default")]}
        )
        assert entity.resolve_request("en-US", {}).rule
    source.rejected.add("default")
    key = f"{entry.entry_id}_provider_failed"
    for _ in range(2):
        with pytest.raises(HomeAssistantError):
            await entity.async_get_tts_audio("Hello", "en-US", {})
    assert ir.async_get(hass).async_get_issue(DOMAIN, key)
    source.rejected.clear()
    assert await speak(hass, entity) == b"default"
    assert not ir.async_get(hass).async_get_issue(DOMAIN, key)


async def test_rule_cooldown_does_not_cache_fallback(hass, wrapper, freezer):
    entry, sources = wrapper
    entity = get(hass, entry)
    hass.states.async_set("input_boolean.night", "on")
    source = sources[PRIMARY]
    source.rejected.add("soft")
    for message in ("first", "second", "third"):
        assert await speak(hass, entity, message) == b"default"
    assert len(source.calls) == 5
    source.rejected.clear()
    await advance(hass, freezer, 181)
    assert await speak(hass, entity, "third") == b"soft"
    assert not entity.status.current["rule_errors"]


async def test_filter_mismatch_and_blocked_override(hass, wrapper):
    entry, sources = wrapper
    entity = await configure(
        hass,
        entry,
        **{
            CONF_SPEECH_SETTINGS: {
                "select_languages": ["fr-FR"],
                "override_failure": "require_voice",
            }
        },
    )
    select = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{entry.entry_id}_voice"
    )
    assert "en-US · soft" in hass.states.get(select).attributes["options"]
    await set_voice(hass, entity, "until_changed")
    sources[PRIMARY].voices.remove("soft")
    entity.status.refresh()
    assert entity.status.current["blocked"]
    assert ir.async_get(hass).async_get_issue(
        DOMAIN, f"{entry.entry_id}_blocked_override"
    )


@pytest.mark.parametrize(
    "case", ["missing", "incompatible", "strict", "duplicate", "broken", "none"]
)
async def test_no_deadline_without_a_distinct_alternative(
    hass, wrapper, monkeypatch, case
):
    entry, sources = wrapper
    source = sources[PRIMARY]
    backup = sources[BACKUP]
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP if case not in ("none", "duplicate") else None,
            CONF_ROUTING_RULES: [rule(voice="default")],
            CONF_SPEECH_SETTINGS: {"override_failure": "require_voice"},
        },
    )
    if case == "strict":
        await set_voice(hass, entity, "until_changed")
    elif case == "duplicate":
        hass.states.async_set("input_boolean.night", "on")
    elif case == "missing":
        backup._attr_available = False
    elif case == "incompatible":
        backup._attr_supported_languages = ["fr-FR"]
    elif case == "broken":
        backup._attr_supported_languages = None
    original = source.async_get_tts_audio

    async def slow(*args):
        await asyncio.sleep(0.06)
        return await original(*args)

    source.async_get_tts_audio = slow
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.02)
    assert await speak(hass, entity) == (b"soft" if case == "strict" else b"default")
    assert len(source.calls) == 1
    assert not backup.calls


@pytest.mark.parametrize("styled", [True, False])
async def test_matching_rule_and_caller_voice_retry_default(hass, wrapper, styled):
    """The ordinary pipeline may request the same rejected voice as a rule."""
    entry, sources = wrapper
    entity = get(hass, entry)
    hass.states.async_set("input_boolean.night", "on")
    source = sources[PRIMARY]
    if styled:
        entity = await configure(
            hass, entry, **{CONF_ROUTING_RULES: [rule(style="soft")]}
        )
    source.rejected.add("soft")
    assert (
        await speak(hass, entity, options={"voice": "soft", "speed": 0.9}) == b"default"
    )
    assert [opts for _, _, opts in source.calls] == [
        *([{"voice": "soft", "speed": 0.9, "style": "soft"}] if styled else []),
        {"voice": "soft", "speed": 0.9},
        {"voice": "default", "speed": 0.9},
    ]


@pytest.mark.parametrize("required", [True, False])
async def test_one_rejected_voice_does_not_disable_primary(hass, wrapper, required):
    """A bad automation or required override should not divert other requests."""
    entry, sources = wrapper
    entity = await configure(
        hass,
        entry,
        **{
            CONF_BACKUP: BACKUP,
            CONF_SPEECH_SETTINGS: {"override_failure": "require_voice"},
        },
    )
    sources[PRIMARY].rejected.add("soft")
    if required:
        await set_voice(hass, entity, "until_changed")
    for _ in range(2):
        if required:
            with pytest.raises(HomeAssistantError):
                await entity.async_get_tts_audio("Quiet", "en-US", {})
        else:
            assert await entity.async_get_tts_audio(
                "Test", "en-US", {"voice": "soft"}
            ) == ("mp3", b"piper")
    if required:
        assert not sources[BACKUP].calls
        assert ir.async_get(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_override_failed"
        )
        await entity.async_clear_voice_override()
    assert await speak(hass, entity, "Unrelated announcement") == b"default"
    assert not ir.async_get(hass).async_get_issue(
        DOMAIN, f"{entry.entry_id}_provider_failed"
    )


@pytest.mark.parametrize("stage", ["tts", "companions", "after"])
async def test_provider_appearing_during_setup(hass, wrapper, monkeypatch, stage):
    entry, sources = wrapper
    entity_id = get(hass, entry).entity_id
    assert await hass.config_entries.async_unload(entry.entry_id)
    source = sources[PRIMARY]
    source._attr_available = False
    hass.states.async_set(PRIMARY, "unavailable")
    forward = hass.config_entries.async_forward_entry_setups

    def recover():
        source._attr_available = True
        hass.states.async_set(PRIMARY, "idle")

    async def delayed(item, platforms):
        result = await forward(item, platforms)
        if item is entry and stage == ("tts" if "tts" in platforms else "companions"):
            recover()
        return result

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", delayed)
    assert await hass.config_entries.async_setup(entry.entry_id)
    if stage == "after":
        recover()
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_active_voice"
    )
    select = registry.async_get_entity_id("select", DOMAIN, f"{entry.entry_id}_voice")
    assert hass.states.get(entity_id).state != "unavailable"
    assert hass.states.get(sensor).state == "default"
    assert "en-US · soft" in hass.states.get(select).attributes["options"]
    assert not source.calls
