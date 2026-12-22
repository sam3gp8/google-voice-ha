"""Keep Google's sign-in for calls where the SIP gateway add-on can read it.

Google's web app gets a SIP user name and password from sipregisterinfo/get,
sending client type 3 (web) and its own 12-character device id, which it also
puts in its REGISTER's Contact as device-id. They last 48 hours. This module
asks the same way, with a device id of its own that it keeps, and saves the
result in Home Assistant's private storage (.storage/google_voice.sip_sign_in),
which the SIP gateway add-on reads. It renews them a day before they run out.
It places no call.
"""
from __future__ import annotations

import logging
import secrets
import string
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from . import protolite as pb
from .api import GoogleVoiceClient, GoogleVoiceError
from .calling import _GV_WEB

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
    device_id: str = ""
    instance_id: str = ""


def new_device_id() -> str:
    """A device id shaped like the web app's: 12 letters and digits."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(12))


def parse_sign_in(raw: bytes) -> SipSignIn:
    """Read a sipregisterinfo/get reply.

    Field 1 is when it runs out (seconds, nanoseconds); field 4 holds the user
    name and then the password, as the web app's reply shows.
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


async def fetch_sign_in(client: GoogleVoiceClient, device_id: str) -> SipSignIn:
    """Ask Google for a sign-in for calls, as the web app does."""
    body = pb.enc_varint(1, _GV_WEB) + pb.enc_str(2, device_id)
    sign_in = parse_sign_in(await client.call_raw("sip_register_info", body))
    sign_in.device_id = device_id
    return sign_in


class SignInKeeper:
    """Fetch the sign-in at start and renew it before it runs out."""

    def __init__(self, hass: HomeAssistant, client: GoogleVoiceClient) -> None:
        self._hass = hass
        self._client = client
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, STORAGE_KEY, private=True)
        self._unsub = None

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
        saved = await self._store.async_load() or {}
        if (saved.get("username") and not force
                and saved.get("expires", 0) - time.time() > RENEW_BEFORE):
            return SipSignIn(**saved)
        # The same device id and instance every time, as a browser keeps them.
        device_id = saved.get("device_id") or new_device_id()
        instance_id = saved.get("instance_id") or str(uuid.uuid4()).upper()
        try:
            sign_in = await fetch_sign_in(self._client, device_id)
        except (GoogleVoiceError, ValueError, IndexError, UnicodeDecodeError) as err:
            _LOGGER.warning("Could not get Google Voice's sign-in for calls: %s", err)
            return None
        sign_in.instance_id = instance_id
        await self._store.async_save(asdict(sign_in))
        _LOGGER.info("Saved Google Voice's sign-in for calls for the SIP gateway")
        return sign_in
