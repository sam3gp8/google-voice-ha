"""Polling coordinator for the inbox."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthRejected, GoogleVoiceClient, GoogleVoiceError, Inbox
from .auth import AuthError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, EVENT_MESSAGE_RECEIVED

_LOGGER = logging.getLogger(__name__)


class GoogleVoiceCoordinator(DataUpdateCoordinator[Inbox]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry,
                 client: GoogleVoiceClient) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.client = client
        # Messages already seen, and the newest time in the inbox at start.
        # Anything older is history, even if it only shows up later because
        # another conversation was deleted.
        self._seen: set[tuple[str, int, str]] = set()
        self._started_at: int | None = None

    async def _async_update_data(self) -> Inbox:
        try:
            inbox = await self.client.list_threads()
        except (AuthError, AuthRejected) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except GoogleVoiceError as err:
            raise UpdateFailed(str(err)) from err
        self._report_new_messages(inbox)
        return inbox

    @callback
    def _report_new_messages(self, inbox: Inbox) -> None:
        """Fire an event for each incoming text that was not there before."""
        first = self._started_at is None
        if first:
            self._started_at = max((t.timestamp for t in inbox.threads), default=0)
        new = []
        for thread in inbox.threads:
            for message in thread.messages:
                key = (thread.thread_id, message.timestamp, message.message_id)
                if message.timestamp < self._started_at or key in self._seen:
                    continue
                self._seen.add(key)
                if message.incoming and not first:
                    new.append((thread, message))
        for thread, message in sorted(new, key=lambda item: item[1].timestamp):
            self.hass.bus.async_fire(EVENT_MESSAGE_RECEIVED, {
                "entry_id": self.config_entry.entry_id,
                "message_id": message.message_id,
                "thread_id": thread.thread_id,
                "sender": message.sender,
                "text": message.text,
                "timestamp": message.timestamp,
                "read": thread.read,
            })
