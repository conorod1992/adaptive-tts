"""Dashboard control for the persistent voice override."""

from collections import Counter

from homeassistant.components.select import SelectEntity
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DATA_ENTITIES, DOMAIN, DURATION_UNTIL_CHANGED, SCOPE_PERSISTENT
from .helpers import device_info
from .settings import speech_settings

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
        self._entry = entry
        self._attr_device_info = device_info(entry)
        self._attr_unique_id = f"{entry.entry_id}_voice"
        self._attr_name = f"{entry.title} voice"
        self._voices = {}
        self._catalog = {}
        self._catalog_version = -1
        self._shown_override = None
        self._attr_options = [_AUTOMATIC]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._entity.status.signal, self._refresh
            )
        )
        self._refresh()

    def _read_catalog(self, *, extra_language=None):
        settings = speech_settings(self._entry)
        selected = (
            {extra_language} if extra_language else set(settings["select_languages"])
        )
        try:
            languages = self._entity.supported_languages
            # Keep the preference for a later switch back or provider recovery.
            if not extra_language and selected.isdisjoint(languages):
                selected.clear()
        except Exception:
            return {}
        voices = {}
        for language in languages:
            if selected and language not in selected:
                continue
            try:
                items = self._entity.async_get_supported_voices(language) or []
            except Exception:
                continue
            names = {
                item.voice_id: item.voice_id
                if settings["use_voice_ids"]
                else item.name or item.voice_id
                for item in items
            }
            counts = Counter(names.values())
            for voice_id, name in names.items():
                label = f"{language} · {name}"
                if counts[name] > 1:
                    label += f" ({voice_id})"
                if len(label) > 255:
                    label = f"{language} · {voice_id}"
                # Even unusual provider names must never select another voice.
                if label in voices or len(label) > 255:
                    stem = label[:240]
                    i = 2
                    while f"{stem} #{i}" in voices:
                        i += 1
                    label = f"{stem} #{i}"
                voices[label] = (language, voice_id)
        return voices

    @callback
    def _refresh(self):
        self._attr_name = f"{self._entry.title} voice"
        override = self._entity.persistent_voice_override
        # A status update should not rebuild or publish thousands of unchanged
        # options. Only the catalogue and persistent override affect the list.
        if self._catalog_version != self._entity.status.catalog_version:
            self._catalog_version = self._entity.status.catalog_version
            self._catalog = self._read_catalog()
        elif self._shown_override == override:
            return
        self._shown_override = override
        voices = dict(self._catalog)
        selected = _AUTOMATIC
        if override:
            locale = override.language or self._entity.default_language
            selected = next(
                (
                    name
                    for name, pair in voices.items()
                    if pair == (locale, override.voice)
                ),
                None,
            )
            if selected is None:
                # A filter affects choices, never the active persistent override.
                selected = next(
                    (
                        label
                        for label, pair in self._read_catalog(
                            extra_language=locale
                        ).items()
                        if pair == (locale, override.voice)
                    ),
                    f"{locale} · {override.voice}",
                )
                if len(selected) > 255 or selected in voices:
                    selected = "Current custom voice"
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
