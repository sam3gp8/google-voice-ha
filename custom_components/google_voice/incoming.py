"""Know who is calling: follow incoming calls through the SIP gateway add-on.

The add-on keeps a request open and sends the calls that ring or are answered
now, after each change. The incoming call sensor shows them, and an event is
fired once for each new call.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.hass_dict import HassKey

from .api import normalize_number
from .const import CONF_CALLER_NAMES, EVENT_INCOMING_CALL
from .place_call import GATEWAY, async_gateway_key

_LOGGER = logging.getLogger(__name__)

INCOMING_URL = f"{GATEWAY}/incoming"
RETRY_SECONDS = 15
# The add-on sends an empty line every 20 seconds.
_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=10, sock_read=60)

IDLE, RINGING, ANSWERED = "idle", "ringing", "answered"
UNKNOWN_CALLER = "Unknown caller"


def parse_caller_name(line: str) -> tuple[str, str]:
    """Return (number, name) from "Mom: +15551234567", or raise ValueError."""
    name, found, number = line.rpartition(":")
    if not found or not name.strip():
        raise ValueError(f"{line} is not a name, a colon and a number")
    return normalize_number(number.strip()), name.strip()


def speakable(number: str) -> str:
    """Write a US or Canadian number so that text-to-speech reads its digits."""
    match = re.fullmatch(r"\+1(\d{3})(\d{3})(\d{4})", number)
    return "-".join(match.groups()) if match else number


@dataclass(frozen=True)
class Call:
    call_id: str
    number: str | None  # None when the caller hides it
    name: str | None    # from the integration's options, else from Google
    status: str
    answered_by: str | None

    @property
    def caller(self) -> str:
        """Who to announce."""
        return self.name or (speakable(self.number) if self.number else UNKNOWN_CALLER)


class IncomingCalls:
    """The gateway's incoming calls, for the sensor and the event."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass, self.entry = hass, entry
        self.connected = False
        self.state = IDLE
        self.call: Call | None = None  # the current call, or the last one
        self._known: set[str] = set()
        self._listeners: list[Callable[[], None]] = []

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def async_run(self) -> None:
        """Follow the add-on for as long as the entry is loaded."""
        problem = None
        while True:
            try:
                await self._follow()
                found = "the add-on closed the connection"
            except (aiohttp.ClientError, TimeoutError, OSError, ValueError, KeyError,
                    TypeError) as err:
                found = str(err) or type(err).__name__
            if self.connected or found != problem:
                _LOGGER.info("Not following incoming calls (needs the SIP gateway add-on "
                             "0.7.0 or later, running): %s", found)
            problem = found
            if self.connected:
                self.connected = False
                self._update([])
            await asyncio.sleep(RETRY_SECONDS)

    async def _follow(self) -> None:
        key = await async_gateway_key(self._hass)
        async with async_get_clientsession(self._hass).get(
                INCOMING_URL, headers={"Authorization": f"Bearer {key}"},
                timeout=_TIMEOUT, raise_for_status=True) as response:
            async for line in response.content:
                if line.strip():
                    calls = [self._parse(raw) for raw in json.loads(line)["calls"]]
                    self.connected = True
                    self._update(calls)

    def _parse(self, raw: dict) -> Call:
        number = raw["number"]
        if number:
            try:
                number = normalize_number(number)
            except ValueError:
                pass  # a short or foreign form: shown as it came
        return Call(raw["call_id"], number, self._names().get(number) or raw["name"],
                    raw["status"], raw["answered_by"])

    def _names(self) -> dict[str, str]:
        return dict(parse_caller_name(line)
                    for line in self.entry.options.get(CONF_CALLER_NAMES, []))

    @callback
    def _update(self, calls: list[Call]) -> None:
        new = [call for call in calls if call.call_id not in self._known]
        self._known = {call.call_id for call in calls}
        # A new call comes before one that is already being answered.
        ringing = [call for call in calls if call.status == RINGING]
        if current := (ringing or calls)[-1:]:
            self.call, self.state = current[0], current[0].status
        else:
            self.state = IDLE
        for listener in list(self._listeners):
            listener()
        for call in new:
            if call.status == RINGING:
                self._hass.bus.async_fire(EVENT_INCOMING_CALL, {
                    "call_id": call.call_id, "caller": call.caller,
                    "number": call.number, "name": call.name,
                })


# The gateway serves one account, so only one entry follows it.
DATA_INCOMING: HassKey[IncomingCalls] = HassKey("google_voice_incoming_calls")


@callback
def async_start(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if DATA_INCOMING in hass.data:
        return
    incoming = hass.data[DATA_INCOMING] = IncomingCalls(hass, entry)

    @callback
    def _stop() -> None:
        hass.data.pop(DATA_INCOMING)

    entry.async_on_unload(_stop)
    entry.async_create_background_task(hass, incoming.async_run(), "google_voice_incoming_calls")
