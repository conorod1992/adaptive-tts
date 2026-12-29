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
    async_track_state_change_event,
    async_track_time_interval,
)

from .const import DOMAIN
from .policy import ResolvedRequest, VoiceOverride
from .providers import InvalidVoice, route_options, usable, validate_voice
from .routing import language_matches

if TYPE_CHECKING:
    from .tts import AdaptiveTTSEntity

_LOGGER = logging.getLogger(__name__)


def _describe(request: ResolvedRequest) -> dict:
    return {
        "provider": request.underlying_entity_id,
        "voice": request.options.get("voice"),
        "language": request.language,
        "reason": request.reason,
        "rule": request.rule.rule_name if request.rule else None,
    }


def _override(value: VoiceOverride | None) -> dict | None:
    if value is None:
        return None
    return {
        "voice": value.voice,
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
        self.current: dict = {}
        self._subscriptions = []
        self._issues: dict[str, str] = {}
        self._rejected: dict[str, str] = {}
        self._active = False
        self.catalog_version = 0

    async def start(self) -> None:
        self._rejected.clear()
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

    def stop(self) -> None:
        self._active = False
        for unsub in self._subscriptions:
            unsub()
        self._subscriptions.clear()
        for key in list(self._issues):
            self._repair(key, "")

    def _repair(self, key: str, details: str) -> None:
        if self._issues.get(key, "") == details:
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
            self._issues[key] = details
        else:
            ir.async_delete_issue(self.entity.hass, DOMAIN, issue_id)
            self._issues.pop(key, None)

    def failed(self, attempt: ResolvedRequest) -> None:
        if attempt.rule:
            self._rejected[attempt.rule.rule_name] = "Synthesis failed"
            self.refresh()

    def record(self, request: ResolvedRequest) -> None:
        if request.rule:
            self._rejected.pop(request.rule.rule_name, None)
        self.last = _describe(request)
        self.refresh()

    def describe(self, language: str | None = None) -> dict:
        """Expose selection without consuming a pending override or disclosing text."""
        entity = self.entity
        try:
            current = _describe(entity.resolve_request(language, {}))
        except Exception:
            current = {
                "reason": "Unavailable",
                "provider": entity.underlying_entity_id,
                "voice": None,
                "language": language,
                "rule": None,
            }
        router = entity._conditional_voice_router
        errors = {**router.errors, **router.evaluation_errors, **self._rejected}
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
                    errors[route.rule_name] = str(err)
                except Exception:
                    errors[route.rule_name] = "Could not read provider settings"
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
        return {
            **current,
            "last": self.last,
            "next_request": _override(entity.next_voice_override),
            "persistent": _override(entity.persistent_voice_override),
            "suspended": suspended,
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
        self._repair("missing_provider", ", ".join(missing))
        self._repair(
            "invalid_rules",
            "; ".join(
                f"{name} ({error})" for name, error in summary["rule_errors"].items()
            ),
        )
        self._repair("invalid_override", summary["suspended"] or "")
        if catalog_changed:
            self.catalog_version += 1
        if catalog_changed or summary != self.current:
            self.current = summary
            async_dispatcher_send(entity.hass, self.signal)
