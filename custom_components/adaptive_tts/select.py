"""Dashboard control for the persistent voice override."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DATA_ENTITIES, DOMAIN, DURATION_UNTIL_CHANGED, SCOPE_PERSISTENT

_AUTOMATIC = "Automatic"


async def async_setup_entry(hass, entry, async_add_entities):
    """Expose a language-qualified voice dropdown."""
    if entity := hass.data[DOMAIN][DATA_ENTITIES].get(entry.entry_id):
        async_add_entities([VoiceSelect(entity, entry)])


class VoiceSelect(SelectEntity):
    """Only controls persistent overrides. One-shot overrides take priority."""

    _attr_should_poll = False
    _attr_icon = "mdi:account-voice"

    def __init__(self, entity, entry):
        self._entity = entity
        self._attr_unique_id = f"{entry.entry_id}_voice"
        self._attr_name = f"{entry.title} voice"
        self._voices = {}
        self._catalog = {}
        self._catalog_version = -1
        self._attr_options = [_AUTOMATIC]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._entity.status.signal, self._refresh
            )
        )
        self._refresh()

    def _read_catalog(self):
        voices = {}
        try:
            languages = self._entity.supported_languages
        except Exception:
            languages = []
        for language in languages:
            try:
                for voice in self._entity.async_get_supported_voices(language) or []:
                    label = f"{language} · {voice.voice_id}"
                    if len(label) <= 255:
                        voices[label] = (language, voice.voice_id)
            except Exception:
                continue
        return voices

    @callback
    def _refresh(self):
        # A change in the active rule need not enumerate every provider locale.
        if self._catalog_version != self._entity.status.catalog_version:
            self._catalog_version = self._entity.status.catalog_version
            self._catalog = self._read_catalog()
        voices = dict(self._catalog)
        selected = _AUTOMATIC
        if override := self._entity.persistent_voice_override:
            locale = override.language or self._entity.default_language
            selected = f"{locale} · {override.voice}"
            if len(selected) > 255:
                selected = "Custom voice"
            voices[selected] = (override.language, override.voice)
        self._voices = voices
        self._attr_options = [_AUTOMATIC, *sorted(voices)]
        self._attr_current_option = selected
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        if option == _AUTOMATIC:
            await self._entity.async_clear_voice_override(SCOPE_PERSISTENT)
        elif option in self._voices:
            language, voice = self._voices[option]
            await self._entity.async_set_voice_override(
                language, voice, DURATION_UNTIL_CHANGED
            )
        else:
            raise HomeAssistantError("Unknown voice")
