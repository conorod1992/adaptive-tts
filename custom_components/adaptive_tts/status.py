"""Live voice selection, dashboard notifications and Home Assistant Repairs."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .policy import ResolvedRequest, VoiceOverride
from .providers import InvalidVoice, route_options, usable, validate_voice
from .routing import language_matches
from .settings import speech_settings

if TYPE_CHECKING:
    from .tts import AdaptiveTTSEntity

_LOGGER = logging.getLogger(__name__)


def voice_name(provider, language, voice):
    if voice and provider:
        try:
            for item in (
                provider.async_get_supported_voices(
                    language or provider.default_language
                )
                or ()
            ):
                if item.voice_id == voice:
                    return item.name or voice
        except Exception:
            pass
    return voice


def describe_request(request: ResolvedRequest, entity) -> dict:
    provider = entity._underlying_for_entity_id(request.underlying_entity_id)
    return {
        "provider": request.underlying_entity_id,
        "voice_name": voice_name(
            provider, request.language, request.options.get("voice")
        ),
        "voice": request.options.get("voice"),
        "language": request.language,
        "reason": request.reason,
        "rule": request.rule.rule_name if request.rule else None,
        "rule_id": request.rule.rule_id if request.rule else None,
        "rule_position": request.rule.position if request.rule else None,
    }


def _override(value: VoiceOverride | None, provider) -> dict | None:
    if value is None:
        return None
    return {
        "voice": value.voice,
        "voice_name": voice_name(provider, value.language, value.voice),
        "language": value.language,
        "until": value.until.isoformat() if value.until else None,
    }


class VoiceStatus:
    """Describe the next default-language request separately from the last synthesis."""

    def __init__(self, entity: AdaptiveTTSEntity, entry: ConfigEntry) -> None:
        self.entity = entity
        self.entry = entry
        self.signal = f"{DOMAIN}_voice_{entry.entry_id}"
        self.last: dict | None = None
        self.last_error: dict | None = None
        self.current: dict = {}
        self._subscriptions = []
        self._issues: dict[str, tuple[str, str]] = {}
        self._failures: dict[str, int] = {}
        self._forget = {}
        self._retry = {}
        self._wake = {}
        self._last_backup_at = None
        self._backup_since = None
        self._primary_errors = {}
        self._missing = {}
        self._confirmed_missing: set[str] = set()
        self._active = False
        self.catalog_version = 0

    async def start(self) -> None:
        self._active = True
        self.refresh()
        router = self.entity._conditional_voice_router
        poll = False
        for checker in router.checkers:
            try:
                if hasattr(checker, "async_track_changes"):
                    cancel = await checker.async_track_changes(self.refresh)
                    if not self._active:
                        cancel()
                        return
                    self._subscriptions.append(cancel)
                poll |= getattr(checker, "needs_polling", True)
            except Exception:
                poll = True
                _LOGGER.debug("Could not track condition changes", exc_info=True)
        if router.tracked_entities:
            self._subscriptions.append(
                async_track_state_change_event(
                    self.entity.hass, router.tracked_entities, self.refresh
                )
            )
        if poll:
            self._subscriptions.append(
                async_track_time_interval(
                    self.entity.hass, self.refresh, timedelta(seconds=30)
                )
            )

    def stop(self, *, replacement=None) -> None:
        self._active = False
        for unsub in self._subscriptions:
            unsub()
        self._subscriptions.clear()
        if replacement is not None:
            # Settings edits and renames rebuild condition listeners, but
            # only changed or deleted rules need a fresh failure history.
            unchanged = {
                f"rule:{route.rule_id}"
                for route in self.entity._conditional_voice_router.routes
                if route in replacement.routes
            }
            for key in list(self._failures):
                base = self._base(key)
                if base.startswith("rule:") and base not in unchanged:
                    self._forget_failure(key)
            return
        for cancel in self._forget.values():
            cancel()
        self._forget.clear()
        self._failures.clear()
        for cancel in self._wake.values():
            cancel()
        self._wake.clear()
        self._retry.clear()
        self._backup_since = None
        for cancel in self._missing.values():
            cancel()
        self._missing.clear()
        self._confirmed_missing.clear()
        for key in list(self._issues):
            self._repair(key, "")

    def _repair(self, key: str, details: str) -> None:
        state = (self.entry.title, details) if details else None
        if self._issues.get(key) == state:
            return
        issue_id = f"{self.entry.entry_id}_{key}"
        if details:
            ir.async_create_issue(
                self.entity.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders={"name": self.entry.title, "details": details},
            )
            self._issues[key] = (self.entry.title, details)
        else:
            ir.async_delete_issue(self.entity.hass, DOMAIN, issue_id)
            self._issues.pop(key, None)

    def _track_missing(self, missing: list[str]) -> None:
        """Only raise Repairs after three continuous minutes per provider."""
        for provider in self._missing.keys() - set(missing):
            self._missing.pop(provider)()
        self._confirmed_missing.intersection_update(missing)
        for provider in missing:
            if provider in self._confirmed_missing or provider in self._missing:
                continue

            @callback
            def confirm(_now, key=provider):
                self._missing.pop(key, None)
                self._confirmed_missing.add(key)
                self.refresh()

            self._missing[provider] = async_track_point_in_utc_time(
                self.entity.hass, confirm, dt_util.utcnow() + timedelta(minutes=3)
            )
        self._repair("missing_provider", ", ".join(sorted(self._confirmed_missing)))

    def _forget_failure(self, key: str) -> None:
        self._primary_errors.pop(key, None)
        self._failures.pop(key, None)
        self._retry.pop(key, None)
        if wake := self._wake.pop(key, None):
            wake()
        if cancel := self._forget.pop(key, None):
            cancel()

    def override_changed(self) -> None:
        self._forget_failure("persistent")

    def failure_key(self, request: ResolvedRequest) -> str | None:
        """A late result must not flag or clear a newer override or edited rule."""
        if request.rule and any(
            route is request.rule
            for route in self.entity._conditional_voice_router.routes
        ):
            return f"rule:{request.rule.rule_id}"
        if (
            request.override_token
            and (current := self.entity.persistent_voice_override)
            and current.token == request.override_token
        ):
            return "persistent"
        return None

    def failed(self, attempt: ResolvedRequest, reason: str) -> dict:
        """Publish only fixed error categories, never exception or message text."""
        self.last_error = {
            "time": dt_util.utcnow().isoformat(),
            "provider": attempt.underlying_entity_id,
            "reason": reason,
            "attempt": attempt.reason,
            "rule_id": attempt.rule.rule_id if attempt.rule else None,
            "recovered_by": None,
        }
        self.refresh()
        return self.last_error

    def cooling(self, key):
        return key in self._retry and dt_util.utcnow() < self._retry[key]

    @staticmethod
    def _base(key):
        return (
            key.split(":", 1)[1]
            if key.startswith(("soft:", "long:", "short:", "stream:"))
            else key
        )

    @staticmethod
    def _suffix(key):
        return {
            "short": " (short messages)",
            "long": " (long messages)",
            "stream": " (live replies)",
        }.get(key.partition(":")[0], "")

    def bypass(self, key, scope="short"):
        return any(self.cooling(k) for k in (key, f"soft:{key}", f"{scope}:{key}"))

    def _success(self, key, scope):
        for k in (key, f"soft:{key}", f"{scope}:{key}"):
            self._forget_failure(k)

    def retry(self):
        # Clearing a delay permits a probe. Keep the Repair until recovery.
        for key in list(self._retry):
            self._retry.pop(key, None)
            if wake := self._wake.pop(key, None):
                wake()
        self.refresh()

    def _count(self, key, *, allow_retry=True):
        count = self._failures.get(key, 0) + 1
        self._forget_failure(key)
        self._failures[key] = count
        now = dt_util.utcnow()
        primary = self._base(key) == "primary"
        if count >= 2 and allow_retry and (not primary or self.entity.provider_ids[1]):
            delay = (3, 6, 12, 15)[min(count - 2, 3)]
            self._retry[key] = now + timedelta(minutes=delay)
            self._wake[key] = async_track_point_in_utc_time(
                self.entity.hass, self.refresh, self._retry[key]
            )
        # Sparse household announcements can be hours apart. Only actual
        # primary success clears outage evidence, never a delay expiring.
        if primary:
            return

        @callback
        def forget(_now):
            self._forget.pop(key, None)
            self._forget_failure(key)
            self.refresh()

        self._forget[key] = async_track_point_in_utc_time(
            self.entity.hass,
            forget,
            self._retry.get(key, now)
            + timedelta(minutes=5 if count < 2 or key == "persistent" else 2),
        )

    def outcome(self, actual, failures, snapshot, scope):
        """Count a provider failure once per message, even after voice retries."""
        if not self._active:
            return
        primary, backup = self.entity.provider_ids
        errors = [
            (r, reason)
            for r, reason in failures
            if r.underlying_entity_id == primary
            and reason
            not in (
                "No audio returned",
                "Primary provider unavailable",
                "Primary provider could not serve request",
            )
        ]
        latency = ("First audio timed out", "Provider timed out")
        ambiguous = ("Provider refused request", "Cloud speech request failed")
        if actual and actual.underlying_entity_id == primary:
            self._backup_since = None
            self._success("primary", scope)
            for attempt, reason in errors:
                if not (key := self.failure_key(attempt)):
                    continue
                if reason == "Speech generation failed" or (
                    key == "persistent" and reason in ambiguous
                ):
                    self._count(key)
                elif attempt.rule and (
                    reason == "First audio timed out" or reason in ambiguous
                ):
                    # Only the selected route failed. Avoid a broken-rule
                    # Repair on inconclusive evidence, even after a retry.
                    prefix = scope if reason in latency else "soft"
                    self._count(f"{prefix}:{key}")
        else:
            if actual and actual.underlying_entity_id == backup:
                self._last_backup_at = dt_util.utcnow()
                self._backup_since = self._backup_since or self._last_backup_at
            for attempt, reason in reversed(errors):
                ordinary = (
                    attempt.reason == "Provider default"
                    or attempt.options == snapshot.defaults
                )
                if reason in latency:
                    if not ordinary and reason == "First audio timed out":
                        continue
                    key = f"{scope}:primary"
                elif ordinary or reason not in ("Speech generation failed", *ambiguous):
                    key = "primary"
                else:
                    continue
                self._count(key)
                if self._failures[key] >= 2:
                    self._primary_errors[key] = reason + self._suffix(key)
                break
            else:
                for attempt, reason in errors:
                    if (
                        reason in ("Speech generation failed", *ambiguous)
                        and self.failure_key(attempt) == "persistent"
                        and snapshot.require_voice
                        and actual is None
                    ):
                        # A required override cannot be bypassed. Report the
                        # failed request without claiming the voice is invalid.
                        self._count("persistent", allow_retry=False)
                        break
        self.refresh()

    def record(
        self, request: ResolvedRequest, error: dict | None = None, scope="short"
    ) -> None:
        if key := self.failure_key(request):
            self._success(key, scope)
        if error is not None and error is self.last_error:
            self.last_error = {
                **error,
                "recovered_by": request.underlying_entity_id,
                "recovery": request.reason,
            }
        self.last = describe_request(request, self.entity)
        self.refresh()

    def describe(self, language: str | None = None) -> dict:
        """Expose selection without consuming a pending override or disclosing text."""
        entity = self.entity
        try:
            current = describe_request(entity.resolve_request(language, {}), entity)
        except Exception:
            current = {
                "reason": "Unavailable",
                "provider": entity.underlying_entity_id,
                "voice": None,
                "language": language,
                "rule": None,
            }
        router = entity._conditional_voice_router
        errors = dict(router.errors)
        for route in router.routes:
            if error := router.evaluation_errors.get(route.rule_id):
                errors[route.label] = error
            if self._failures.get(f"rule:{route.rule_id}", 0) >= 2:
                errors[route.label] = "Repeated synthesis failures"
        primary = entity._underlying
        suspended = None
        if usable(primary):
            for route in router.routes:
                try:
                    locales = (
                        [route.language]
                        if route.language
                        else [
                            lang
                            for lang in entity.supported_languages
                            if language_matches(route.match_language, lang)
                        ]
                    )
                    if not locales:
                        raise InvalidVoice("No compatible incoming language")
                    # An incoming-language rule can be valid for just one
                    # locale, even when it differs from the provider default.
                    for index, locale in enumerate(locales, 1):
                        try:
                            route_options(
                                primary, entity.underlying_entity_id, route, locale
                            )
                        except InvalidVoice:
                            if index == len(locales):
                                raise
                        else:
                            break
                except InvalidVoice as err:
                    errors[route.label] = str(err)
                except Exception:
                    errors[route.label] = "Could not read provider settings"
            if override := entity.persistent_voice_override:
                try:
                    validate_voice(
                        primary,
                        entity.underlying_entity_id,
                        override.language,
                        override.voice,
                    )
                except InvalidVoice as err:
                    suspended = str(err)
                except Exception:
                    pass  # Unknown metadata is not evidence that a voice was removed.
        labels = {f"rule:{route.rule_id}": route.label for route in router.routes}
        labels["primary"] = "Primary"
        labels["persistent"] = "Manual override"
        retry_at = {k: v.isoformat() for k, v in self._retry.items() if self.cooling(k)}
        active_backup = (
            entity.provider_ids[1]
            and current["provider"] == entity.provider_ids[1]
            and (not usable(primary) or self.bypass("primary"))
        )
        return {
            **current,
            "last": self.last,
            "last_error": self.last_error,
            "next_request": _override(entity.next_voice_override, primary),
            "persistent": _override(entity.persistent_voice_override, primary),
            "suspended": suspended,
            "blocked": bool(
                suspended
                and speech_settings(self.entry)["override_failure"] == "require_voice"
            ),
            "backup_since": self._backup_since.isoformat()
            if self._backup_since and active_backup
            else None,
            "last_backup_at": self._last_backup_at.isoformat()
            if self._last_backup_at
            else None,
            "recovery_pending": bool(self._backup_since and not active_backup),
            "retry_at": retry_at,
            "retry_labels": {
                k: labels.get(self._base(k), "Rule voice") + self._suffix(k)
                for k in retry_at
            },
            "primary_error": ", ".join(self._primary_errors.values()) or None,
            "rule_errors": errors,
        }

    @callback
    def refresh(self, _now=None, *, catalog_changed=False) -> None:
        if not self._active:
            return
        # Dashboard and Repairs bookkeeping must never interrupt audio or
        # partially publish an otherwise successful multi-entity transaction.
        try:
            self._publish(catalog_changed)
        except Exception:
            _LOGGER.exception(
                "Could not update voice status for %s", self.entry.entry_id
            )

    def _publish(self, catalog_changed: bool) -> None:
        entity = self.entity
        summary = self.describe()
        primary_id, backup_id = entity.provider_ids
        missing = []
        if not usable(entity._underlying):
            missing.append(primary_id)
        if backup_id and not usable(entity.backup):
            missing.append(backup_id)
        self._track_missing(missing)
        self._repair(
            "override_failed",
            "Check the selected voice and provider"
            if self._failures.get("persistent", 0) >= 2 and summary["persistent"]
            else "",
        )
        self._repair(
            "invalid_rules",
            "; ".join(
                f"{name} ({error})" for name, error in summary["rule_errors"].items()
            ),
        )
        self._repair(
            "invalid_override", "" if summary["blocked"] else summary["suspended"] or ""
        )
        self._repair(
            "blocked_override", summary["suspended"] if summary["blocked"] else ""
        )
        details = summary["primary_error"]
        if details and "timed out" in details:
            details += ". Check provider latency and the first audio timeout"
        if details and summary["backup_since"]:
            since = dt_util.as_local(self._backup_since)
            details += f". Using {backup_id} since {since:%Y-%m-%d %H:%M}"
        self._repair("provider_failed", details or "")
        if catalog_changed:
            self.catalog_version += 1
        if catalog_changed or summary != self.current:
            self.current = summary
            async_dispatcher_send(entity.hass, self.signal)
