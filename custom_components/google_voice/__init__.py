"""Google Voice (reverse-engineered) integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import GoogleVoiceClient
from .auth import TokenProvider
from .const import (
    CONF_ANDROID_ID, CONF_AUTH_TOKEN, CONF_EMAIL, CONF_MASTER_TOKEN, DOMAIN,
    DEFAULT_SCAN_INTERVAL,
)
from .coordinator import GoogleVoiceCoordinator

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.NOTIFY]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    tokens = TokenProvider(
        hass,
        email=entry.data.get(CONF_EMAIL),
        master_token=entry.data.get(CONF_MASTER_TOKEN),
        android_id=entry.data.get(CONF_ANDROID_ID),
        static_token=entry.data.get(CONF_AUTH_TOKEN),
    )
    client = GoogleVoiceClient(session, tokens)
    coordinator = GoogleVoiceCoordinator(hass, client, DEFAULT_SCAN_INTERVAL)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "client": client, "coordinator": coordinator,
    }

    async def _send_sms(call: ServiceCall) -> None:
        await client.send_sms(
            call.data["message"],
            thread_id=call.data.get("thread_id"),
            recipient=call.data.get("recipient"),
        )

    hass.services.async_register(DOMAIN, "send_sms", _send_sms)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok
