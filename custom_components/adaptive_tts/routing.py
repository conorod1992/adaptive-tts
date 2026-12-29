"""Conditional voice routing for Adaptive TTS."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.condition import (
    ConditionChecker,
    async_extract_entities,
    async_validate_condition_config,
)
from homeassistant.helpers.condition import (
    async_from_config as async_condition_from_config,
)

from .const import (
    CONF_BACKUP,
    CONF_ROUTING_RULES,
    CONF_SPEECH_SETTINGS,
    CONF_UNDERLYING_TTS_ENTITY,
    DATA_ENTITIES,
    DOMAIN,
)
from .helpers import entry_config, provider_errors, provider_options
from .settings import SPEECH_SETTINGS, speech_settings

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RoutingVoice:
    """A condition match, filtered by incoming language at synthesis time."""

    rule_id: str
    rule_name: str
    voice: str
    language: str | None = None
    match_language: str | None = None
    respect_voice: bool = False
    speed: float | str | None = None
    style: str | None = None
    position: int = 0

    @property
    def label(self) -> str:
        """A readable error label even when multiple rules have the same name."""
        return f"{self.position}. {self.rule_name}"

    def applies(self, language: str, explicit_voice: bool) -> bool:
        """A language without a region matches every variant of that language."""
        if self.respect_voice and explicit_voice:
            return False
        return language_matches(self.match_language, language)


def language_matches(pattern: str | None, language: str) -> bool:
    """Match an optional input locale independently of the output voice."""
    if not pattern:
        return True
    pattern = pattern.replace("_", "-").casefold()
    language = language.replace("_", "-").casefold()
    return pattern == language or pattern == language.partition("-")[0]


def conditions_match(checkers: list[ConditionChecker]) -> bool:
    """Match HA's top-level AND semantics. Disabled checkers return None."""
    return all(checker.async_check() is not False for checker in checkers)


async def compile_conditions(
    hass: HomeAssistant, conditions: list, *, tracked: set[str] | None = None
) -> list[ConditionChecker]:
    """Compile a single condition list, releasing partially built checkers."""
    checkers = []
    try:
        for config in conditions:
            if not isinstance(config, dict):
                raise vol.Invalid("Each routing condition must be an object")
            if config.get("enabled") is False:
                continue
            validated = await async_validate_condition_config(hass, config)
            checker = await async_condition_from_config(hass, validated)
            checkers.append(checker)
            if tracked is not None and not hasattr(checker, "async_track_changes"):
                # Older Home Assistant versions expose only static dependencies.
                try:
                    tracked.update(async_extract_entities(validated))
                except Exception:
                    # A checker can still be evaluated by the polling fallback.
                    _LOGGER.debug("Could not extract condition entities", exc_info=True)
        return checkers
    except BaseException:
        for checker in checkers:
            checker.async_unload()
        raise


@dataclass(slots=True)
class _CompiledRule:
    route: RoutingVoice
    checkers: list[ConditionChecker]

    def unload(self) -> None:
        for checker in self.checkers:
            checker.async_unload()


class ConditionalVoiceRouter:
    """Compile each enabled rule independently without altering stored data."""

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._rules: list[_CompiledRule] = []
        self.tracked_entities: set[str] = set()
        self.errors: dict[str, str] = {}
        self.evaluation_errors: dict[str, str] = {}

    @property
    def checkers(self) -> list[ConditionChecker]:
        """Checks whose dependencies drive live dashboard updates."""
        return [checker for rule in self._rules for checker in rule.checkers]

    @property
    def routes(self) -> list[RoutingVoice]:
        """All compiled routes, including those whose conditions are false."""
        return [rule.route for rule in self._rules]

    async def async_setup(self, hass: HomeAssistant) -> None:
        self.async_unload()
        self.errors.clear()
        self.evaluation_errors.clear()
        raw_rules = stored_rules(self._entry)
        if not isinstance(raw_rules, list):
            self.errors["Routing rules"] = "Invalid rule list"
            return
        seen = set()
        for number, raw in enumerate(raw_rules, 1):
            if isinstance(raw, dict) and raw.get("enabled") is False:
                continue
            try:
                rule = _validate_rule_shape(raw)
                if rule["id"] in seen:
                    raise vol.Invalid("Duplicate rule ID")
                route = RoutingVoice(
                    rule["id"],
                    rule["name"],
                    rule["voice"],
                    rule.get("language"),
                    rule.get("match_language"),
                    rule.get("respect_voice", False),
                    rule.get("speed"),
                    rule.get("style"),
                    number,
                )
                checks = await compile_conditions(
                    hass, rule["conditions"], tracked=self.tracked_entities
                )
            except Exception as err:
                name = raw.get("name") if isinstance(raw, dict) else None
                label = f"{number}. {name or 'Unnamed rule'}"
                self.errors[label] = "Invalid settings or missing condition target"
                _LOGGER.warning(
                    "Skipping invalid rule %s in %s: %s",
                    label,
                    self._entry.entry_id,
                    err,
                )
                continue
            self._rules.append(_CompiledRule(route, checks))
            seen.add(route.rule_id)

    def async_unload(self) -> None:
        """Release all resources owned by condition checkers."""
        self.tracked_entities.clear()
        rules, self._rules = self._rules, []
        for rule in rules:
            rule.unload()

    def matching_voices(self) -> list[RoutingVoice]:
        """Capture all matches so the request can filter them by language."""
        matches = []
        self.evaluation_errors.clear()
        for rule in self._rules:
            try:
                if conditions_match(rule.checkers):
                    matches.append(rule.route)
            except Exception:
                self.evaluation_errors[rule.route.rule_id] = (
                    "Could not evaluate conditions"
                )
        return matches


