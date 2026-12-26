"""Follow calls to the Google Voice number and tell Home Assistant about them.

The dialplan sends the user event IncomingCall as soon as Google offers a call.
Asterisk's own events then say who picked up and when the call ended.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass

from aiohttp import web

EVENT = "IncomingCall"
RETRY_SECONDS = 5
# An empty line now and then, so that both sides notice a dead connection.
KEEPALIVE_SECONDS = 20
_LOG = logging.getLogger("gv_call_api")

_CHANNEL = re.compile(r"PJSIP/(.+)-[0-9a-f]+")
# What Asterisk and callers put where a name is missing.
_NO_NAME = {"", "<unknown>", "unknown", "anonymous", "unavailable", "restricted", "private"}


@dataclass
class IncomingCall:
    call_id: str
    number: str | None  # None when the caller hides it
    name: str | None    # None when Google sends none
    status: str = "ringing"  # then "answered"
    answered_by: str | None = None  # the extension, or "home-assistant"


def caller_number(value: str) -> str | None:
    """Return the number, or None for a caller who hides it."""
    # GVSIP adds a suffix after a dot.
    value = value.split(".")[0]
    return value if re.fullmatch(r"\+?[0-9]{3,15}", value) else None


def caller_name(value: str) -> str | None:
    """Return the name, or None for a placeholder or a number in its place."""
    value = value.strip()
    if value.lower() in _NO_NAME or not any(c.isalpha() for c in value):
        return None
    return value


class IncomingCalls:
    """The calls that ring or are answered now, from Asterisk's manager."""

    def __init__(self, connect: Callable[[], Awaitable]) -> None:
        self._connect = connect
        self.connected = False
        self.calls: dict[str, IncomingCall] = {}
        self._listeners: set[asyncio.Event] = set()

    def handle(self, event: dict[str, str]) -> None:
        kind, call_id = event.get("Event"), event.get("Uniqueid", "")
        if kind == "UserEvent" and event.get("UserEvent") == EVENT:
            if call_id in self.calls:
                return
            call = IncomingCall(call_id, caller_number(event.get("CallerIDNum", "")),
                                caller_name(event.get("CallerIDName", "")))
            self.calls[call_id] = call
        elif call_id not in self.calls:
            return
        elif kind == "DialEnd" and event.get("DialStatus") == "ANSWER":
            answered = _CHANNEL.fullmatch(event.get("DestChannel", ""))
            self.calls[call_id].status = "answered"
            self.calls[call_id].answered_by = answered.group(1) if answered else None
        elif kind == "Hangup":
            del self.calls[call_id]
        else:
            return
        self._changed()

    def _changed(self) -> None:
        for listener in self._listeners:
            listener.set()

    async def run(self) -> None:
        """Follow Asterisk for as long as the add-on runs."""
        while True:
            manager = None
            try:
                manager = await self._connect()
                self.connected = True
                while True:
                    self.handle(await manager.receive())
            except Exception as err:  # noqa: BLE001 (Asterisk starting, stopping or off)
                _LOG.debug("Not following calls: %s", err)
            finally:
                self.connected = False
                if manager:
                    manager.close()
                if self.calls:  # they ended with Asterisk
                    self.calls.clear()
                    self._changed()
            await asyncio.sleep(RETRY_SECONDS)

    async def stream(self, request: web.Request) -> web.StreamResponse:
        """Send {"calls": [...]} as a line of JSON now and after each change."""
        response = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
        await response.prepare(request)
        changed = asyncio.Event()
        self._listeners.add(changed)
        try:
            while True:
                changed.clear()
                calls = [asdict(call) for call in self.calls.values()]
                await response.write(json.dumps({"calls": calls}).encode() + b"\n")
                while not changed.is_set():
                    try:
                        await asyncio.wait_for(changed.wait(), KEEPALIVE_SECONDS)
                    except asyncio.TimeoutError:
                        await response.write(b"\n")
        except ConnectionError:
            pass  # Home Assistant went away
        finally:
            self._listeners.discard(changed)
        return response
