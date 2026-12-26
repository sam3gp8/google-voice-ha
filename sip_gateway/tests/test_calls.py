"""Calls that Home Assistant starts, through a real Asterisk and a fake Google.

No call leaves the machine.
"""
from __future__ import annotations

import asyncio
import io
import json
import math
import re
import socket
import struct
import threading
import time
import wave
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

import gv_call_api
import render_config as rc
from sipua import UA
from test_asterisk import (  # noqa: F401 (fixtures)
    RELAY_PORT, SIGN_IN, SIP_PORT, _wait, gateway, google, in_thread, options, pytestmark,
)

KEY = "k" * 43
SECRET = "manager-secret-for-tests"
NUMBER = "+15552345678"


def tone(seconds: float, rate: int = 16000) -> bytes:
    return b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
                    for i in range(int(seconds * rate)))


def wav(seconds: float = 0.5, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(tone(seconds, rate))
    return out.getvalue()


class Api:
    def __init__(self, google, tmp_path, raw) -> None:
        self.google, self.raw = google, raw
        self.options = tmp_path / "options.json"
        self.options.write_text(json.dumps(raw))
        self.audio = tmp_path / "audio"
        (tmp_path / "key").write_text(json.dumps({"data": {"key": KEY}}))
        (tmp_path / "secret").write_text(SECRET)
        self.api = gv_call_api.CallApi(
            options=self.options, key_file=tmp_path / "key", secret_file=tmp_path / "secret",
            audio_dir=self.audio, manager_port=rc.MANAGER_PORT)

    async def start(self):
        self.runner = web.AppRunner(self.api.app(), handler_cancellation=True)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def _post(self, number, body, key):
        async with aiohttp.ClientSession() as session, session.post(
                f"http://127.0.0.1:{self.port}/call", params={"number": number}, data=body,
                headers={"Authorization": f"Bearer {key}"}) as response:
            return response.status, await response.json()

    def call(self, number=NUMBER, body=None, key=KEY):
        return self.google.run(self._post(number, body or wav(), key), timeout=60)


@pytest.fixture
def api(google, tmp_path):  # noqa: F811
    apis = []

    def make(**extra):
        raw = options(**{"google_voice_mode": "web", "relay_port": RELAY_PORT,
                         "call_numbers": [NUMBER], **extra})
        made = Api(google, tmp_path, raw)
        google.run(made.start())
        apis.append(made)
        return made

    yield make
    for made in apis:
        google.run(made.runner.cleanup())


def render(made):
    return rc.render(rc.parse_options(made.raw), SIGN_IN, SECRET)


def start(gateway, google, made):  # noqa: F811
    cli = gateway(None, files=render(made))
    google.run(_wait(google.registered.wait()), timeout=20)
    return cli


def test_answered_call_plays_the_message_and_hangs_up(gateway, google, api):  # noqa: F811
    made = api()
    start(gateway, google, made)
    google.answers["INVITE"] = "200 OK"
    status, result = made.call("555-234-5678")
    assert status == 200, result
    assert result["status"] == "completed" and result["answered"] is True
    assert result["number"] == NUMBER and result["duration"] > 1
    invites = [m for m in google.received if m.start.startswith("INVITE")]
    assert invites[0].start == f"INVITE sip:{NUMBER}@{rc.WEB_SIP_DOMAIN} SIP/2.0"
    assert any(m.start.startswith("BYE") for m in google.received)
    # Google hides the account's number from the other side if this says Anonymous.
    for invite in invites:
        assert invite.values("from")[0].startswith(f"<sip:{SIGN_IN.username}@")
        assert not invite.values("privacy")
    assert list(made.audio.iterdir()) == []


@pytest.mark.parametrize(("answer", "expected"), [
    ("486 Busy Here", "busy"), ("603 Decline", "rejected"), ("480 Temporarily Unavailable",
                                                             "no_answer"),
    ("503 Service Unavailable", "failed")])
def test_unanswered_calls_say_why(gateway, google, api, answer, expected):  # noqa: F811
    made = api()
    start(gateway, google, made)
    google.answers["INVITE"] = answer
    status, result = made.call()
    assert (status, result["status"], result["answered"]) == (200, expected, False), result


def test_nobody_answers_and_only_one_call_at_a_time(gateway, google, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(gv_call_api, "RING_SECONDS", 4)
    made = api()
    start(gateway, google, made)
    google.answers["INVITE"] = "180 Ringing"
    thread, first = in_thread(made.call)
    time.sleep(1.5)
    assert made.call() == (409, {"error": "Another call is in progress"})
    thread.join()
    assert first["value"][1]["status"] == "no_answer", first
    assert any(m.start.startswith("CANCEL") for m in google.received)
    google.answers["INVITE"] = "486 Busy Here"
    assert made.call()[1]["status"] == "busy"  # free again


def test_hiding_the_number(gateway, google, api):  # noqa: F811
    """From phones and from Home Assistant alike, and still from the account."""
    made = api(hide_caller_id=True)
    start(gateway, google, made)
    phone = UA("101", "secret-101", SIP_PORT)
    try:
        phone.register()
        assert phone.call("5552345678").startswith("SIP/2.0 486")
    finally:
        phone.close()
    assert made.call()[1]["status"] == "busy"
    senders = [m.values("from")[0] for m in google.received if m.start.startswith("INVITE")]
    assert len(senders) >= 2
    for sender in senders:
        assert sender.startswith(f'"Anonymous" <sip:{SIGN_IN.username}@{rc.WEB_SIP_DOMAIN}>')


def test_refused_requests_place_no_call(google, api):  # noqa: F811
    made = api()
    assert made.call(key="wrong")[0] == 401
    for number, why in [("911", "emergency"), ("+15552345679", "call_numbers"),
                        ("+19005550100", "premium")]:
        status, result = made.call(number)
        assert status == 403 and why in result["error"]
    assert made.call(body=b"not audio")[0] == 400
    assert made.call(body=wav(rate=8000))[0] == 400
    # Asterisk is not running in this test.
    assert made.call() == (502, {"error": "Asterisk is not ready"})
    assert not [m for m in google.received if m.start.startswith("INVITE")]


def test_no_numbers_or_no_google_voice(google, api):  # noqa: F811
    assert "call_numbers" in api(call_numbers=[]).call()[1]["error"]
    status, result = api(google_voice_mode="off").call()
    assert status == 503 and "off" in result["error"]


def test_no_key_yet(google, api, tmp_path):  # noqa: F811
    made = api()
    (tmp_path / "key").write_text(json.dumps({"data": {"key": ""}}))
    assert made.call(key="")[0] == 401


# ---------------------------------------------------- what the other side hears

class Callee:
    """Answers one call in ulaw, talks for a while and records what it hears."""

    def __init__(self, talk: float, hang_up_after: float | None = None) -> None:
        self.ua = UA("callee", "", SIP_PORT)
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp.bind(("127.0.0.1", 40000))
        self.rtp.settimeout(0.05)
        self.talk, self.hang_up_after = talk, hang_up_after
        self.loud: list[float] = []  # when a loud packet came, from the pickup
        self.done = threading.Event()

    def run(self) -> None:
        dialog = self.ua.answer_call(codec="PCMU")
        picked_up = time.monotonic()
        peer, seq = ("127.0.0.1", int(dialog["media_port"])), 0
        while not self.done.is_set():
            now = time.monotonic() - picked_up
            if self.hang_up_after and now > self.hang_up_after:
                self.ua.hang_up(dialog)
                return
            try:
                data, _ = self.rtp.recvfrom(2048)
                if sum(b not in (0xFF, 0x7F, 0xFE, 0x7E) for b in data[12:]) > 80:
                    self.loud.append(now)
            except socket.timeout:
                pass
            # A greeting: loud noise in ulaw, one packet each 20 ms.
            while seq * 0.02 < min(now, self.talk):
                payload = bytes(0x10 if i // 9 % 2 else 0x90 for i in range(160))
                self.rtp.sendto(struct.pack("!BBHII", 0x80, 0, seq, seq * 160, 7) + payload, peer)
                seq += 1

    def close(self) -> None:
        self.done.set()
        self.ua.close()
        self.rtp.close()


def plain_trunk(made, port):
    """The real dialplan, with a plain SIP phone where Google would be."""
    files = render(made)
    raw = {**made.raw, "google_voice_mode": "off"}
    files["pjsip.conf"] = rc.render(rc.parse_options(raw))["pjsip.conf"] + "\n".join([
        "", "[google-voice]", "type=endpoint", "context=from-google-voice", "disallow=all",
        "allow=opus,ulaw", "aors=google-voice", "direct_media=no",
        "[google-voice]", "type=aor", f"contact=sip:callee@127.0.0.1:{port}", ""])
    return files


def test_message_is_heard_after_the_greeting(gateway, google, api):  # noqa: F811
    made = api()
    callee = Callee(talk=3)
    try:
        gateway(None, files=plain_trunk(made, callee.ua.port))
        thread, _ = in_thread(callee.run)
        status, result = made.call(body=wav(2))
        callee.done.set()
        thread.join()
        assert result["status"] == "completed", result
        assert callee.loud, "the message was not heard"
        assert callee.loud[0] > 3.5  # not over the greeting
        assert 1.8 < callee.loud[-1] - callee.loud[0] < 2.3  # all of it, once
    finally:
        callee.close()


def test_hanging_up_during_the_message(gateway, google, api):  # noqa: F811
    made = api()
    callee = Callee(talk=0, hang_up_after=4)
    try:
        gateway(None, files=plain_trunk(made, callee.ua.port))
        thread, _ = in_thread(callee.run)
        _, result = made.call(body=wav(10))
        thread.join()
        assert (result["status"], result["answered"]) == ("hung_up", True), result
    finally:
        callee.close()


# ---------------------------------------------------------- who is calling

class Watcher:
    """Reads /incoming as the integration does."""

    def __init__(self, made) -> None:
        self.seen: list[list[dict]] = []
        self._thread = asyncio.run_coroutine_threadsafe(self._run(made), made.google.loop)

    async def _run(self, made) -> None:
        async with aiohttp.ClientSession() as session, session.get(
                f"http://127.0.0.1:{made.port}/incoming",
                headers={"Authorization": f"Bearer {KEY}"}) as response:
            assert response.status == 200
            async for line in response.content:
                if line.strip():
                    self.seen.append(json.loads(line)["calls"])

    def until(self, count: int) -> list[list[dict]]:
        deadline = time.monotonic() + 15
        while len(self.seen) < count and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.seen

    def close(self) -> None:
        self._thread.cancel()


def ring(google, call_id, **changes):  # noqa: F811
    target = re.search(r"<([^>]+)>", google.contact).group(1)
    invite = google.invite(target, call_id)
    for old, new in changes.get("replace", {}).items():
        assert old in invite
        invite = invite.replace(old, new)
    google.run(google.send(invite))


def follow(gateway, google, made):  # noqa: F811
    start(gateway, google, made)
    deadline = time.monotonic() + 15
    while not made.api.incoming.connected and time.monotonic() < deadline:
        time.sleep(0.05)
    watcher = Watcher(made)
    assert watcher.until(1) == [[]]
    return watcher


def test_incoming_call_is_reported_until_it_ends(gateway, google, api):  # noqa: F811
    made = api(call_numbers=[])  # works without letting Home Assistant call out
    watcher = follow(gateway, google, made)
    phone = UA("101", "secret-101", SIP_PORT)
    try:
        phone.register()
        thread, answered = in_thread(lambda: phone.answer_call(codec="opus"))
        ring(google, "call-1")
        thread.join()
        assert len(watcher.until(3)) == 3
        phone.hang_up(answered["value"])
        _, ringing, picked_up, ended = watcher.until(4)
        call_id = ringing[0]["call_id"]
        assert ringing == [{"call_id": call_id, "number": "+15557654321", "name": "Caller",
                            "status": "ringing", "answered_by": None}]
        assert picked_up == [{**ringing[0], "status": "answered", "answered_by": "101"}]
        assert ended == []
    finally:
        watcher.close()
        phone.close()


def test_a_caller_in_the_menu_is_ringing_until_a_person_answers(gateway, google, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rc, "MENU_GREETING", str(
        Path(rc.__file__).parents[2] / "share/gv-gateway/extension-menu"))
    watcher = follow(gateway, google, api(extension_calling=True, call_menu=True))
    phone = UA("101", "secret-101", SIP_PORT)
    try:
        phone.register()
        ring(google, "call-3")
        assert watcher.until(2)[1][0]["status"] == "ringing"
        answered = phone.answer_call(timeout=25, codec="opus")
        phone.hang_up(answered)
        seen = watcher.until(4)
        assert [[(c["status"], c["answered_by"]) for c in calls] for calls in seen] == [
            [], [("ringing", None)], [("answered", "101")], []]
    finally:
        watcher.close()
        phone.close()


def test_hidden_caller_and_nobody_signed_in(gateway, google, api):  # noqa: F811
    watcher = follow(gateway, google, api())
    try:
        ring(google, "call-2", replace={'"Caller" <sip:+15557654321@':
                                        '"Anonymous" <sip:anonymous@'})
        _, ringing, ended = watcher.until(3)
        assert (ringing[0]["number"], ringing[0]["name"]) == (None, None)
        assert ended == []
    finally:
        watcher.close()


def test_calls_out_are_not_incoming(gateway, google, api):  # noqa: F811
    made = api()
    watcher = follow(gateway, google, made)
    google.answers["INVITE"] = "486 Busy Here"
    try:
        assert made.call()[1]["status"] == "busy"
        assert watcher.seen == [[]]
    finally:
        watcher.close()


def test_incoming_needs_the_key(google, api):  # noqa: F811
    made = api()

    async def get():
        async with aiohttp.ClientSession() as session, session.get(
                f"http://127.0.0.1:{made.port}/incoming") as response:
            return response.status

    assert google.run(get()) == 401


def test_the_reporting_user_cannot_place_calls(gateway, google, api):  # noqa: F811
    made = api()
    start(gateway, google, made)

    async def originate():
        manager = await gv_call_api.Manager.connect(rc.MANAGER_PORT, SECRET, "incoming")
        try:
            await manager.send({"Action": "Originate", "ActionID": "x", "Async": "true",
                                "Channel": f"PJSIP/{NUMBER}@google-voice",
                                "Context": "announce", "Exten": "s", "Priority": "1"})
            while (reply := await manager.receive()).get("ActionID") != "x":
                pass
            return reply
        finally:
            manager.close()

    reply = google.run(originate())
    assert reply["Response"] == "Error" and "ermission" in reply["Message"]
