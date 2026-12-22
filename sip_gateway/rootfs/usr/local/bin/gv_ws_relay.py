#!/usr/bin/env python3
"""Carry Asterisk's SIP to Google Voice over a WebSocket.

Google Voice's web app speaks SIP over a WebSocket (RFC 7118) to
wss://web.voice.telephony.goog/websocket. Asterisk can accept WebSocket
connections but cannot open one, so this relay sits between them:

    Asterisk --SIP over TCP--> 127.0.0.1:<port> --SIP over WSS--> Google

Each TCP connection from Asterisk gets its own WebSocket. Only SIP headers that
name a transport or an address are changed; message bodies, and with them the
calls' audio setup, pass through untouched:

- Asterisk's own Via and Contact addresses are replaced by a made-up
  ".invalid" host with transport WS, as browsers do, and put back on the way in.
- The relay's own Route entry, which Asterisk adds because the relay is its
  outbound proxy, is removed.
- Google's Contact and Record-Route addresses are replaced by addresses of this
  relay that carry a token, and put back when Asterisk sends to them. That keeps
  every later request of a call going through the relay.

Usage: gv_ws_relay.py [--listen 127.0.0.1:5090] [--url wss://...]
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import re
import secrets
from dataclasses import dataclass, field

import aiohttp

GOOGLE_URL = "wss://web.voice.telephony.goog/websocket"
GOOGLE_ORIGIN = "https://voice.google.com"
# Google's web app names itself in every request with this header, a protobuf
# of its version, its SIP stack and its browser (captured Dec 2026).
CLIENT_INFO = "Ci1Hb29nbGVWb2ljZSB2b2ljZS53ZWItZnJvbnRlbmRfMjAyNjEyMTAuMDBfcDMSEEJpcmRzb25nIHYyLjIuNzQYBSoQQ2hyb21lIDE1OS4wLjAuMA=="
FAKE_HOST_SUFFIX = ".invalid"
MAX_MESSAGE = 65535
_LOG = logging.getLogger("gv_ws_relay")

_COMPACT = {"v": "via", "m": "contact", "l": "content-length", "i": "call-id",
            "f": "from", "t": "to", "k": "supported", "c": "content-type"}
_URI_HOSTPORT = re.compile(r"^(sips?:)(?:([^@;>]*)@)?(\[[^\]]+\]|[^:;>?]+)(?::(\d+))?(.*)$",
                           re.IGNORECASE)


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
    _vias: dict[str, str] = field(default_factory=dict)
    _tokens: dict[str, str] = field(default_factory=dict)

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
            headers.append((name, value))
        start = msg.start
        if msg.is_request:
            method, uri, version = start.split(" ", 2)
            start = f"{method} {self._restore_uri(uri)} {version}"
            if not msg.values("x-google-client-info"):
                headers.append(("X-Google-Client-Info", CLIENT_INFO))
        return Message(start, headers, msg.body)

    def _hide_via(self, via: str) -> str:
        match = re.match(r"SIP/2\.0/(\w+)\s+([^;]+)(.*)$", via, re.IGNORECASE)
        if not match:
            return via
        branch = _param(via, "branch")
        if branch:
            self._vias[branch] = via
            if len(self._vias) > 512:
                self._vias.pop(next(iter(self._vias)))
        params = re.sub(r";(?:rport|received)(?:=[^;]*)?", "", match.group(3))
        return f"SIP/2.0/WSS {self.fake_host};rport{params}"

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
            elif kind == "record-route":
                value = ", ".join(self._tokenize(v, lr=True) for v in split_list(value))
            elif kind == "contact":
                value = ", ".join(self._incoming_contact(v) for v in split_list(value))
            headers.append((name, value))
        start = msg.start
        if msg.is_request:
            method, uri, version = start.split(" ", 2)
            start = f"{method} {self._show_own_uri(uri)} {version}"
        return Message(start, headers, msg.body)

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


class Relay:
    def __init__(self, url: str, host: str, port: int, origin: str = GOOGLE_ORIGIN) -> None:
        self.url, self.host, self.port, self.origin = url, host, port, origin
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
        rewriter = Rewriter(self.host, self.port)
        self._writers.add(writer)
        try:
            await self._bridge(reader, writer, rewriter)
        finally:
            self._writers.discard(writer)
            writer.close()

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
        to_google = asyncio.create_task(self._to_google(reader, ws, rewriter))
        to_asterisk = asyncio.create_task(self._to_asterisk(ws, writer, rewriter))
        await asyncio.wait({to_google, to_asterisk}, return_when=asyncio.FIRST_COMPLETED)
        for task in (to_google, to_asterisk):
            task.cancel()
        await ws.close()
        _LOG.info("Closed a connection to Google Voice")

    async def _to_google(self, reader, ws, rewriter: Rewriter) -> None:
        buffer = bytearray()
        while data := await reader.read(8192):
            buffer += data
            for raw in split_stream(buffer):
                msg = rewriter.outgoing(parse(raw))
                _LOG.debug("to Google: %s", msg.start)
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
            writer.write(msg.encode())
            await writer.drain()


async def _main(args) -> None:
    host, _, port = args.listen.rpartition(":")
    relay = Relay(args.url, host or "127.0.0.1", int(port))
    await relay.start()
    try:
        await asyncio.Event().wait()
    finally:
        await relay.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen", default="127.0.0.1:5090")
    parser.add_argument("--url", default=GOOGLE_URL)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s relay: %(message)s")
    asyncio.run(_main(args))


if __name__ == "__main__":
    main()
