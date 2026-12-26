"""The incoming call sensor and event, with the SIP gateway add-on faked."""
import asyncio
import json
from unittest.mock import patch

import pytest
from aiohttp import web
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry, async_capture_events,
)

from custom_components.google_voice import incoming
from custom_components.google_voice.api import Inbox
from custom_components.google_voice.const import DOMAIN

SENSOR = "sensor.google_voice_incoming_call"
MOM = {"call_id": "1.1", "number": "+15557654321", "name": None,
       "status": "ringing", "answered_by": None}


class Gateway:
    """The add-on's /incoming, sending what the test tells it to."""

    def __init__(self):
        self.lines = asyncio.Queue()
        self.keys = []
        self.status = 200

    async def handle(self, request):
        self.keys.append(request.headers["Authorization"])
        if self.status != 200:
            return web.Response(status=self.status)
        response = web.StreamResponse()
        await response.prepare(request)
        while (calls := await self.lines.get()) is not None:
            await response.write(json.dumps({"calls": calls}).encode() + b"\n\n")
        return response


@pytest.fixture
async def gateway(hass, aiohttp_server, socket_enabled):
    fake = Gateway()
    app = web.Application()
    app.router.add_get("/incoming", fake.handle)
    server = await aiohttp_server(app)
    with (patch.object(incoming, "INCOMING_URL", str(server.make_url("/incoming"))),
          patch.object(incoming, "RETRY_SECONDS", 0.05),
          patch("custom_components.google_voice.sip_sign_in.SignInKeeper.async_start"),
          patch("custom_components.google_voice.api.GoogleVoiceClient.list_threads",
                return_value=Inbox([]))):
        yield fake
        fake.lines.put_nowait(None)


async def add_entry(hass, **options):
    entry = MockConfigEntry(domain=DOMAIN, data={"auth_token": "x"}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def until(hass, state):
    for _ in range(200):
        await asyncio.sleep(0.01)
        if hass.states.get(SENSOR).state == state:
            return hass.states.get(SENSOR).attributes
    pytest.fail(f"never {state}: {hass.states.get(SENSOR)}")


async def test_a_call_from_ring_to_hang_up(hass, gateway, hass_storage):
    events = async_capture_events(hass, "google_voice_incoming_call")
    await add_entry(hass, caller_names=["Mom: (555) 765-4321"])
    await until(hass, "unavailable")
    gateway.lines.put_nowait([])
    assert (await until(hass, "idle"))["caller"] is None

    gateway.lines.put_nowait([MOM])
    shown = await until(hass, "ringing")
    assert (shown["caller"], shown["name"], shown["number"]) == ("Mom", "Mom", "+15557654321")
    assert shown["call_event"] == "google_voice_incoming_call"
    gateway.lines.put_nowait([{**MOM, "status": "answered", "answered_by": "101"}])
    assert (await until(hass, "answered"))["answered_by"] == "101"
    gateway.lines.put_nowait([])
    assert (await until(hass, "idle"))["caller"] == "Mom"  # who it was

    assert [e.data for e in events] == [
        {"call_id": "1.1", "caller": "Mom", "number": "+15557654321", "name": "Mom"}]
    key = hass_storage["google_voice.call_gateway"]["data"]["key"]
    assert gateway.keys == [f"Bearer {key}"]


async def test_callers_without_a_name(hass, gateway):
    events = async_capture_events(hass, "google_voice_incoming_call")
    await add_entry(hass)
    gateway.lines.put_nowait([MOM])
    assert (await until(hass, "ringing"))["caller"] == "555-765-4321"
    # A second call while the first is answered, by someone who hides the number.
    first = {**MOM, "status": "answered", "answered_by": "101"}
    gateway.lines.put_nowait([first])
    await until(hass, "answered")
    gateway.lines.put_nowait([first, {**MOM, "call_id": "2.1", "number": None}])
    shown = await until(hass, "ringing")
    assert (shown["caller"], shown["number"]) == ("Unknown caller", None)
    gateway.lines.put_nowait([first])
    assert (await until(hass, "answered"))["call_id"] == "1.1"
    assert [e.data["call_id"] for e in events] == ["1.1", "2.1"]


async def test_gateway_stops_and_returns(hass, gateway):
    entry = await add_entry(hass)
    gateway.lines.put_nowait([MOM])
    await until(hass, "ringing")
    gateway.status = 404  # as an add-on that is too old
    gateway.lines.put_nowait(None)
    await until(hass, "unavailable")
    gateway.status = 200
    gateway.lines.put_nowait([])
    await until(hass, "idle")
    assert await hass.config_entries.async_reload(entry.entry_id)
    gateway.lines.put_nowait([MOM])
    gateway.lines.put_nowait([MOM])  # one may go to the closed connection
    await until(hass, "ringing")


async def test_names_are_checked(hass, gateway):
    entry = await add_entry(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    for bad in ("Mom", "Mom: 12", ": +15557654321"):
        flow = await hass.config_entries.options.async_configure(
            flow["flow_id"], {"caller_names": ["Dad: 5557654322", bad]})
        assert flow["errors"] == {"base": "invalid_caller_name"}
        assert flow["description_placeholders"] == {"detail": bad}
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"caller_names": ["Mom: 5557654321", " "]})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    gateway.lines.put_nowait([MOM])  # used without a reload
    assert (await until(hass, "ringing"))["caller"] == "Mom"
