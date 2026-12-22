"""notify.google_voice: send an SMS to one or more phone numbers."""
from __future__ import annotations

from homeassistant.components.notify import (
    ATTR_DATA, ATTR_TARGET, BaseNotificationService,
)
from homeassistant.exceptions import ServiceValidationError

from . import async_send_sms


async def async_get_service(hass, config, discovery_info=None):
    return GoogleVoiceNotifyService() if discovery_info else None


class GoogleVoiceNotifyService(BaseNotificationService):
    async def async_send_message(self, message="", **kwargs):
        thread_id = (kwargs.get(ATTR_DATA) or {}).get("thread_id")
        targets = kwargs.get(ATTR_TARGET) or []
        if targets:
            for number in targets:
                await async_send_sms(self.hass, message, recipient=number)
        elif thread_id:
            await async_send_sms(self.hass, message, thread_id=thread_id)
        else:
            raise ServiceValidationError(
                "Give a phone number as target, or a thread_id in data")
