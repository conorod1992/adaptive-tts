"""Provider capability checks and request resolution."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from homeassistant.components.tts import (
    ATTR_PREFERRED_FORMAT,
    ATTR_PREFERRED_SAMPLE_BYTES,
    ATTR_PREFERRED_SAMPLE_CHANNELS,
    ATTR_PREFERRED_SAMPLE_RATE,
    TextToSpeechEntity,
)
from homeassistant.exceptions import HomeAssistantError

from .const import CACHE_POLICY_OPTION, SCOPE_NEXT_REQUEST
from .policy import PolicySnapshot, ResolvedRequest, VoiceOverride
from .routing import RoutingVoice, language_matches

PREFERRED_OUTPUT_OPTIONS = frozenset(
    {
        ATTR_PREFERRED_FORMAT,
        ATTR_PREFERRED_SAMPLE_RATE,
        ATTR_PREFERRED_SAMPLE_CHANNELS,
        ATTR_PREFERRED_SAMPLE_BYTES,
        # Added to Home Assistant after the oldest supported/tested 2026.8 API.
        # Use the stable option name so importing Adaptive TTS remains compatible.
        "preferred_bitrate",
    }
)


class InvalidVoice(HomeAssistantError):
    """The provider definitively does not support a configured voice."""


def usable(provider: TextToSpeechEntity | None) -> bool:
    try:
        return bool(provider and provider.available)
    except Exception:
        return False


def provider_defaults(provider: TextToSpeechEntity) -> dict[str, Any]:
    """Output conversion and policy markers always belong to the wrapper."""
    return {
        key: value
        for key, value in (provider.default_options or {}).items()
        # OpenAI reads its native format from the merged provider defaults.
        # Caller conversion preferences are still handled exclusively by Core.
        if (key == ATTR_PREFERRED_FORMAT or key not in PREFERRED_OUTPUT_OPTIONS)
        and key != CACHE_POLICY_OPTION
    }


def voice_catalog(provider: TextToSpeechEntity, policy: PolicySnapshot) -> tuple:
    """Track only relevant voices so a missing voice cannot poison later cache hits.

    Core hashes options before telling the wrapper which language it selected.
    Group lookups by output language, including matching locales for rules that
    keep the incoming language. Do not query unrelated voice lists.
    """
    override = policy.voice_override
    if not policy.routes and not override:
        return ()
    languages = provider.supported_languages
    wanted: dict[str, set[str]] = {}
    if override:
        for language in [override.language] if override.language else languages:
            wanted.setdefault(language, set()).add(override.voice)
    for route in policy.routes:
        if route.language:
            wanted.setdefault(route.language, set()).add(route.voice)
        else:
            for language in languages:
                if language_matches(route.match_language, language):
                    wanted.setdefault(language, set()).add(route.voice)

    catalog = []
    for language, ids in sorted(wanted.items()):
        if language not in languages:
            continue
        try:
            voices = provider.async_get_supported_voices(language)
            supported = (
                None
                if voices is None
                else sorted(ids.intersection(item.voice_id for item in voices))
            )
        except Exception:
            supported = "unknown"
        catalog.append((language, supported))
    return sorted(provider.supported_options or []), catalog


def validate_voice(
    provider: TextToSpeechEntity | None,
    provider_id: str,
    language: str | None,
    voice: str,
) -> VoiceOverride:
    """Distinguish unavailable metadata from a confirmed incompatible setting."""
    if not isinstance(voice, str) or not voice.strip():
        raise HomeAssistantError("Voice override must not be empty")
    voice = voice.strip()
    if language is not None:
        if not isinstance(language, str) or not language.strip():
            raise HomeAssistantError("Voice override language must not be empty")
        language = language.strip()
    if not usable(provider):
        raise HomeAssistantError(f"Underlying TTS entity {provider_id} is unavailable")
    try:
        if "voice" not in (provider.supported_options or []):
            raise InvalidVoice(f"{provider_id} does not support voice overrides")
        if language:
            if language not in provider.supported_languages:
                raise InvalidVoice(
                    f"Language '{language}' is not supported by {provider_id}"
                )
            voices = provider.async_get_supported_voices(language)
            if voices is not None and voice not in {item.voice_id for item in voices}:
                raise InvalidVoice(
                    f"Voice '{voice}' is not supported by {provider_id} for {language}"
                )
    except InvalidVoice:
        raise
    except Exception as err:
        raise HomeAssistantError(
            f"Could not read TTS provider metadata from {provider_id}: {err}"
        ) from err
    return VoiceOverride(voice, language)


def route_options(
    provider: TextToSpeechEntity, provider_id: str, route: RoutingVoice, language: str
) -> dict:
    """Apply a route only when all its configured options are supported."""
    validate_voice(provider, provider_id, language, route.voice)
    options = {"voice": route.voice}
    for key in ("style", "speed"):
        if (value := getattr(route, key)) is not None:
            if key not in (provider.supported_options or []):
                raise InvalidVoice(f"{provider_id} does not support {key}")
            options[key] = value
    return options


def primary_requests(
    provider: TextToSpeechEntity,
    snapshot: PolicySnapshot,
    language: str,
    options: Mapping[str, Any],
) -> Iterator[ResolvedRequest]:
    """Offer the selected voice, then distinct ordinary pipeline settings."""
    provider_id = snapshot.underlying_entity_id
    supplied = {
        key: value
        for key, value in options.items()
        if key != CACHE_POLICY_OPTION and key not in PREFERRED_OUTPUT_OPTIONS
    }
    normal = {**snapshot.defaults, **supplied}

    def ordinary(previous: ResolvedRequest | None = None):
        """Keep caller options, but never retry an identical rejected voice."""
        reason = "Requested voice" if supplied.get("voice") else "Provider default"
        if not previous or previous.language != language or previous.options != normal:
            yield ResolvedRequest(provider_id, language, normal, reason)
        # When both selected the same voice, removing just the rule's style
        # or speed may still leave the caller requesting a rejected voice.
        if (
            previous
            and previous.language == language
            and supplied.get("voice")
            and supplied["voice"] == previous.options.get("voice")
            and supplied["voice"] != snapshot.defaults.get("voice")
        ):
            fallback = {
                **snapshot.defaults,
                **{k: v for k, v in supplied.items() if k != "voice"},
            }
            yield ResolvedRequest(provider_id, language, fallback, "Provider default")

    if override := snapshot.voice_override:
        locale = override.language or language
        try:
            validate_voice(provider, provider_id, locale, override.voice)
        except HomeAssistantError:
            if snapshot.require_voice:
                raise
            # A removed persistent voice remains stored and resumes if restored.
        else:
            selected = ResolvedRequest(
                provider_id,
                locale,
                {**normal, "voice": override.voice},
                "Next request"
                if snapshot.override_scope == SCOPE_NEXT_REQUEST
                else "Timed override"
                if override.until
                else "Persistent override",
                override_token=override.token,
            )
            yield selected
            # A rejected manual voice may fall back to ordinary pipeline
            # settings, without unexpectedly selecting another automatic rule.
            if snapshot.require_voice or language not in provider.supported_languages:
                return
            yield from ordinary(selected)
            return
    selected = None
    for route in snapshot.routes:
        if not route.applies(language, bool(supplied.get("voice"))):
            continue
        locale = route.language or language
        try:
            routed = route_options(provider, provider_id, route, locale)
        except HomeAssistantError:
            continue
        selected = ResolvedRequest(
            provider_id, locale, {**normal, **routed}, "Routing rule", route
        )
        yield selected
        break
    if language not in provider.supported_languages:
        raise HomeAssistantError(
            f"Language '{language}' is not supported by {provider_id}"
        )
    yield from ordinary(selected)


def _locale_key(locale: str) -> str:
    """Providers use both BCP 47 hyphens and locale-style underscores."""
    return locale.replace("_", "-").casefold()


def backup_request(
    provider: TextToSpeechEntity,
    provider_id: str,
    language: str,
    voices: Mapping[str, str] | None = None,
) -> ResolvedRequest:
    """Keep the incoming language, accepting a different accent when necessary."""
    languages = provider.supported_languages
    locale = language
    if locale not in languages:
        key = _locale_key(language)
        locale = next((item for item in languages if _locale_key(item) == key), None)
        if not locale:
            base = key.partition("-")[0]
            locale = next(
                (item for item in languages if language_matches(base, item)), None
            )
        if not locale:
            raise HomeAssistantError(
                f"Backup provider {provider_id} does not support {language}"
            )
    defaults = provider_defaults(provider)
    choices = voices or {}
    voice = choices.get(locale) or next(
        (
            value
            for code, value in choices.items()
            if _locale_key(code) == _locale_key(locale)
        ),
        None,
    )
    if voice:
        try:
            validate_voice(provider, provider_id, locale, voice)
        except HomeAssistantError:
            pass  # A stale preference must not disable a healthy backup.
        else:
            defaults["voice"] = voice
    return ResolvedRequest(provider_id, locale, defaults, "Backup provider")
