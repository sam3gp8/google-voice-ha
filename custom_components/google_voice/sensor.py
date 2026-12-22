"""Sensors: unread thread count + most-recent snippet."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, EVENT_MESSAGE_RECEIVED


async def async_setup_entry(hass, entry, async_add_entities):
    coord = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        UnreadCountSensor(coord, entry),
        LatestMessageSensor(coord, entry),
    ])


class _Base(CoordinatorEntity, SensorEntity):
    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._entry = entry


class UnreadCountSensor(_Base):
    _attr_name = "Google Voice unread"
    _attr_icon = "mdi:message-badge"

    @property
    def unique_id(self):
        return f"{self._entry.entry_id}_unread"

    @property
    def native_value(self):
        data = self.coordinator.data
        if not data:
            return 0
        return sum(1 for t in data.threads if not t.read)


class LatestMessageSensor(_Base):
    _attr_name = "Google Voice latest"
    _attr_icon = "mdi:message-text"

    @property
    def unique_id(self):
        return f"{self._entry.entry_id}_latest"

    @property
    def native_value(self):
        data = self.coordinator.data
        if not data or not data.threads:
            return None
        return (data.threads[0].snippet or "")[:255]

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if not data or not data.threads:
            return {}
        t = data.threads[0]
        return {
            "thread_id": t.thread_id,
            "read": t.read,
            "message_event": EVENT_MESSAGE_RECEIVED,
        }
