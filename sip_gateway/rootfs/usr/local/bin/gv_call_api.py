#!/usr/bin/env python3
"""Place spoken calls for the Google Voice integration, and report incoming ones.

    Home Assistant --HTTP--> 127.0.0.1:5091 --manager--> Asterisk --> Google Voice

POST /call?number=+15551234567 with a WAV file as the body calls the number,
plays the file and answers when the call has ended:

    {"call_id": "...", "number": "+1...", "status": "completed",
     "answered": true, "duration": 12.3, "reason": "..."}

A call that was not placed gets a 4xx or 5xx answer with {"error": "..."}.

GET /incoming stays open and sends the calls to the Google Voice number that
ring or are answered now, as a line of JSON after each change, see
incoming_calls.py.

Only this machine can connect, and every request needs the key that the
integration keeps in Home Assistant's private storage. The number has to be in
the add-on's call_numbers option, and pass call_rules.py, whoever asks.
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import io
import json
import logging
import secrets
import time
import wave
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import web

from call_rules import NumberRefused, check_number, is_allowed
from incoming_calls import IncomingCalls

RATE = 16000
MAX_SECONDS = 120
RING_SECONDS = 45
# The dialplan's wait for the other side to stop talking, plus some slack.
EXTRA_SECONDS = 40
_BAD_KEY = "The key does not match the one in Home Assistant's storage"
_LOG = logging.getLogger("gv_call_api")

# Q.850 causes that Asterisk gives a call that was not answered.
_BUSY, _NO_ANSWER, _REJECTED = (17,), (18, 19), (21,)


class ManagerError(Exception):
    """Asterisk's manager could not be used."""


def read_wav(data: bytes) -> bytes:
    """Return the samples of a 16 kHz mono 16-bit WAV file."""
    try:
        with wave.open(io.BytesIO(data)) as wav:
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
                raise ValueError("the audio must be 16 kHz, mono, 16-bit")
            # The length in the header is wrong when the file was streamed.
            samples = wav.readframes(MAX_SECONDS * RATE + 1)
    except (wave.Error, EOFError) as err:
        raise ValueError(f"the audio is not a WAV file: {err}") from err
    if not samples:
        raise ValueError("the audio is empty")
    if len(samples) > MAX_SECONDS * RATE * 2:
        raise ValueError(f"the message takes longer than {MAX_SECONDS} seconds to say")
    return samples


@dataclass
class Call:
    """What Asterisk has reported about one call."""

    call_id: str
    answered_at: float | None = None
    played: bool = False
    cause: int | None = None
    cause_text: str = ""
    refused: bool = False  # it was never answered
    ended: bool = False
    started_at: float = field(default_factory=time.monotonic)

    def handle(self, event: dict[str, str]) -> None:
        kind = event.get("Event")
        if kind == "OriginateResponse" and event.get("ActionID") == self.call_id:
            if event.get("Response") == "Success":
                self.answered_at = self.answered_at or time.monotonic()
            else:
                self.refused = True
        elif kind == "UserEvent" and event.get("CallID") == self.call_id:
            self.played = event.get("Status") == "SUCCESS"
        elif event.get("Uniqueid") == self.call_id:
            if kind == "Newstate" and event.get("ChannelStateDesc") == "Up":
                self.answered_at = self.answered_at or time.monotonic()
            elif kind in ("HangupRequest", "Hangup"):
                self.cause = int(event.get("Cause") or 0) or self.cause
                self.cause_text = event.get("Cause-txt", "")
                self.ended = kind == "Hangup"

    def result(self, number: str) -> dict:
        now = time.monotonic()
        if self.answered_at:
            status = "completed" if self.played else "hung_up"
            reason = ("The whole message was played, to a person or to voicemail" if self.played
                      else "The call ended before the message was finished")
        elif self.cause in _BUSY:
            status, reason = "busy", "The line is busy"
        elif self.cause in _REJECTED:
            status, reason = "rejected", "The call was refused"
        elif self.cause in _NO_ANSWER or now - self.started_at >= RING_SECONDS - 1:
            status, reason = "no_answer", "Nobody answered"
        else:
            status = "failed"
            reason = self.cause_text or "Asterisk could not place the call"
        return {
            "call_id": self.call_id, "number": number, "status": status,
            "answered": self.answered_at is not None,
            "duration": round(now - self.answered_at, 1) if self.answered_at else 0.0,
            "reason": reason,
        }


