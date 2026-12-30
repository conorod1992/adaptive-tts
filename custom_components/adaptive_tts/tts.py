"""Adaptive TTS entity platform."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable, Iterator, Mapping
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, override
from weakref import ref

from homeassistant.components import tts
from homeassistant.components.tts import (
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
    TtsAudioType,
    Voice,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .audio import synthesize
from .cache import in_flight_result, isolate_result
from .const import (
    CACHE_POLICY_OPTION,
    CONF_BACKUP,
    CONF_UNDERLYING_TTS_ENTITY,
    DATA_ENTITIES,
    DOMAIN,
    DURATION_NEXT_REQUEST,
    DURATION_UNTIL,
    DURATION_UNTIL_CHANGED,
    SCOPE_ALL,
    SCOPE_NEXT_REQUEST,
    SCOPE_PERSISTENT,
)
from .helpers import device_info, entry_config, get_tts_entity
from .policy import (
    PolicySnapshot,
    PreparedPolicy,
    ResolvedRequest,
    VoiceOverride,
    message_scope,
)
from .providers import (
    PREFERRED_OUTPUT_OPTIONS,
    backup_request,
    primary_requests,
    provider_defaults,
    usable,
    validate_voice,
    voice_catalog,
)
from .routing import ConditionalVoiceRouter, language_matches
from .settings import speech_settings
from .status import VoiceStatus

_LOGGER = logging.getLogger(__name__)
_STORAGE_VERSION = 1


@dataclass(frozen=True, slots=True)
class _VoiceOverrideState:
    """Exact override state used by multi-target transactions."""

    persistent: VoiceOverride | None
    next_request: VoiceOverride | None


def _voice_override_store(
    hass: HomeAssistant, entry: ConfigEntry
) -> Store[dict[str, str | None]]:
    """Return the persistent voice override store for a config entry."""
    return Store(
        hass,
        _STORAGE_VERSION,
        f"{DOMAIN}.voice_override.{entry.entry_id}",
    )


async def async_remove_voice_override_storage(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Remove persistent voice override storage for a deleted config entry."""
    await _voice_override_store(hass, entry).async_remove()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up an Adaptive TTS entity."""
    entity = AdaptiveTTSEntity(entry)
    await entity.async_load_voice_override(hass)
    entities = hass.data[DOMAIN][DATA_ENTITIES]
    entities[entry.entry_id] = entity

    @callback
    def _remove_from_service_map() -> None:
        """Drop rejected or removed entities from the service lookup."""
        if entities.get(entry.entry_id) is entity:
            entities.pop(entry.entry_id, None)

    entity.async_on_remove(_remove_from_service_map)
    try:
        async_add_entities([entity])
    except Exception:
        _remove_from_service_map()
        raise


class AdaptiveTTSEntity(TextToSpeechEntity):
    """A policy-aware wrapper around another TTS entity."""

    _attr_has_entity_name = False
    is_adaptive_tts = True

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the entity."""
        self._entry = entry
        self._attr_device_info = device_info(entry)
        self._last_capabilities: dict[str, Any] = {}
        self._attr_name = entry.title
        self._attr_unique_id = entry.entry_id
        self._persistent_voice_override: VoiceOverride | None = None
        self._next_voice_override: VoiceOverride | None = None
        self._override_store: Store[dict[str, str | None]] | None = None
        self._override_lock = asyncio.Lock()
        self._conditional_voice_router = ConditionalVoiceRouter(entry)
        self._cancel_expiry = None
        self._cancel_next_expiry = None
        self.retired = False
        self.status = VoiceStatus(self, entry)
        self.async_on_remove(self._retire)

    async def async_load_voice_override(self, hass: HomeAssistant) -> None:
        """Load a valid persistent voice override without blocking entity setup."""
        await self._conditional_voice_router.async_setup(hass)
        self._override_store = _voice_override_store(hass, self._entry)
        self._persistent_voice_override = None
        try:
            stored = await self._override_store.async_load()
        except Exception as err:
            _LOGGER.warning(
                "Could not load persistent voice override for %s; "
                "ignoring stored state: %s",
                self._entry.entry_id,
                err,
            )
            return

        if not stored:
            return
        if not isinstance(stored, dict):
            _LOGGER.warning(
                "Discarding malformed persistent voice override for %s",
                self._entry.entry_id,
            )
            await self._async_discard_stored_voice_override("malformed payload")
            return

        voice = stored.get("voice")
        language = stored.get("language")
        token = stored.get("token")
        stored_provider = stored.get("underlying_entity_id")
        if (
            not isinstance(voice, str)
            or not voice.strip()
            or not (language is None or isinstance(language, str))
            or not (token is None or isinstance(token, str))
            or not (stored_provider is None or isinstance(stored_provider, str))
        ):
            _LOGGER.warning(
                "Discarding malformed persistent voice override for %s",
                self._entry.entry_id,
            )
            await self._async_discard_stored_voice_override("malformed fields")
            return

        until = None
        if stored.get("until") is not None:
            value = stored["until"]
            until = dt_util.parse_datetime(value) if isinstance(value, str) else None
            if until is None or until.tzinfo is None or until <= dt_util.utcnow():
                await self._async_discard_stored_voice_override(
                    "expired or invalid deadline"
                )
                return

        current_provider = self._provider_key
        if stored_provider and stored_provider not in (
            current_provider,
            self.underlying_entity_id,
        ):
            _LOGGER.info(
                "Discarding persistent voice override for old TTS provider %s; "
                "Adaptive TTS now wraps %s",
                stored_provider,
                current_provider,
            )
            await self._async_discard_stored_voice_override("provider changed")
            return

        effective_token = token or secrets.token_hex(8)
        self._persistent_voice_override = VoiceOverride(
            voice=voice,
            language=(language or None),
            token=effective_token,
            until=until,
        )
        if not token or stored_provider != current_provider:
            try:
                await self._async_write_persistent_voice_override_locked(
                    self._persistent_voice_override
                )
            except Exception as err:
                _LOGGER.warning(
                    "Could not migrate persistent voice override storage for %s; "
                    "using the loaded override for this session: %s",
                    self._entry.entry_id,
                    err,
                )

    async def _async_discard_stored_voice_override(self, reason: str) -> None:
        """Best-effort remove invalid persisted override state."""
        self._persistent_voice_override = None
        if self._override_store is None:
            return
        try:
            await self._override_store.async_remove()
        except Exception as err:
            _LOGGER.warning(
                "Could not remove discarded persistent voice override for %s (%s): %s",
                self._entry.entry_id,
                reason,
                err,
            )
            try:
                await self._override_store.async_save({})
            except Exception as save_err:
                _LOGGER.error(
                    "Could not neutralize discarded override for %s: %s",
                    self._entry.entry_id,
                    save_err,
                )

    @property
    def persistent_voice_override(self) -> VoiceOverride | None:
        """Return the currently persistent voice override."""
        current = self._persistent_voice_override
        if current and current.until and current.until <= dt_util.utcnow():
            return None
        return current

    @property
    def next_voice_override(self) -> VoiceOverride | None:
        """Return the pending one-shot voice override."""
        value = self._next_voice_override
        if value and value.until and value.until <= dt_util.utcnow():
            return None
        return value

    @property
    def _config(self) -> dict[str, Any]:
        return entry_config(self._entry)

    @property
    def underlying_entity_id(self) -> str:
        """Return the configured underlying TTS entity ID."""
        return self._config[CONF_UNDERLYING_TTS_ENTITY]

    def _underlying_for_entity_id(self, entity_id: str) -> TextToSpeechEntity | None:
        """Resolve a non-recursive TTS entity by ID."""
        if not hasattr(self, "hass"):
            return None
        engine = get_tts_entity(self.hass, entity_id)
        if engine is self or getattr(engine, "is_adaptive_tts", False):
            return None
        return engine

    @property
    def _underlying(self) -> TextToSpeechEntity | None:
        return self._underlying_for_entity_id(self.underlying_entity_id)

    @property
    def provider_ids(self) -> tuple[str, str | None]:
        return self.underlying_entity_id, self._config.get(CONF_BACKUP) or None

    @property
    def first_audio_timeout(self) -> float:
        return speech_settings(self._entry)["first_audio_timeout"]

    @property
    def _provider_key(self) -> str:
        """A registry ID survives an entity rename."""
        return (
            self._config.get(f"{CONF_UNDERLYING_TTS_ENTITY}_registry_id")
            or self.underlying_entity_id
        )

    @property
    def backup(self) -> TextToSpeechEntity | None:
        if backup_id := self.provider_ids[1]:
            return self._underlying_for_entity_id(backup_id)
        return None

    @property
    @override
    def available(self) -> bool:
        return usable(self._underlying) or usable(self.backup)

    def _capability(self, name: str, default: Any) -> Any:
        """Keep the caller's primary contract during a temporary outage.

        Core checks languages and options before invoking synthesis. A local
        backup may speak a different English locale and have no voice option.
        """
        provider = self._underlying
        if usable(provider):
            try:
                value = getattr(provider, name)
                if isinstance(value, list):
                    value = list(value)
                self._last_capabilities[name] = value
                return value
            except Exception:
                _LOGGER.debug("Could not read primary %s", name, exc_info=True)
        backup = self.backup
        if not usable(backup):
            return default
        if name in self._last_capabilities:
            return self._last_capabilities[name]
        for source in (provider, backup):
            if source is not None:
                try:
                    return getattr(source, name)
                except Exception:
                    _LOGGER.debug("Could not read %s", name, exc_info=True)
        return default

    @property
    @override
    def default_language(self) -> str:
        return self._capability("default_language", "") or ""

    @property
    @override
    def supported_languages(self) -> list[str]:
        languages = list(self._capability("supported_languages", []) or [])
        if "supported_languages" not in self._last_capabilities and usable(self.backup):
            # A cold start may precede the primary integration. Preserve matching
            # Assist locales without claiming support for unrelated languages.
            from homeassistant.components import assist_pipeline

            if self.entity_id and assist_pipeline.DOMAIN in self.hass.config.components:
                for pipeline in assist_pipeline.async_get_pipelines(self.hass):
                    locale = pipeline.tts_language
                    if (
                        pipeline.tts_engine == self.entity_id
                        and locale
                        and locale not in languages
                        and any(
                            language_matches(
                                lang.replace("_", "-").split("-")[0], locale
                            )
                            for lang in languages
                        )
                    ):
                        languages.append(locale)
        return languages

    @property
    @override
    def supported_options(self) -> list[str] | None:
        options = self._capability("supported_options", None)
        if "supported_options" not in self._last_capabilities and usable(self.backup):
            # Ignore a pipeline's primary voice when falling back on a cold start.
            options = list(dict.fromkeys([*(options or []), "voice"]))
        if options is None:
            return None
        return [
            name
            for name in options
            if name not in PREFERRED_OUTPUT_OPTIONS and name != CACHE_POLICY_OPTION
        ]

    @property
    @override
    def default_options(self) -> Mapping[str, Any]:
        # Merge provider defaults at resolution time so an explicit voice can
        # be distinguished even if it is identical to the provider default.
        return {
            CACHE_POLICY_OPTION: PreparedPolicy(
                ref(self), self._current_policy_snapshot()
            )
        }

    @callback
    @override
    def async_get_supported_voices(self, language: str) -> list[Voice] | None:
        provider = self._underlying
        return (
            provider.async_get_supported_voices(language) if usable(provider) else None
        )

    @callback
    @override
    def async_supports_streaming_input(self) -> bool:
        provider = self._underlying
        if not usable(provider):
            provider = self.backup
        try:
            return bool(provider and provider.async_supports_streaming_input())
        except Exception:
            return False

    def _current_policy_snapshot(self) -> PolicySnapshot:
        primary_id, backup_id = self.provider_ids
        primary = self._underlying
        available = usable(primary)
        defaults = {}
        if available:
            try:
                defaults = provider_defaults(primary)
            except Exception:
                if not backup_id:
                    raise
                available = False
        override = self.next_voice_override or self.persistent_voice_override
        scope = None
        if override:
            scope = SCOPE_NEXT_REQUEST if self.next_voice_override else SCOPE_PERSISTENT
        routes = tuple(self._conditional_voice_router.matching_voices())
        settings = speech_settings(self._entry)
        return PolicySnapshot(
            primary_id,
            backup_id,
            defaults,
            routes,
            scope,
            override,
            settings["override_failure"] == "require_voice",
            settings["backup_voices"],
            self._provider_key,
            available,
        )

    def cache_request(self, prepared, policy):
        """Hash only effective speech. Healthy hits remain usable during cooldown."""
        stream = in_flight_result(self.hass, prepared)
        if stream is None or self.retired or not policy.available:
            return None
        try:
            return next(
                primary_requests(
                    self._underlying_for_entity_id(policy.underlying_entity_id),
                    policy,
                    stream.language,
                    stream.options,
                ),
                None,
            )
        except Exception:
            return None

    def cache_catalog(self, policy: PolicySnapshot) -> tuple:
        """Fingerprint changing capabilities only for requests using HA's cache."""
        if self.retired:
            return ("retired",)
        if policy.available:
            if not (
                provider := self._underlying_for_entity_id(policy.underlying_entity_id)
            ):
                return ("unavailable",)
            try:
                return voice_catalog(provider, policy)
            except Exception:
                return ("unknown",)
        if policy.backup and (backup := self._underlying_for_entity_id(policy.backup)):
            try:
                return (provider_defaults(backup), list(backup.supported_languages))
            except Exception:
                return ("unknown",)
        return ()

    def _snapshot(self, options: Mapping[str, Any] | None) -> PolicySnapshot:
        prepared = (options or {}).get(CACHE_POLICY_OPTION)
        if prepared is None:
            return self._current_policy_snapshot()
        if not isinstance(prepared, PreparedPolicy):
            raise HomeAssistantError("Invalid Adaptive TTS policy snapshot")
        return prepared.bind()

    def validate_voice_override(
        self, language: str | None, voice: str
    ) -> VoiceOverride:
        return validate_voice(
            self._underlying, self.underlying_entity_id, language, voice
        )

    def _voice_override_state(self) -> _VoiceOverrideState:
        """Capture exact override state while the override lock is held."""
        return _VoiceOverrideState(
            persistent=self._persistent_voice_override,
            next_request=self._next_voice_override,
        )

    def _voice_override_state_with_set(
        self, override: VoiceOverride, duration: str, until: datetime | None = None
    ) -> _VoiceOverrideState:
        """Build desired Set state without publishing it yet."""
        current = self._voice_override_state()
        if duration == DURATION_NEXT_REQUEST:
            if until and (until.tzinfo is None or until <= dt_util.utcnow()):
                raise HomeAssistantError("Choose a future expiration date and time")
            return _VoiceOverrideState(
                persistent=current.persistent,
                next_request=VoiceOverride(
                    voice=override.voice,
                    language=override.language,
                    token=secrets.token_hex(8),
                    until=until,
                ),
            )
        if duration == DURATION_UNTIL:
            if not until or until.tzinfo is None or until <= dt_util.utcnow():
                raise HomeAssistantError("Choose a future expiration date and time")
        elif duration != DURATION_UNTIL_CHANGED or until is not None:
            raise HomeAssistantError("Invalid override duration or expiration")
        existing = current.persistent
        if existing and (existing.voice, existing.language, existing.until) == (
            override.voice,
            override.language,
            until,
        ):
            return current
        return _VoiceOverrideState(
            persistent=replace(override, token=secrets.token_hex(8), until=until),
            next_request=current.next_request,
        )

    def _voice_override_state_with_clear(self, scope: str) -> _VoiceOverrideState:
        """Build desired Clear state without publishing it yet."""
        current = self._voice_override_state()
        return _VoiceOverrideState(
            persistent=(
                None if scope in (SCOPE_ALL, SCOPE_PERSISTENT) else current.persistent
            ),
            next_request=(
                None
                if scope in (SCOPE_ALL, SCOPE_NEXT_REQUEST)
                else current.next_request
            ),
        )

    async def _async_write_persistent_voice_override_locked(
        self, override: VoiceOverride | None
    ) -> None:
        """Persist exact state without publishing in-memory state."""
        if override is None:
            if self._override_store is not None:
                await self._override_store.async_remove()
            return
        if self._override_store is None:
            raise HomeAssistantError(
                "Adaptive TTS voice override storage is unavailable"
            )
        await self._override_store.async_save(
            {
                "underlying_entity_id": self._provider_key,
                **({"until": override.until.isoformat()} if override.until else {}),
                "language": override.language,
                "voice": override.voice,
                "token": override.token,
            }
        )

    def _apply_voice_override_state_locked(self, state: _VoiceOverrideState) -> None:
        """Publish a fully prepared override state without awaiting."""
        if self._persistent_voice_override != state.persistent:
            self.status.override_changed()
        self._persistent_voice_override = state.persistent
        self._next_voice_override = state.next_request
        self._schedule_expiry()
        self.status.refresh()

    async def async_set_voice_override(
        self,
        language: str | None,
        voice: str,
        duration: str,
        until: datetime | None = None,
    ) -> None:
        """Set a one-shot or persistent voice override."""
        override = self.validate_voice_override(language, voice)
        if duration not in (
            DURATION_NEXT_REQUEST,
            DURATION_UNTIL_CHANGED,
            DURATION_UNTIL,
        ):
            raise HomeAssistantError(f"Unsupported voice override duration: {duration}")

        async with self._override_lock:
            original = self._voice_override_state()
            desired = self._voice_override_state_with_set(override, duration, until)
            if original.persistent != desired.persistent:
                await self._async_write_persistent_voice_override_locked(
                    desired.persistent
                )
            self._apply_voice_override_state_locked(desired)

    async def async_clear_voice_override(self, scope: str = SCOPE_ALL) -> None:
        """Clear one-shot and/or persistent voice overrides."""
        if scope not in (SCOPE_ALL, SCOPE_NEXT_REQUEST, SCOPE_PERSISTENT):
            raise HomeAssistantError(f"Unsupported voice override scope: {scope}")

        async with self._override_lock:
            original = self._voice_override_state()
            desired = self._voice_override_state_with_clear(scope)
            if original.persistent != desired.persistent:
                await self._async_write_persistent_voice_override_locked(
                    desired.persistent
                )
            self._apply_voice_override_state_locked(desired)

    def _schedule_expiry(self) -> None:
        if self._cancel_next_expiry:
            self._cancel_next_expiry()
            self._cancel_next_expiry = None
        pending = self._next_voice_override
        if pending and pending.until and not self.retired and self.hass:

            async def expire_next(_now):
                async with self._override_lock:
                    if self._next_voice_override is pending and not self.retired:
                        self._next_voice_override = None
                        self._cancel_next_expiry = None
                        self.status.refresh()

            self._cancel_next_expiry = async_track_point_in_utc_time(
                self.hass, expire_next, pending.until
            )
        if self._cancel_expiry:
            self._cancel_expiry()
            self._cancel_expiry = None
        current = self._persistent_voice_override
        if not current or not current.until or self.retired or not self.hass:
            return

        async def expire(_now) -> None:
            async with self._override_lock:
                if self._persistent_voice_override is not current or self.retired:
                    return
                self._persistent_voice_override = None
                self._cancel_expiry = None
                self.status.override_changed()
                self.status.refresh()
                try:
                    await self._async_write_persistent_voice_override_locked(None)
                except Exception:
                    # Even if the disk is unavailable the timestamp is checked at load.
                    _LOGGER.warning(
                        "Could not remove expired override for %s", self._entry.entry_id
                    )

        self._cancel_expiry = async_track_point_in_utc_time(
            self.hass, expire, current.until
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._schedule_expiry()
        self.refresh_capabilities()
        await self.status.start()

    @callback
    def refresh_capabilities(self) -> None:
        """Remember the contract even if the primary fails before first speech."""
        for name in ("default_language", "supported_languages", "supported_options"):
            self._capability(name, None)

    async def async_update_routing(self) -> None:
        """Compile a replacement before retiring the previous policy."""
        router = ConditionalVoiceRouter(self._entry)
        try:
            await router.async_setup(self.hass)
            if self.retired:
                return
            self.status.stop(replacement=router)
            self._attr_name = self._entry.title
            self._attr_device_info = device_info(self._entry)
            self.async_write_ha_state()
            self._conditional_voice_router.async_unload()
            self._conditional_voice_router = router
            await self.status.start()
            self.status.refresh(catalog_changed=True)
        finally:
            if self._conditional_voice_router is not router:
                router.async_unload()

    def _retire(self) -> None:
        self.retired = True
        if self._cancel_next_expiry:
            self._cancel_next_expiry()
        if self._cancel_expiry:
            self._cancel_expiry()
        self.status.stop()
        self._conditional_voice_router.async_unload()

    def _attempts(
        self, snapshot, language, options, on_unavailable=None, *, scope="short"
    ):
        """Only skip a failing choice when another valid attempt exists."""
        choices = []
        try:
            for candidate in self._candidates(
                snapshot, language, options, on_unavailable
            ):
                # A rule may already specify exactly the ordinary defaults.
                if not any(
                    (c.underlying_entity_id, c.language, c.options)
                    == (
                        candidate.underlying_entity_id,
                        candidate.language,
                        candidate.options,
                    )
                    for c in choices
                ):
                    choices.append(candidate)
        except Exception:
            if not choices:
                raise
        if not choices:
            return
        first = choices[0]
        if self.status.bypass("primary", scope) and any(
            c.underlying_entity_id == snapshot.backup for c in choices
        ):
            choices = [
                replace(c, deferred=True)
                if c.underlying_entity_id != snapshot.backup
                else c
                for c in choices
            ]
            choices.sort(key=lambda c: c.deferred)
        key = self.status.failure_key(first)
        if key and len(choices) > 1 and self.status.bypass(key, scope):
            choices.remove(first)
            choices.append(replace(first, deferred=True))
        yield from choices

    def _candidates(
        self,
        snapshot: PolicySnapshot,
        language: str | None,
        options: Mapping[str, Any] | None,
        on_unavailable: Callable[[str], None] | None = None,
    ) -> Iterator[ResolvedRequest]:
        primary = self._underlying_for_entity_id(snapshot.underlying_entity_id)
        locale = language or self.default_language
        strict = snapshot.require_voice and snapshot.voice_override is not None
        if snapshot.available and usable(primary):
            try:
                offered = False
                for candidate in primary_requests(
                    primary, snapshot, locale, options or {}
                ):
                    offered = True
                    yield candidate
            except Exception as err:
                if not offered and on_unavailable:
                    on_unavailable("Primary provider could not serve request")
                if strict or not snapshot.backup:
                    if isinstance(err, HomeAssistantError):
                        raise
                    raise HomeAssistantError(
                        "Could not read TTS provider metadata"
                    ) from err
        else:
            if on_unavailable:
                on_unavailable("Primary provider unavailable")
            if strict or not snapshot.backup:
                raise HomeAssistantError(
                    f"Underlying TTS entity {snapshot.underlying_entity_id} "
                    "is not available"
                )
        if snapshot.backup and not strict:
            backup = self._underlying_for_entity_id(snapshot.backup)
            if usable(backup):
                attempt = backup_request(
                    backup, snapshot.backup, locale, snapshot.backup_voices
                )
                yield attempt
                if snapshot.backup_voices:
                    standard = backup_request(backup, snapshot.backup, locale)
                    if standard.options != attempt.options:
                        yield standard

    @callback
    def resolve_request(
        self, language: str | None, options: Mapping[str, Any] | None
    ) -> ResolvedRequest:
        """Resolve without consuming a pending voice."""
        snapshot = self._snapshot(options)
        prepared = (options or {}).get(CACHE_POLICY_OPTION)
        scope = prepared.preview_scope if isinstance(prepared, PreparedPolicy) else None
        resolved = next(
            self._attempts(snapshot, language, options, scope=scope or "short"), None
        )
        if resolved is None:
            raise HomeAssistantError("No compatible TTS provider available")
        return resolved

    async def async_resolve_request_for_preflight(
        self, language, options
    ) -> ResolvedRequest:
        return self.resolve_request(language, options)

    async def _synthesize(
        self, request: TTSAudioRequest, *, scope="short"
    ) -> TTSAudioResponse:
        snapshot = self._snapshot(request.options)
        prepared = (request.options or {}).get(CACHE_POLICY_OPTION)
        stream = in_flight_result(self.hass, prepared)
        if snapshot.override_scope == SCOPE_NEXT_REQUEST:
            async with self._override_lock:
                if self.next_voice_override == snapshot.voice_override:
                    self._next_voice_override = None
                    if self._cancel_next_expiry:
                        self._cancel_next_expiry()
                        self._cancel_next_expiry = None
                    self.status.refresh()
                else:
                    # This uniquely keyed request lost a claim. Never consume a
                    # replacement one-shot that belongs to a later request.
                    snapshot = replace(
                        snapshot,
                        voice_override=self.persistent_voice_override,
                        override_scope=SCOPE_PERSISTENT
                        if self.persistent_voice_override
                        else None,
                    )

        failure = None
        failures = []

        def failed(attempt: ResolvedRequest, reason: str) -> None:
            nonlocal failure
            failure = self.status.failed(attempt, reason)
            failures.append((attempt, reason))

        def skipped_primary(reason: str) -> None:
            if failure is None:
                failed(
                    ResolvedRequest(
                        snapshot.underlying_entity_id,
                        request.language,
                        {},
                        "Primary provider",
                    ),
                    reason,
                )

        def finished(actual: ResolvedRequest | None) -> None:
            self.status.outcome(actual, failures, snapshot, scope)
            if actual is not None:
                self.status.record(actual, failure, scope)

        actual, response = await synthesize(
            self._attempts(
                snapshot,
                request.language,
                request.options,
                skipped_primary,
                scope=scope,
            ),
            self._underlying_for_entity_id,
            request.message_gen,
            failed,
            finished,
            self.first_audio_timeout,
        )
        if prepared is not None:
            prepared.actual = actual
            if (
                failure is not None
                or (
                    prepared.key is not None
                    and actual != self.cache_request(prepared, snapshot)
                )
                or prepared.bind().override_scope == SCOPE_NEXT_REQUEST
                or actual.underlying_entity_id == snapshot.backup
                or (
                    prepared.catalog is not None
                    and self.cache_catalog(snapshot) != prepared.catalog
                )
            ):
                isolate_result(self.hass, stream)
        return response

    @override
    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        async def text():
            yield message

        response = await self._synthesize(
            TTSAudioRequest(language, options, text()),
            scope=message_scope(message),
        )
        return response.extension, b"".join([part async for part in response.data_gen])

    @override
    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        prepared = (request.options or {}).get(CACHE_POLICY_OPTION)
        if isinstance(prepared, PreparedPolicy):
            if prepared.preview_scope:
                return await self._synthesize(request, scope=prepared.preview_scope)
            if prepared.key is not None:
                # Core hashes complete messages and passes them in one chunk.
                # Read only that chunk. Forward any additional text lazily
                # in case a future Core changes how it splits cached input.
                source = request.message_gen
                message = await anext(source, "")

                async def complete():
                    async with aclosing(source):
                        yield message
                        async for part in source:
                            yield part

                return await self._synthesize(
                    TTSAudioRequest(request.language, request.options, complete()),
                    scope=message_scope(message),
                )
        return await self._synthesize(request, scope="stream")

    @override
    async def async_speak(
        self,
        media_player_entity_id: list[str],
        message: str,
        cache: bool,
        language: str | None = None,
        options: dict | None = None,
    ) -> None:
        """Give all players the same stream token for one tts.speak action."""
        stream = tts.async_create_stream(self.hass, self.entity_id, language, options)
        stream.use_file_cache = cache
        stream.async_set_message(message)
        await self.hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": media_player_entity_id,
                "media_content_id": stream.media_source_id,
                "media_content_type": "music",
                "announce": True,
            },
            blocking=True,
            context=self._context,
        )
