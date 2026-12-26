#!/usr/bin/env python3
"""Carry Asterisk's SIP to Google Voice over a WebSocket.

Google Voice's web app speaks SIP over a WebSocket (RFC 7118) to
wss://web.voice.telephony.goog/websocket. Asterisk can accept WebSocket
connections but cannot open one, so this relay sits between them:

    Asterisk --SIP over TCP--> 127.0.0.1:<port> --SIP over WSS--> Google

Each TCP connection from Asterisk gets its own WebSocket. SIP headers that name
a transport or an address are changed. Message bodies, and with them the calls'
audio setup, pass through untouched, except for the last point here:

- Asterisk's own Via and Contact addresses are replaced by a made-up
  ".invalid" host with transport WS, as browsers do, and put back on the way in.
- The relay's own Route entry, which Asterisk adds because the relay is its
  outbound proxy, is removed.
- REGISTER gets the Contact parameters, User-Agent and X-Google-Client-Info
  that Google's web app sends, and the Service-Route from Google's answer is
  added to every later request that starts a call (RFC 3608).
- A double CRLF keep-alive goes to Google every two minutes (RFC 5626).
- Google's Contact and Record-Route addresses are replaced by addresses of this
  relay that carry a token, and put back when Asterisk sends to them. That keeps
  every later request of a call going through the relay.
- Key presses that Google offers only at Opus's 48000 Hz clock are shown to
  Asterisk as 8000 Hz, the only one Asterisk 20 knows, and back in its answer.
  The clock only gives a key's length, so the keys themselves are not affected.

Usage: gv_ws_relay.py [--listen 127.0.0.1:5090] [--url wss://...]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

GOOGLE_URL = "wss://web.voice.telephony.goog/websocket"
GOOGLE_ORIGIN = "https://voice.google.com"
# Google's web app names itself in every request with this header, a protobuf
# of its version, its SIP stack and its browser (captured Dec 2026).
WEB_USER_AGENT = "GoogleVoice voice.web-frontend_20261210.00_p3/Birdsong v2.2.74"
# Google asks for CRLF keep-alives every 240 s (Via keep=240); send them sooner.
KEEPALIVE_SECONDS = 120
CLIENT_INFO = "Ci1Hb29nbGVWb2ljZSB2b2ljZS53ZWItZnJvbnRlbmRfMjAyNjEyMTAuMDBfcDMSEEJpcmRzb25nIHYyLjIuNzQYBSoQQ2hyb21lIDE1OS4wLjAuMA=="
FAKE_HOST_SUFFIX = ".invalid"
MAX_MESSAGE = 65535
_LOG = logging.getLogger("gv_ws_relay")

_COMPACT = {"v": "via", "m": "contact", "l": "content-length", "i": "call-id",
            "f": "from", "t": "to", "k": "supported", "c": "content-type"}
_URI_HOSTPORT = re.compile(r"^(sips?:)(?:([^@;>]*)@)?(\[[^\]]+\]|[^:;>?]+)(?::(\d+))?(.*)$",
                           re.IGNORECASE)


# Key presses in a call's audio setup (RFC 4733), at the two clocks in use.
_KEYS_8K = re.compile(rb"(a=rtpmap:\d+ telephone-event/)8000\b", re.IGNORECASE)
_KEYS_48K = re.compile(rb"(a=rtpmap:\d+ telephone-event/)48000\b", re.IGNORECASE)


class SipError(ValueError):
    """A message could not be read."""


@dataclass
class Message:
    start: str
    headers: list[tuple[str, str]]
    body: bytes

    @property
    def is_request(self) -> bool:
        return not self.start.startswith("SIP/2.0 ")

    def values(self, name: str) -> list[str]:
        return [v for n, v in self.headers if _canonical(n) == name]

    def encode(self) -> bytes:
        lines = [self.start]
        for name, value in self.headers:
            if _canonical(name) == "content-length":
                continue
            lines.append(f"{name}: {value}")
        lines.append(f"Content-Length: {len(self.body)}")
        return ("\r\n".join(lines) + "\r\n\r\n").encode() + self.body


def _canonical(name: str) -> str:
    name = name.strip().lower()
    return _COMPACT.get(name, name)


def parse(data: bytes) -> Message:
    head, sep, body = data.partition(b"\r\n\r\n")
    if not sep:
        raise SipError("no end of headers")
    lines = head.decode("utf-8", "replace").split("\r\n")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if line[:1] in (" ", "\t") and headers:  # folded line
            name, value = headers[-1]
            headers[-1] = (name, value + " " + line.strip())
            continue
        name, colon, value = line.partition(":")
        if not colon:
            raise SipError(f"bad header line {line!r}")
        headers.append((name.strip(), value.strip()))
    return Message(lines[0], headers, body)


def split_stream(buffer: bytearray) -> list[bytes]:
    """Take every complete SIP message off the front of a TCP stream buffer.

    Blank lines between messages are keep-alives and are dropped.
    """
    out = []
    while True:
        while buffer[:2] == b"\r\n":
            del buffer[:2]
        end = buffer.find(b"\r\n\r\n")
        if end < 0:
            if len(buffer) > MAX_MESSAGE:
                raise SipError("headers too long")
            return out
        match = re.search(rb"^(?:content-length|l)[ \t]*:[ \t]*(\d+)", bytes(buffer[:end]),
                          re.IGNORECASE | re.MULTILINE)
        length = int(match.group(1)) if match else 0
        total = end + 4 + length
        if total > MAX_MESSAGE:
            raise SipError("message too long")
        if len(buffer) < total:
            return out
        out.append(bytes(buffer[:total]))
        del buffer[:total]


def split_list(value: str) -> list[str]:
    """Split a header value on commas that are not inside <> or quotes."""
    parts, depth, quoted, current = [], 0, False, []
    for ch in value:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch == "<":
            depth += 1
        elif not quoted and ch == ">":
            depth -= 1
        elif ch == "," and not depth and not quoted:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(ch)
    if current:
        parts.append("".join(current).strip())
    return parts


def _uri_of(entry: str) -> tuple[str, str, str]:
    """Return (before, uri, after) for a name-addr or addr-spec entry."""
    if "<" in entry:
        start = entry.index("<")
        end = entry.index(">", start)
        return entry[:start + 1], entry[start + 1:end], entry[end:]
    uri, sep, params = entry.partition(";")
    return "", uri, sep + params


def _param(uri: str, name: str) -> str | None:
    match = re.search(rf";{name}=([^;>?]*)", uri, re.IGNORECASE)
    return match.group(1) if match else None


@dataclass
class Rewriter:
    """The address changes for one Asterisk connection, in both directions."""

    relay_host: str
    relay_port: int
    fake_host: str = field(default_factory=lambda: secrets.token_hex(6) + FAKE_HOST_SUFFIX)
    asterisk_addr: str | None = None   # host:port Asterisk put in its Contact
    # The web app's Contact parameters for REGISTER (device-id, +sip.instance).
    register_params: dict[str, str] = field(default_factory=dict)
    service_route: list[str] = field(default_factory=list)
    _vias: dict[str, str] = field(default_factory=dict)
    _tokens: dict[str, str] = field(default_factory=dict)
    _fast_keys: dict[str, None] = field(default_factory=dict)  # Call-IDs, see incoming()

    # ---------------------------------------------------------- to Google

    def outgoing(self, msg: Message) -> Message:
        headers = []
        top_via_done = False
        for name, value in msg.headers:
            kind = _canonical(name)
            if kind == "via" and msg.is_request and not top_via_done:
                values = split_list(value)
                values[0] = self._hide_via(values[0])
                value = ", ".join(values)
                top_via_done = True
            elif kind == "route" and msg.is_request:
                kept = [self._restore_route(v) for v in split_list(value)
                        if not self._is_relay_route(v)]
                if not kept:
                    continue
                value = ", ".join(kept)
            elif kind == "contact":
                value = ", ".join(self._hide_contact(v) for v in split_list(value))
                if msg.start.startswith("REGISTER "):
                    value = ", ".join(self._register_params(v) for v in split_list(value))
            elif kind == "user-agent":
                value = WEB_USER_AGENT
            headers.append((name, value))
        start = msg.start
        if msg.is_request:
            method, uri, version = start.split(" ", 2)
            start = f"{method} {self._restore_uri(uri)} {version}"
            if not msg.values("x-google-client-info"):
                headers.append(("X-Google-Client-Info", CLIENT_INFO))
            if (self.service_route and method not in ("REGISTER", "ACK", "CANCEL")
                    and "tag=" not in "".join(msg.values("to"))
                    and not any(_canonical(n) == "route" for n, _ in headers)):
                # RFC 3608: requests outside a call go through the Service-Route
                # that Google gave at sign-in.
                index = next(i for i, (n, _) in enumerate(headers) if _canonical(n) == "via")
                headers.insert(index + 1, ("Route", ", ".join(self.service_route)))
        body = msg.body
        if body and _call_id(msg) in self._fast_keys:
            body = _KEYS_8K.sub(rb"\g<1>48000", body)
        return Message(start, headers, body)

    def _register_params(self, entry: str) -> str:
        for name, value in self.register_params.items():
            if not re.search(rf";{re.escape(name)}=", entry, re.IGNORECASE):
                entry += f";{name}={value}"
        return entry

    def _hide_via(self, via: str) -> str:
        match = re.match(r"SIP/2\.0/(\w+)\s+([^;]+)(.*)$", via, re.IGNORECASE)
        if not match:
            return via
        branch = _param(via, "branch")
        if branch:
            self._vias[branch] = via
            if len(self._vias) > 512:
                self._vias.pop(next(iter(self._vias)))
        params = re.sub(r";(?:rport|received|keep|alias)(?:=[^;]*)?", "", match.group(3))
        return f"SIP/2.0/WSS {self.fake_host};rport;keep{params}"

    def _is_relay_route(self, entry: str) -> bool:
        _, uri, _ = _uri_of(entry)
        parsed = _URI_HOSTPORT.match(uri)
        return bool(parsed and parsed.group(3) in (self.relay_host, "localhost")
                    and int(parsed.group(4) or 5060) == self.relay_port
                    and _param(uri, "gvr") is None)

    def _restore_route(self, entry: str) -> str:
        before, uri, after = _uri_of(entry)
        return before + self._restore_uri(uri) + after if before else self._restore_uri(uri)

    def _restore_uri(self, uri: str) -> str:
        token = _param(uri, "gvr")
        return self._tokens.get(token, uri) if token else uri

    def _hide_contact(self, entry: str) -> str:
        if entry.strip() == "*":
            return entry
        before, uri, after = _uri_of(entry)
        parsed = _URI_HOSTPORT.match(uri)
        if not parsed or parsed.group(3) in (self.fake_host,) or _param(uri, "gvr"):
            # Google's own address that went through the relay: put it back.
            return before + self._restore_uri(uri) + after if parsed else entry
        scheme, user, host, port, rest = parsed.groups()
        self.asterisk_addr = f"{host}:{port}" if port else host
        rest = re.sub(r";transport=[^;>?]*", "", rest, flags=re.IGNORECASE)
        user_part = f"{user}@" if user else ""
        new = f"{scheme}{user_part}{self.fake_host};transport=wss{rest}"
        if not before:
            return f"<{new}>{after}"
        return before + new + after

    # ---------------------------------------------------------- to Asterisk

    def incoming(self, msg: Message) -> Message:
        headers = []
        top_via_done = False
        for name, value in msg.headers:
            kind = _canonical(name)
            if kind == "via" and not msg.is_request and not top_via_done:
                values = split_list(value)
                values[0] = self._show_via(values[0])
                value = ", ".join(values)
                top_via_done = True
            elif kind == "service-route":
                if not msg.is_request and msg.values("cseq")[0].endswith("REGISTER"):
                    self.service_route = split_list(value)
                continue  # Asterisk would try to reach it directly; the relay adds it
            elif kind == "record-route":
                value = ", ".join(self._tokenize(v, lr=True) for v in split_list(value))
            elif kind == "contact":
                value = ", ".join(self._incoming_contact(v) for v in split_list(value))
            headers.append((name, value))
        start = msg.start
        if msg.is_request:
            method, uri, version = start.split(" ", 2)
            start = f"{method} {self._show_own_uri(uri)} {version}"
        body = msg.body
        if _KEYS_48K.search(body) and not _KEYS_8K.search(body):
            self._fast_keys[_call_id(msg)] = None
            if len(self._fast_keys) > 64:
                self._fast_keys.pop(next(iter(self._fast_keys)))
            body = _KEYS_48K.sub(rb"\g<1>8000", body)
        return Message(start, headers, body)

    def _show_via(self, via: str) -> str:
        branch = _param(via, "branch")
        return self._vias.get(branch, via) if branch else via

    def _show_own_uri(self, uri: str) -> str:
        if self.asterisk_addr and self.fake_host in uri:
            uri = uri.replace(self.fake_host, self.asterisk_addr)
            return re.sub(r";transport=wss?\b", ";transport=tcp", uri, flags=re.IGNORECASE)
        return uri

    def _incoming_contact(self, entry: str) -> str:
        before, uri, after = _uri_of(entry)
        if self.fake_host in uri:  # our own binding, as in a REGISTER reply
            return before + self._show_own_uri(uri) + after
        return self._tokenize(entry, lr=False)

    def _tokenize(self, entry: str, *, lr: bool) -> str:
        before, uri, after = _uri_of(entry)
        token = secrets.token_hex(6)
        self._tokens[token] = uri
        if len(self._tokens) > 1024:
            self._tokens.pop(next(iter(self._tokens)))
        user = _URI_HOSTPORT.match(uri)
        user_part = f"{user.group(2)}@" if user and user.group(2) and not lr else ""
        new = (f"sip:{user_part}{self.relay_host}:{self.relay_port};transport=tcp"
               f"{';lr' if lr else ''};gvr={token}")
        if before:
            return before + new + after
        return f"<{new}>{after}"


def _call_id(msg: Message) -> str:
    return (msg.values("call-id") or [""])[0]


def _last4(uri: str) -> str:
    digits = re.sub(r"\D", "", uri.split("@")[0])
    return f"…{digits[-4:]}" if len(digits) >= 4 else "a private number"


def describe(msg: Message, direction: str) -> str | None:
    """A log line for the messages worth seeing in the add-on log, or None."""
    cseq = (msg.values("cseq") or [""])[0].split()
    method = cseq[1] if len(cseq) == 2 else ""
    if direction == "in" and not msg.is_request and method == "REGISTER":
        status = msg.start.split(" ", 2)[1]
        if status == "401":
            return None  # the normal password challenge
        if status.startswith("2"):
            return "Google Voice accepted the sign-in. Calls can come in and go out."
        return f"Google Voice refused the sign-in: {msg.start[8:]}"
    if msg.is_request and msg.start.startswith("INVITE ") \
            and "tag=" not in "".join(msg.values("to")):
        if direction == "in":
            line = f"Incoming call from {_last4((msg.values('from') or [''])[0].split(':', 1)[-1])}"
            if msg.body and b"telephone-event/" not in msg.body.lower():
                line += ". Google sends no key presses with it, so an extension can't be entered"
            return line
        return f"Outgoing call to {_last4(msg.start.split()[1].split(':', 1)[-1])}"
    if direction == "in" and not msg.is_request and method == "INVITE":
        status = msg.start.split(" ", 2)[1]
        if status not in ("100", "401", "407") and not status.startswith("18"):
            return f"Google Voice answered the call: {msg.start[8:]}"
    return None


class Relay:
    def __init__(self, url: str, host: str, port: int, origin: str = GOOGLE_ORIGIN,
                 sign_in: Path | None = None) -> None:
        self.url, self.host, self.port, self.origin = url, host, port, origin
        self.sign_in = sign_in
        self._session: aiohttp.ClientSession | None = None
        self._server: asyncio.base_events.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self._session = aiohttp.ClientSession()
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]
        _LOG.info("Relaying SIP from %s:%s to %s", self.host, self.port, self.url)

    async def close(self) -> None:
        if self._server:
            self._server.close()
            for writer in list(self._writers):
                writer.close()
            await self._server.wait_closed()
        if self._session:
            await self._session.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        rewriter = Rewriter(self.host, self.port, register_params=self._register_params())
        self._writers.add(writer)
        try:
            await self._bridge(reader, writer, rewriter)
        finally:
            self._writers.discard(writer)
            writer.close()

    def _register_params(self) -> dict[str, str]:
        """The web app's Contact parameters, from the integration's sign-in file."""
        params = {"reg-id": "1",
                  "+g.3gpp.icsi-ref": '"urn%3Aurn-7%3A3gpp-service.ims.icsi.mmtel"'}
        try:
            data = json.loads(self.sign_in.read_text()).get("data", {}) if self.sign_in else {}
        except (OSError, ValueError, AttributeError):
            data = {}
        if re.fullmatch(r"[0-9A-Fa-f-]{36}", str(data.get("instance_id", ""))):
            params["+sip.instance"] = f'"<urn:uuid:{data["instance_id"]}>"'
        if re.fullmatch(r"[A-Za-z0-9_-]{4,64}", str(data.get("device_id", ""))):
            params["device-id"] = f'"{data["device_id"]}"'
        return params

    async def _bridge(self, reader, writer, rewriter: Rewriter) -> None:
        try:
            ws = await self._session.ws_connect(
                self.url, protocols=("sip",), headers={"Origin": self.origin},
                heartbeat=30, max_msg_size=MAX_MESSAGE)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as err:
            _LOG.warning("Could not open the WebSocket to Google Voice: %s", err)
            return
        if ws.protocol != "sip":
            _LOG.warning("Google Voice did not agree to SIP on the WebSocket")
        _LOG.info("Connected an Asterisk connection to Google Voice")
        tasks = {
            asyncio.create_task(self._to_google(reader, ws, rewriter)),
            asyncio.create_task(self._to_asterisk(ws, writer, rewriter)),
            asyncio.create_task(self._keepalive(ws)),
        }
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            task.cancel()
        await ws.close()
        _LOG.info("Closed a connection to Google Voice")

    @staticmethod
    async def _keepalive(ws) -> None:
        # RFC 5626 keep-alive: a double CRLF, which Google answers with a CRLF.
        while True:
            await asyncio.sleep(KEEPALIVE_SECONDS)
            await ws.send_bytes(b"\r\n\r\n")

    async def _to_google(self, reader, ws, rewriter: Rewriter) -> None:
        buffer = bytearray()
        while data := await reader.read(8192):
            buffer += data
            for raw in split_stream(buffer):
                msg = rewriter.outgoing(parse(raw))
                _LOG.debug("to Google: %s", msg.start)
                if line := describe(msg, "out"):
                    _LOG.info(line)
                # Google's web app sends SIP in binary frames, so the relay does too.
                await ws.send_bytes(msg.encode())

    async def _to_asterisk(self, ws, writer, rewriter: Rewriter) -> None:
        async for frame in ws:
            if frame.type == aiohttp.WSMsgType.TEXT:
                raw = frame.data.encode()
            elif frame.type == aiohttp.WSMsgType.BINARY:
                raw = frame.data
            else:
                break
            if not raw.strip():
                continue
            try:
                msg = rewriter.incoming(parse(raw))
            except SipError as err:
                _LOG.warning("Dropped a message from Google Voice: %s", err)
                continue
            _LOG.debug("to Asterisk: %s", msg.start)
            if line := describe(msg, "in"):
                _LOG.info(line)
            writer.write(msg.encode())
            await writer.drain()


async def _main(args) -> None:
    host, _, port = args.listen.rpartition(":")
    relay = Relay(args.url, host or "127.0.0.1", int(port),
                  sign_in=Path(args.sign_in) if args.sign_in else None)
    await relay.start()
    try:
        await asyncio.Event().wait()
    finally:
        await relay.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen", default="127.0.0.1:5090")
    parser.add_argument("--url", default=GOOGLE_URL)
    parser.add_argument("--sign-in", help="the integration's sign-in file, for device-id")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s relay: %(message)s")
    asyncio.run(_main(args))


if __name__ == "__main__":
    main()
