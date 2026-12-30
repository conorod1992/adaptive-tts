"""Config flow for Adaptive TTS."""

from __future__ import annotations

from typing import Any, override

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import helpers
from .const import CONF_BACKUP, CONF_UNDERLYING_TTS_ENTITY, DOMAIN
from .helpers import (
    entry_config,
    provider_errors,
    provider_options,
    selectable_tts_entities,
)


def _provider_selector(hass, default: str | None = None) -> selector.EntitySelector:
    """Build a selector restricted to known, non-Adaptive TTS entities."""
    entities = selectable_tts_entities(hass)
    excluded = [
        entity_id
        for entity_id in hass.states.async_entity_ids("tts")
        if helpers.is_adaptive_entity(hass, entity_id)
    ]
    if (
        default
        and default not in entities
        and not helpers.is_adaptive_entity(hass, default)
    ):
        entities.append(default)
    return selector.EntitySelector(
        selector.EntitySelectorConfig(
            domain="tts",
            include_entities=sorted(entities),
            exclude_entities=sorted(excluded),
        )
    )


class AdaptiveTTSConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle an Adaptive TTS config flow."""

    VERSION = 2
    MINOR_VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Return the options flow."""
        return AdaptiveTTSOptionsFlow(config_entry)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect the entity name and underlying provider."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = provider_errors(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_NAME], data=user_input
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default="Adaptive TTS"
                ): selector.TextSelector(),
                vol.Required(CONF_UNDERLYING_TTS_ENTITY): _provider_selector(self.hass),
                vol.Optional(CONF_BACKUP): _provider_selector(self.hass),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class AdaptiveTTSOptionsFlow(OptionsFlow):
    """Handle Adaptive TTS options."""

    def __init__(self, config_entry) -> None:
        """Initialize options flow."""
        self._entry = config_entry

    @override
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the underlying provider."""
        errors: dict[str, str] = {}
        config = entry_config(self._entry)
        current = config[CONF_UNDERLYING_TTS_ENTITY]
        backup = config.get(CONF_BACKUP)
        if user_input is not None:
            errors = provider_errors(self.hass, user_input, config)
            if not errors:
                changes = dict(user_input)
                if backup and CONF_BACKUP not in changes:
                    changes[CONF_BACKUP] = None
                return self.async_create_entry(
                    title="",
                    data=provider_options(self.hass, self._entry, changes),
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_UNDERLYING_TTS_ENTITY, default=current
                ): _provider_selector(self.hass, current),
                vol.Optional(
                    CONF_BACKUP,
                    description={"suggested_value": backup} if backup else {},
                ): _provider_selector(self.hass, backup),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
