"""Sensors: unread thread count, most-recent snippet and the incoming call."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, EVENT_INCOMING_CALL, EVENT_MESSAGE_RECEIVED
from .incoming import ANSWERED, DATA_INCOMING, IDLE, RINGING, IncomingCalls


async def async_setup_entry(hass, entry, async_add_entities):
    coord = hass.data[DOMAIN][entry.entry_id]
    entities = [
        UnreadCountSensor(coord, entry),
        LatestMessageSensor(coord, entry),
    ]
    incoming = hass.data.get(DATA_INCOMING)
    if incoming and incoming.entry is entry:
        entities.append(IncomingCallSensor(incoming))
    async_add_entities(entities)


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


class IncomingCallSensor(SensorEntity):
    """Whether the Google Voice number is being called, and by whom.

    Unavailable while the SIP gateway add-on is not running. The attributes
    keep the last caller after the call.
    """

    _attr_name = "Google Voice incoming call"
    _attr_icon = "mdi:phone-incoming"
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [IDLE, RINGING, ANSWERED]

    def __init__(self, incoming: IncomingCalls) -> None:
        self._incoming = incoming
        self._attr_unique_id = f"{incoming.entry.entry_id}_incoming_call"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._incoming.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return self._incoming.connected

    @property
    def native_value(self) -> str:
        return self._incoming.state

    @property
    def extra_state_attributes(self) -> dict:
        call = self._incoming.call
        return {
            "caller": call.caller if call else None,
            "number": call.number if call else None,
            "name": call.name if call else None,
            "answered_by": call.answered_by if call else None,
            "call_id": call.call_id if call else None,
            "call_event": EVENT_INCOMING_CALL,
        }
