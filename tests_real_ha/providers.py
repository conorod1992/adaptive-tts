"""Deterministic TTS providers and sample rules for HA integration tests."""

from typing import ClassVar

from homeassistant.components.tts import TextToSpeechEntity, Voice
from homeassistant.exceptions import HomeAssistantError

PRIMARY = "tts.primary"
BACKUP = "tts.local"


class Provider(TextToSpeechEntity):
    _attr_name = "Test provider"
    _attr_default_language = "en-US"
    _attr_supported_languages: ClassVar = ["en-US", "de-DE"]
    _attr_supported_options: ClassVar = ["voice", "speed", "style"]

    def __init__(self, voice):
        self._attr_default_options = {"voice": voice}
        self.voices = [voice, "soft", "other"]
        self.rejected = set()
        self.calls = []

    def async_get_supported_voices(self, language):
        return [Voice(v, v) for v in self.voices]

    async def async_get_tts_audio(self, message, language, options):
        self.calls.append((message, language, options))
        if options["voice"] in self.rejected:
            raise HomeAssistantError("Rejected")
        return "mp3", options["voice"].encode()


def rule(**kwargs):
    return {
        "id": "night",
        "name": "Night",
        "enabled": True,
        "voice": "soft",
        "language": "en-US",
        "conditions": [
            {"condition": "state", "entity_id": "input_boolean.night", "state": "on"}
        ],
        **kwargs,
    }
