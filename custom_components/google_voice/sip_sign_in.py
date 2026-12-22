"""Keep Google's sign-in for calls where the SIP gateway add-on can read it.

Google's web app gets a SIP user name and password from sipregisterinfo/get,
asking as a browser that is already set up for calls on the account. They last
48 hours. This module fetches them the same way and saves them in Home
Assistant's private storage (.storage/google_voice.sip_sign_in), which the
add-on reads. It renews them a day before they run out. It only reads from
Google and places no call.
"""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from datetime import timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from . import protolite as pb
from .api import GoogleVoiceClient, GoogleVoiceError
from .calling import _GV_WEB, parse_calling

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "google_voice.sip_sign_in"
STORAGE_VERSION = 1
# Seen in the web app's REGISTER (Dec 2026).
SIP_DOMAIN = "web.c.pbx.voice.sip.google.com"
CHECK_EVERY = timedelta(hours=6)
RENEW_BEFORE = 24 * 3600


@dataclass
class SipSignIn:
    username: str
    password: str
    domain: str
    expires: int  # Unix time


def parse_sign_in(raw: bytes) -> SipSignIn:
    """Read a sipregisterinfo/get reply.

    Field 1 is when it runs out (seconds, nanoseconds); field 4 holds two
    strings. Which of them is the user name is not confirmed yet: this takes
    the first as the user name and the second as the password.
    """
    expires, secrets = 0, []
    for number, wire, value in pb.iter_fields(raw):
        if number == 1 and wire == pb.WIRE_LEN:
            expires = next((v for n, w, v in pb.iter_fields(value)
                            if n == 1 and w == pb.WIRE_VARINT), 0)
        elif number == 4 and wire == pb.WIRE_LEN:
            secrets = [v.decode("utf-8") for n, w, v in pb.iter_fields(value)
                       if n in (1, 2) and w == pb.WIRE_LEN]
    if len(secrets) != 2 or not expires:
        raise GoogleVoiceError("Google's sign-in for calls was not in the expected form")
    return SipSignIn(username=secrets[0], password=secrets[1], domain=SIP_DOMAIN,
                     expires=int(expires))


async def fetch_sign_in(client: GoogleVoiceClient) -> SipSignIn | None:
    """Ask Google for a sign-in for calls, or None if no browser is set up."""
    _, web_ids = parse_calling(await client.call_raw("account_get", pb.enc_varint(2, 1)))
    if not web_ids:
        return None
    body = pb.enc_varint(1, _GV_WEB) + pb.enc_str(2, web_ids[0])
    return parse_sign_in(await client.call_raw("sip_register_info", body))


class SignInKeeper:
    """Fetch the sign-in at start and renew it before it runs out."""

    def __init__(self, hass: HomeAssistant, client: GoogleVoiceClient) -> None:
        self._hass = hass
        self._client = client
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, STORAGE_KEY, private=True)
        self._unsub = None
        self._warned = False

    async def async_start(self) -> None:
        self._unsub = async_track_time_interval(self._hass, self._tick, CHECK_EVERY)
        await self.async_refresh()

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _tick(self, _now) -> None:
        self._hass.async_create_task(self.async_refresh())

    async def async_refresh(self, *, force: bool = False) -> SipSignIn | None:
        saved = await self._store.async_load()
        if saved and not force and saved.get("expires", 0) - time.time() > RENEW_BEFORE:
            return SipSignIn(**saved)
        try:
            sign_in = await fetch_sign_in(self._client)
        except (GoogleVoiceError, ValueError, IndexError) as err:
            _LOGGER.warning("Could not get Google Voice's sign-in for calls: %s", err)
            return None
        if sign_in is None:
            if not self._warned:
                _LOGGER.info(
                    "No browser is set up for Google Voice calls, so there is no sign-in "
                    "for the SIP gateway. Open voice.google.com once and allow the microphone.")
                self._warned = True
            return None
        await self._store.async_save(asdict(sign_in))
        _LOGGER.info("Saved Google Voice's sign-in for calls for the SIP gateway")
        return sign_in
