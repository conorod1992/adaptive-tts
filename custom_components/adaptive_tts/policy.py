"""Policy lifetime between Home Assistant's stream preparation and synthesis."""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from weakref import ref

from .const import SCOPE_NEXT_REQUEST
from .routing import RoutingVoice

if TYPE_CHECKING:
    from .tts import AdaptiveTTSEntity

LONG_MESSAGE_CHARS = 500


def message_scope(message: str) -> str:
    """Classify a completed message once, before choosing a provider."""
    return "long" if len(message) >= LONG_MESSAGE_CHARS else "short"


@dataclass(frozen=True, slots=True)
class VoiceOverride:
    """An explicit override. A token identifies a particular one-shot claim."""

    voice: str
    language: str | None = None
    token: str | None = None
    until: datetime | None = None


@dataclass(frozen=True, slots=True)
class PolicySnapshot:
    """The provider, policy and defaults used by a single cache lookup."""

    underlying_entity_id: str
    backup: str | None
    defaults: dict[str, Any]
    routes: tuple[RoutingVoice, ...]
    override_scope: str | None
    voice_override: VoiceOverride | None
    require_voice: bool
    backup_voices: dict[str, str]
    primary_key: str
    available: bool

    def cache_key(self, nonce: str, catalog: tuple = ()) -> str:
        """Persistent cache identity depends on speech settings, not write time."""
        override = self.voice_override
        data = {
            "primary": self.underlying_entity_id,
            "backup": self.backup,
            "available": self.available,
            "defaults": self.defaults,
            "identity": self.primary_key,
            "require_voice": self.require_voice,
            "backup_voices": self.backup_voices,
            "catalog": catalog,
            "routes": [asdict(route) for route in self.routes],
            "override": (override.language, override.voice) if override else None,
        }
        if self.override_scope == SCOPE_NEXT_REQUEST:
            # Concurrent streams must never reuse a one-shot cache entry.
            data["request"] = nonce
        return "adaptive-v4:" + json.dumps(
            data, sort_keys=True, separators=(",", ":"), default=str
        )


@dataclass(frozen=True, slots=True)
class ResolvedRequest:
    """One validated attempt. Only provider-owned options reach synthesis."""

    underlying_entity_id: str
    language: str
    options: dict[str, Any]
    reason: str
    rule: RoutingVoice | None = None
    override_token: str | None = None
    deferred: bool = field(default=False, compare=False)


@dataclass(slots=True, eq=False)
class PreparedPolicy:
    """Bind policy once, when HA has text, before it looks up cached audio.

    Core 2026.8-2027.1 shallow-copies default options at Assist turn start.
    For complete text it stringifies option values to build the cache key
    when async_set_message runs. Streamed text has no reusable key, so its
    first synthesis call binds instead. Never re-evaluate after binding.
    Keep the provider pair fixed even across a config-entry reload.
    """

    owner: ref[AdaptiveTTSEntity]
    initial: PolicySnapshot
    nonce: str = field(default_factory=lambda: secrets.token_hex(12))
    bound: PolicySnapshot | None = None
    actual: ResolvedRequest | None = None
    catalog: tuple | None = None
    key: str | None = None
    preview_scope: str | None = None

    def bind(self) -> PolicySnapshot:
        if self.bound is None:
            owner = self.owner()
            if (
                owner is not None
                and owner.provider_ids
                == (self.initial.underlying_entity_id, self.initial.backup)
                and not owner.retired
            ):
                self.bound = owner._current_policy_snapshot()
            else:
                self.bound = self.initial
        return self.bound

    def __str__(self) -> str:
        policy = self.bind()
        if self.catalog is None:
            owner = self.owner()
            self.catalog = owner.cache_catalog(policy) if owner else ()
            if owner and (selected := owner.cache_request(self, policy)):
                # Core shares in-flight results before an eventual fallback
                # can be detached. Isolate requests that forbid that fallback.
                strict = policy.require_voice and policy.voice_override is not None
                prefix = "adaptive-v5-required:" if strict else "adaptive-v5:"
                self.key = prefix + json.dumps(
                    (
                        policy.primary_key,
                        selected.language,
                        selected.options,
                        self.nonce
                        if policy.override_scope == SCOPE_NEXT_REQUEST
                        else None,
                    ),
                    sort_keys=True,
                    separators=(",", ":"),
                    default=str,
                )
        return self.key or policy.cache_key(self.nonce, self.catalog)