class Manager:
    """One connection to Asterisk's manager interface (AMI)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer

    @classmethod
    async def connect(cls, port: int, secret: str, user: str = "calls") -> "Manager":
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError as err:
            raise ManagerError("Asterisk is not ready") from err
        manager = cls(reader, writer)
        try:
            await reader.readline()  # the greeting
            await manager.send({"Action": "Login", "Username": user, "Secret": secret,
                                "ActionID": "login"})
            while (reply := await manager.receive()).get("ActionID") != "login":
                pass
            if reply.get("Response") != "Success":
                raise ManagerError("Asterisk refused the add-on's own sign-in")
        except BaseException:
            manager.close()
            raise
        return manager

    async def send(self, fields: dict[str, str]) -> None:
        text = "".join(f"{name}: {value}\r\n" for name, value in fields.items())
        try:
            self._writer.write((text + "\r\n").encode())
            await self._writer.drain()
        except OSError as err:
            raise ManagerError("Asterisk stopped") from err

    async def receive(self) -> dict[str, str]:
        fields: dict[str, str] = {}
        while True:
            try:
                raw = await self._reader.readline()
            except OSError as err:
                raise ManagerError("Asterisk stopped") from err
            if not raw:
                raise ManagerError("Asterisk stopped")
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                if fields:
                    return fields
                continue
            name, _, value = line.partition(":")
            fields[name.strip()] = value.strip()

    def close(self) -> None:
        self._writer.close()


class CallApi:
    def __init__(self, *, options: Path, key_file: Path, secret_file: Path,
                 audio_dir: Path, manager_port: int) -> None:
        self._options, self._key_file, self._secret_file = options, key_file, secret_file
        self._audio_dir, self._manager_port = audio_dir, manager_port
        self._busy = False
        self.incoming = IncomingCalls(self._watch)

    async def _watch(self) -> Manager:
        return await Manager.connect(
            self._manager_port, self._secret_file.read_text().strip(), "incoming")

    def app(self) -> web.Application:
        app = web.Application(client_max_size=(MAX_SECONDS + 5) * RATE * 2)
        app.router.add_post("/call", self._handle)
        app.router.add_get("/incoming", self._handle_incoming)
        app.cleanup_ctx.append(self._follow_incoming)
        return app

    async def _follow_incoming(self, _app: web.Application) -> AsyncIterator[None]:
        task = asyncio.create_task(self.incoming.run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _handle_incoming(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return _error(401, _BAD_KEY)
        return await self.incoming.stream(request)

    def _authorized(self, request: web.Request) -> bool:
        try:
            key = json.loads(self._key_file.read_text())["data"]["key"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        given = request.headers.get("Authorization", "")
        return (isinstance(key, str) and len(key) >= 32
                and hmac.compare_digest(given.encode(), f"Bearer {key}".encode()))

    async def _handle(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return _error(401, _BAD_KEY)
        options = json.loads(self._options.read_text())
        try:
            number = check_number(request.query.get("number", ""))
        except NumberRefused as err:
            return _error(403, f"Not called: {err}")
        # render_config.py has checked the option.
        allowed = tuple("any" if n.strip().lower() == "any" else check_number(n)
                        for n in options.get("call_numbers") or [])
        if not is_allowed(number, allowed):
            return _error(403, f"Not called: {number} is not in the add-on's call_numbers option")
        if (options.get("google_voice_mode") or "off") == "off":
            return _error(503, "Google Voice is off in the add-on's options")
        if self._busy:
            return _error(409, "Another call is in progress")
        self._busy = True
        try:
            samples = read_wav(await request.read())
            return web.json_response(await self._call(
                number, samples, hide=options.get("hide_caller_id") is True))
        except ValueError as err:
            return _error(400, str(err))
        except ManagerError as err:
            _LOG.warning("Call to …%s: %s", number[-4:], err)
            return _error(502, str(err))
        finally:
            self._busy = False

    async def _call(self, number: str, samples: bytes, *, hide: bool) -> dict:
        call = Call(secrets.token_hex(8))
        self._audio_dir.mkdir(parents=True, exist_ok=True)
        audio = self._audio_dir / f"{call.call_id}.sln16"
        manager = await Manager.connect(self._manager_port, self._secret_file.read_text().strip())
        try:
            audio.write_bytes(samples)
            _LOG.info("Calling …%s for Home Assistant", number[-4:])
            await manager.send({
                "Action": "Originate",
                "ActionID": call.call_id,
                "ChannelId": call.call_id,
                "Channel": f"PJSIP/{number}@google-voice",
                # Google shows the account's own number, whatever is set here. But
                # with nothing set, Asterisk names the caller "Anonymous", and
                # Google then hides the number.
                **({} if hide else {"CallerID": "<0>"}),
                "Context": "announce", "Exten": "s", "Priority": "1",
                "Timeout": str(RING_SECONDS * 1000),
                "Codecs": "opus",
                "Variable": f"GV_MESSAGE={audio.with_suffix('')},GV_CALL_ID={call.call_id}",
                "Async": "true",
            })
            limit = RING_SECONDS + EXTRA_SECONDS + len(samples) / (RATE * 2)
            try:
                await asyncio.wait_for(self._follow(manager, call), limit)
            except asyncio.TimeoutError:
                await manager.send({"Action": "Hangup", "Channel": call.call_id})
        finally:
            manager.close()
            audio.unlink(missing_ok=True)
        result = call.result(number)
        _LOG.info("Call to …%s: %s (%s)", number[-4:], result["status"], result["reason"])
        return result

    @staticmethod
    async def _follow(manager: Manager, call: Call) -> None:
        while not call.ended:
            try:
                # The Hangup event, with the cause, can come just after the
                # refusal. A call that never got a channel has none.
                message = await asyncio.wait_for(manager.receive(), 2 if call.refused else None)
            except asyncio.TimeoutError:
                if call.refused:
                    return
                raise
            if (message.get("Response") == "Error"
                    and message.get("ActionID") == call.call_id):
                raise ManagerError(f"Asterisk refused the call: {message.get('Message')}")
            call.handle(message)


def _error(status: int, text: str) -> web.Response:
    return web.json_response({"error": text}, status=status)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--manager-port", type=int, required=True)
    parser.add_argument("--options", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--manager-secret", type=Path, required=True)
    parser.add_argument("--audio-dir", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s calls: %(message)s")
    api = CallApi(options=args.options, key_file=args.key, secret_file=args.manager_secret,
                  audio_dir=args.audio_dir, manager_port=args.manager_port)
    web.run_app(api.app(), host="127.0.0.1", port=args.port, access_log=None, print=None,
                shutdown_timeout=1)


if __name__ == "__main__":
    main()
