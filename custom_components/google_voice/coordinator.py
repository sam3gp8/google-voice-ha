"""Polling coordinator for the inbox."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthRejected, GoogleVoiceClient, GoogleVoiceError, Inbox
from .auth import AuthError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class GoogleVoiceCoordinator(DataUpdateCoordinator[Inbox]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry,
                 client: GoogleVoiceClient) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.client = client

    async def _async_update_data(self) -> Inbox:
        try:
            return await self.client.list_threads()
        except (AuthError, AuthRejected) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except GoogleVoiceError as err:
            raise UpdateFailed(str(err)) from err
