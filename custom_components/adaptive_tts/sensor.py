"""Dashboard sensor for the effective default-language voice."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DATA_ENTITIES, DOMAIN
from .helpers import device_info


async def async_setup_entry(hass, entry, async_add_entities):
    """Expose the current policy of the loaded TTS wrapper."""
    if entity := hass.data[DOMAIN][DATA_ENTITIES].get(entry.entry_id):
        async_add_entities([ActiveVoiceSensor(entity, entry)])


class ActiveVoiceSensor(SensorEntity):
    """Expose active voice, routing reason, overrides and last actual output."""

    _attr_should_poll = False
    _attr_icon = "mdi:account-voice"

    def __init__(self, entity, entry):
        self._status = entity.status
        self._attr_device_info = device_info(entry)
        self._attr_unique_id = f"{entry.entry_id}_active_voice"
        self._attr_name = f"{entry.title} active voice"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._status.signal, self._refresh)
        )

    @callback
    def _refresh(self):
        self._attr_name = f"{self._status.entry.title} active voice"
        self.async_write_ha_state()

    @property
    def native_value(self):
        return str(
            self._status.current.get("voice_name")
            or self._status.current.get("voice")
            or "Provider default"
        )[:255]

    @property
    def available(self):
        return self._status.current.get("reason") != "Unavailable"

    @property
    def extra_state_attributes(self):
        return self._status.current