def stored_rules(entry: ConfigEntry) -> Any:
    """Return original rules, preserving even stale provider voice IDs."""
    return entry.options.get(CONF_ROUTING_RULES, entry.data.get(CONF_ROUTING_RULES, []))


def _speed(value):
    """Providers accept either a positive scale or a named speed."""
    if isinstance(value, str) and 0 < len(value.strip()) <= 64:
        try:
            value = float(value)
        except ValueError:
            return value.strip()
    if type(value) in (float, int) and 0 < value <= 10:
        return value
    raise vol.Invalid("Speed must be a positive number up to 10 or a named speed")


_RULE_SHAPE = vol.Schema(
    {
        vol.Required("id"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Optional("enabled", default=True): bool,
        vol.Required("conditions"): vol.All(list, vol.Length(min=1)),
        vol.Optional("language"): vol.Any(None, str),
        vol.Optional("match_language"): vol.All(
            str, str.strip, vol.Length(min=1, max=64)
        ),
        vol.Optional("respect_voice"): bool,
        vol.Optional("speed"): _speed,
        vol.Optional("style"): vol.All(str, str.strip, vol.Length(min=1, max=100)),
        vol.Required("voice"): vol.All(str, vol.Length(min=1, max=255)),
    },
    extra=vol.PREVENT_EXTRA,
)


def _validate_rule_shape(rule: Any) -> dict[str, Any]:
    """Validate JSON-safe rule structure and normalize whitespace."""
    if not isinstance(rule, dict):
        raise vol.Invalid("Routing rule must be an object")
    validated = dict(_RULE_SHAPE(rule))
    validated["id"] = validated["id"].strip()
    validated["name"] = validated["name"].strip()
    validated["voice"] = validated["voice"].strip()
    language = validated.get("language")
    if isinstance(language, str):
        language = language.strip()
        validated["language"] = language or None
    if not validated["id"] or not validated["name"] or not validated["voice"]:
        raise vol.Invalid("Routing rule id, name and voice must not be empty")
    return validated


async def _validate_rules(
    hass: HomeAssistant, rules: Any, previous: Any = None
) -> list[dict[str, Any]]:
    """Validate new and changed conditions without blocking unrelated edits."""
    if not isinstance(rules, list):
        raise vol.Invalid("Rules must be a list")
    if len(rules) > 50:
        raise vol.Invalid("A maximum of 50 routing rules is supported")

    existing = {
        item["id"]: item.get("conditions")
        for item in (previous if isinstance(previous, list) else [])
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and item.get("enabled", True)
    }
    validated_rules: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_rule in rules:
        rule = _validate_rule_shape(raw_rule)
        if rule["id"] in seen_ids:
            raise vol.Invalid(f"Duplicate routing rule id: {rule['id']}")
        seen_ids.add(rule["id"])
        # A device may have disappeared since the original rule was saved.
        # The compiler reports this via Repairs. Other settings remain editable.
        changed = existing.get(rule["id"]) != rule["conditions"]
        for condition_config in rule["conditions"]:
            if not isinstance(condition_config, dict):
                raise vol.Invalid("Each routing condition must be an object")
            if (
                changed
                and rule["enabled"]
                and condition_config.get("enabled") is not False
            ):
                await async_validate_condition_config(hass, condition_config)
        validated_rules.append(rule)
    return validated_rules


def _adaptive_entity(hass: HomeAssistant, entity_id: str):
    """Return one loaded Adaptive TTS entity or raise a useful error."""
    for entity in hass.data.get(DOMAIN, {}).get(DATA_ENTITIES, {}).values():
        if getattr(entity, "entity_id", None) == entity_id:
            return entity
    raise HomeAssistantError(f"Adaptive TTS entity {entity_id} was not found")


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "adaptive_tts/routing_get",
        vol.Required("entity_id"): str,
    }
)
@callback
def websocket_routing_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return ordered routing rules for one Adaptive TTS entity."""
    try:
        entity = _adaptive_entity(hass, msg["entity_id"])
        rules = stored_rules(entity._entry)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, str(err))
        return
    connection.send_result(
        msg["id"], {"rules": rules if isinstance(rules, list) else []}
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "adaptive_tts/routing_save",
        vol.Required("entity_id"): str,
        vol.Required("rules"): list,
        vol.Optional("base_rules"): list,
        vol.Optional("settings"): SPEECH_SETTINGS,
        vol.Optional("base_settings"): SPEECH_SETTINGS,
        vol.Optional("config_entry_id"): str,
        vol.Optional("providers"): {
            vol.Required("primary"): cv.entity_id,
            vol.Required("backup"): vol.Any(None, cv.entity_id),
            vol.Required("previous_primary"): str,
            vol.Required("previous_backup"): vol.Any(None, str),
        },
    }
)
@websocket_api.async_response
async def websocket_routing_save(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Validate, persist and reload ordered conditional voice routing rules."""
    try:
        entity = _adaptive_entity(hass, msg["entity_id"])
        entry = entity._entry
        if msg.get("config_entry_id", entry.entry_id) != entry.entry_id:
            raise vol.Invalid("Entity changed elsewhere. Reload before saving.")
        rules = await _validate_rules(hass, msg["rules"], stored_rules(entry))
        if entity is not _adaptive_entity(hass, msg["entity_id"]) or (
            "base_rules" in msg and msg["base_rules"] != stored_rules(entry)
        ):
            raise vol.Invalid("Rules changed elsewhere. Reload before saving.")
        options = dict(entry.options)
        if "settings" in msg and msg.get("base_settings") != speech_settings(entry):
            raise vol.Invalid(
                "Speech settings changed elsewhere. Reload before saving."
            )
        if settings := msg.get("providers"):
            if entity.provider_ids != (
                settings["previous_primary"],
                settings["previous_backup"],
            ):
                raise vol.Invalid("Providers changed elsewhere. Reload before saving.")
            if entity.provider_ids != (settings["primary"], settings["backup"]):
                values = {
                    CONF_UNDERLYING_TTS_ENTITY: settings["primary"],
                    CONF_BACKUP: settings["backup"],
                }
                errors = provider_errors(hass, values, entry_config(entry))
                if errors:
                    raise vol.Invalid(
                        "Select distinct, available, non-Adaptive TTS providers."
                    )
                options = provider_options(hass, entry, values)
        if "settings" in msg:
            settings = msg["settings"]
            backup = options.get(CONF_BACKUP, entry.data.get(CONF_BACKUP))
            if settings["backup_voices"] and not backup:
                raise vol.Invalid(
                    "Select a backup provider before choosing its voices."
                )
            options[CONF_SPEECH_SETTINGS] = settings
        if rules or CONF_ROUTING_RULES in entry.data:
            options[CONF_ROUTING_RULES] = rules
        else:
            options.pop(CONF_ROUTING_RULES, None)
        hass.config_entries.async_update_entry(entry, options=options)
    except (HomeAssistantError, vol.Invalid) as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    except Exception as err:
        _LOGGER.exception("Could not save Conditional Voice Routing rules")
        connection.send_error(msg["id"], websocket_api.ERR_UNKNOWN_ERROR, str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "saved": True,
            "rules": rules,
            **({"settings": settings} if "settings" in msg else {}),
        },
    )


def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register Conditional Voice Routing WebSocket commands."""
    websocket_api.async_register_command(hass, websocket_routing_get)
    websocket_api.async_register_command(hass, websocket_routing_save)
