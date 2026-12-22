"""Notify platform -> send an SMS via Google Voice."""
from __future__ import annotations

from homeassistant.components.notify import BaseNotificationService

from .const import DOMAIN


async def async_get_service(hass, config, discovery_info=None):
    if discovery_info is None:
        # single-entry convenience: grab the first configured client
        entries = hass.data.get(DOMAIN, {})
        if not entries:
            return None
        client = next(iter(entries.values()))["client"]
    else:
        client = hass.data[DOMAIN][discovery_info["entry_id"]]["client"]
    return GoogleVoiceNotifyService(client)


class GoogleVoiceNotifyService(BaseNotificationService):
    def __init__(self, client):
        self._client = client

    async def async_send_message(self, message="", **kwargs):
        targets = kwargs.get("target") or []
        if targets:
            for number in targets:  # E.164, starts a thread if new
                await self._client.send_sms(message, recipient=number)
        else:
            # no target -> reply to a thread_id passed via data
            data = kwargs.get("data") or {}
            await self._client.send_sms(message, thread_id=data.get("thread_id"))
