"""Configuration shared by the speech engine and admin panel."""

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry

from .const import CONF_SPEECH_SETTINGS

_LANGUAGE = vol.All(str, str.strip, vol.Length(min=1, max=64))
_VOICE = vol.All(str, str.strip, vol.Length(min=1, max=255))


def whole_seconds(value: object) -> int:
    """Accept whole seconds, including numeric templates, without rounding."""
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise vol.Invalid("Enter a whole number of seconds")
    return vol.Coerce(int)(value)


SPEECH_SETTINGS = vol.Schema(
    {
        vol.Optional("first_audio_timeout", default=15): vol.All(
            whole_seconds, vol.Range(min=1, max=120)
        ),
        vol.Optional("override_failure", default="continue"): vol.In(
            ("continue", "require_voice")
        ),
        vol.Optional("backup_voices", default=dict): vol.All(
            {_LANGUAGE: _VOICE}, vol.Length(max=256)
        ),
        vol.Optional("select_languages", default=list): vol.All(
            [_LANGUAGE], vol.Unique(), vol.Length(max=256)
        ),
        vol.Optional("use_voice_ids", default=False): bool,
    }
)


def speech_settings(entry: ConfigEntry) -> dict:
    """Supply defaults for existing config entries without writing a migration."""
    return SPEECH_SETTINGS(entry.options.get(CONF_SPEECH_SETTINGS, {}))
