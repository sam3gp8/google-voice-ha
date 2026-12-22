"""Polling coordinator. No headless FCM push (see README), so we poll list."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import GoogleVoiceClient, Inbox, GoogleVoiceError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class GoogleVoiceCoordinator(DataUpdateCoordinator[Inbox]):
    def __init__(self, hass, client: GoogleVoiceClient, scan_interval: int = DEFAULT_SCAN_INTERVAL):
        super().__init__(
            hass, _LOGGER, name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client

    async def _async_update_data(self) -> Inbox:
        try:
            return await self.client.list_threads()
        except GoogleVoiceError as err:
            raise UpdateFailed(str(err)) from err
