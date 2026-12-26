"""Google Voice (reverse-engineered) integration."""
from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, discovery
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import GoogleVoiceClient, GoogleVoiceError
from .auth import TokenProvider
from .calling import probe
from .const import (
    CONF_ANDROID_ID, CONF_AUTH_TOKEN, CONF_EMAIL, CONF_MASTER_TOKEN, DOMAIN,
)
from .coordinator import GoogleVoiceCoordinator
from .incoming import async_start as async_start_incoming
from .place_call import async_register as async_register_place_call
from .sip_sign_in import SignInKeeper

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_SEND_SMS_SCHEMA = vol.All(
    vol.Schema({
        vol.Required("message"): cv.string,
        vol.Exclusive("recipient", "destination"): cv.string,
        vol.Exclusive("thread_id", "destination"): cv.string,
    }),
    cv.has_at_least_one_key("recipient", "thread_id"),
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.data[DOMAIN] = {}

    async def _send_sms(call: ServiceCall) -> None:
        await async_send_sms(
            hass, call.data["message"],
            thread_id=call.data.get("thread_id"),
            recipient=call.data.get("recipient"),
        )

    hass.services.async_register(DOMAIN, "send_sms", _send_sms, schema=_SEND_SMS_SCHEMA)

    async def _probe_calling(call: ServiceCall) -> ServiceResponse:
        coordinator = next(iter(hass.data[DOMAIN].values()), None)
        if coordinator is None:
            raise ServiceValidationError("Google Voice is not signed in")
        return await probe(coordinator.client)

    # Read-only: shows how Google offers calling to the account. Places no call.
    hass.services.async_register(
        DOMAIN, "probe_calling", _probe_calling, supports_response=SupportsResponse.ONLY)
    async_register_place_call(hass)
    # notify.google_voice takes phone numbers as targets, which notify entities
    # do not support, so it is loaded as a classic notify service.
    hass.async_create_task(
        discovery.async_load_platform(
            hass, Platform.NOTIFY, DOMAIN, {"name": DOMAIN}, config))
    return True


async def async_send_sms(hass: HomeAssistant, message: str, *,
                         thread_id: str | None = None,
                         recipient: str | None = None) -> None:
    """Send through the first loaded account."""
    coordinator = next(iter(hass.data[DOMAIN].values()), None)
    if coordinator is None:
        raise ServiceValidationError("Google Voice is not signed in")
    try:
        await coordinator.client.send_sms(
            message, thread_id=thread_id, recipient=recipient)
    except ValueError as err:
        raise ServiceValidationError(str(err)) from err
    except GoogleVoiceError as err:
        raise HomeAssistantError(f"Google Voice did not send the message: {err}") from err


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    tokens = TokenProvider(
        hass,
        email=entry.data.get(CONF_EMAIL),
        master_token=entry.data.get(CONF_MASTER_TOKEN),
        android_id=entry.data.get(CONF_ANDROID_ID),
        static_token=entry.data.get(CONF_AUTH_TOKEN),
    )
    client = GoogleVoiceClient(async_get_clientsession(hass), tokens)
    coordinator = GoogleVoiceCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    async_start_incoming(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Google's sign-in for calls, for the SIP gateway add-on. Read-only.
    keeper = SignInKeeper(hass, client)
    entry.async_on_unload(keeper.async_stop)
    entry.async_create_background_task(hass, keeper.async_start(), "google_voice_sip_sign_in")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return ok
