"""Read-only panel status and a dry run of the same policy used for speech."""

from dataclasses import replace

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DATA_ENTITIES, DOMAIN, SCOPE_PERSISTENT
from .providers import InvalidVoice, backup_request, usable
from .routing import _adaptive_entity, language_matches, stored_rules
from .status import describe_request


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "adaptive_tts/subscribe_status",
        vol.Required("entity_id"): cv.entity_id,
    }
)
@callback
def websocket_subscribe(hass: HomeAssistant, connection, msg):
    """Keep the panel live independently of the optional dashboard sensor."""
    try:
        entity = _adaptive_entity(hass, msg["entity_id"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, str(err))
        return
    entry_id = entity._entry.entry_id

    @callback
    def send():
        # A provider change reloads the entry, replacing its entity object.
        current = hass.data.get(DOMAIN, {}).get(DATA_ENTITIES, {}).get(entry_id)
        if current:
            connection.send_message(
                websocket_api.event_message(msg["id"], current.status.current)
            )

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, entity.status.signal, send
    )
    connection.send_result(msg["id"])
    send()


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "adaptive_tts/retry_primary",
        vol.Required("entity_id"): cv.entity_id,
    }
)
@callback
def websocket_retry(hass: HomeAssistant, connection, msg):
    """Allow the next synthesis to probe the provider without speaking now."""
    try:
        entity = _adaptive_entity(hass, msg["entity_id"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, str(err))
        return
    entity.status.retry()
    connection.send_result(msg["id"])


def simulate(
    entity,
    language,
    requested_voice,
    override,
    override_voice=None,
    override_language=None,
):
    """Resolve saved rules once, without generating speech or claiming an override."""
    policy = entity._current_policy_snapshot()
    if override == "none":
        policy = replace(policy, voice_override=None, override_scope=None)
    elif override == "custom":
        custom = entity.validate_voice_override(
            override_language or language, override_voice
        )
        policy = replace(policy, voice_override=custom, override_scope=SCOPE_PERSISTENT)
    options = {"voice": requested_voice} if requested_voice else {}
    selected = next(entity._attempts(policy, language, options), None)
    if not selected:
        raise HomeAssistantError("No compatible TTS provider is available")
    backup = None
    if (
        policy.backup
        and selected.underlying_entity_id != policy.backup
        and not (policy.require_voice and policy.voice_override)
        and usable(entity.backup)
    ):
        try:
            backup = describe_request(
                backup_request(
                    entity.backup, policy.backup, language, policy.backup_voices
                ),
                entity,
            )
        except Exception:
            pass
    warning = None
    if requested_voice:
        try:
            entity.validate_voice_override(language, requested_voice)
        except InvalidVoice:
            warning = "Requested voice unavailable for this language."
        except HomeAssistantError:
            pass
    return {
        "warning": warning,
        "selection": describe_request(selected, entity),
        "backup": backup,
        "rules": _explain_rules(entity, policy, language, requested_voice, selected),
    }


def _explain_rules(entity, policy, language, requested_voice, selected):
    """Explain skips without exposing condition data or re-evaluating templates."""
    router = entity._conditional_voice_router
    compiled = {route.position: route for route in router.routes}
    saved = stored_rules(entity._entry)
    explanations = []
    for position, raw in enumerate(saved if isinstance(saved, list) else [], 1):
        route = compiled.get(position)
        name = raw.get("name") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and raw.get("enabled") is False:
            reason = "Disabled"
        elif not route or route.rule_id in router.evaluation_errors:
            reason = "Invalid settings or conditions"
        elif selected.underlying_entity_id == policy.backup:
            reason = "Using backup provider"
        elif selected.reason in (
            "Next request",
            "Persistent override",
            "Timed override",
        ):
            reason = "Manual override takes priority"
        elif route not in policy.routes:
            reason = "Conditions did not match"
        elif not language_matches(route.match_language, language):
            reason = "Incoming language did not match"
        elif requested_voice and route.respect_voice:
            reason = "An explicit voice was requested"
        elif selected.rule == route:
            reason = "Selected"
        elif entity.status.cooling(f"rule:{route.rule_id}"):
            reason = "Temporarily skipped after repeated voice failures"
        elif selected.rule and position > selected.rule.position:
            reason = "A higher priority rule matched"
        else:
            reason = "Voice, language or options unavailable"
        explanations.append(
            {"name": f"{position}. {name or 'Unnamed rule'}", "reason": reason}
        )
    return explanations


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "adaptive_tts/simulate",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("language"): vol.All(str, str.strip, vol.Length(min=1, max=64)),
        vol.Optional("requested_voice"): vol.All(str, str.strip, vol.Length(max=255)),
        vol.Optional("override", default="current"): vol.In(
            ("current", "none", "custom")
        ),
        vol.Optional("override_voice"): vol.All(
            str, str.strip, vol.Length(min=1, max=255)
        ),
        vol.Optional("override_language"): vol.All(
            str, str.strip, vol.Length(min=1, max=64)
        ),
    }
)
@callback
def websocket_simulate(hass: HomeAssistant, connection, msg):
    try:
        result = simulate(
            _adaptive_entity(hass, msg["entity_id"]),
            msg["language"],
            msg.get("requested_voice"),
            msg["override"],
            msg.get("override_voice"),
            msg.get("override_language"),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    except Exception:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_UNKNOWN_ERROR,
            "Could not read the provider's speech settings.",
        )
        return
    connection.send_result(msg["id"], result)
