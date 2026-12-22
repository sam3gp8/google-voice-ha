"""A stand-in for Google Voice's SIP-over-WebSocket server, for tests."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets

from aiohttp import WSMsgType, web

from gv_ws_relay import parse

REALM = "web.c.pbx.voice.sip.google.com"
SERVICE_ROUTE = "sip:203.0.113.5:443;transport=udp;lr;uri-econt=test"

# A WebRTC offer such as Google's: Opus only, ICE, DTLS and rtcp-mux. Sam's
# first incoming call showed that Google's calls carry Opus and nothing else.
WEBRTC_SDP = (
    "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
    "a=group:BUNDLE 0\r\n"
    "m=audio 49170 UDP/TLS/RTP/SAVPF 111\r\n"
    "a=mid:0\r\na=rtpmap:111 opus/48000/2\r\na=fmtp:111 minptime=10;useinbandfec=1\r\n"
    "a=sendrecv\r\na=rtcp-mux\r\n"
    "a=ice-ufrag:abcd\r\na=ice-pwd:abcdefghijklmnopqrstuvwx\r\n"
    "a=fingerprint:sha-256 " + ":".join(["AB"] * 32) + "\r\n"
    "a=setup:actpass\r\n"
    "a=candidate:1 1 udp 2130706431 127.0.0.1 49170 typ host\r\n"
)


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


class FakeGoogle:
    def __init__(self, username: str, password: str) -> None:
        self.username, self.password = username, password
        self.received: list = []          # every message, as parsed
        self.origins: list[str] = []
        self.registered = asyncio.Event()
        self.contact: str | None = None
        self._ws: web.WebSocketResponse | None = None
        self._nonce = secrets.token_hex(8)
        self._waiters: list[tuple[str, asyncio.Future]] = []
        self.answers: dict[str, str | None] = {"INVITE": "486 Busy Here"}
        self._runner: web.AppRunner | None = None
        self.url = ""

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/websocket", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/websocket"

    async def close(self) -> None:
        await self._runner.cleanup()

    def wait_for(self, start: str) -> asyncio.Future:
        future = asyncio.get_running_loop().create_future()
        self._waiters.append((start, future))
        return future

    async def _handle(self, request):
        self.origins.append(request.headers.get("Origin", ""))
        ws = web.WebSocketResponse(protocols=("sip",))
        await ws.prepare(request)
        self._ws = ws
        async for frame in ws:
            if frame.type == WSMsgType.TEXT:
                data = frame.data.encode()
            elif frame.type == WSMsgType.BINARY:
                data = frame.data
            else:
                break
            msg = parse(data)
            self.received.append(msg)
            for start, future in list(self._waiters):
                if msg.start.startswith(start) and not future.done():
                    future.set_result(msg)
                    self._waiters.remove((start, future))
            if msg.is_request:
                await self._answer(ws, msg)
            elif msg.start.startswith("SIP/2.0 2") and msg.values("cseq")[0].endswith("INVITE"):
                await ws.send_bytes(self._ack(msg))
        return ws

    async def send(self, text: str) -> None:
        await self._ws.send_bytes(text.encode())

    async def _answer(self, ws, msg) -> None:
        method = msg.start.split()[0]
        if method == "ACK":
            return
        if method == "REGISTER":
            auth = next(iter(msg.values("authorization")), None)
            if not auth or not self._digest_ok(auth, "REGISTER"):
                await ws.send_bytes(self._response(
                    msg, "401 Unauthorized",
                    f'WWW-Authenticate: Digest nonce="{self._nonce}", algorithm=MD5, '
                    f'realm="{REALM}"\r\n'))
                return
            self.contact = msg.values("contact")[0]
            await ws.send_bytes(self._response(
                msg, "200 OK",
                f"Contact: {self.contact};expires=600\r\nRequire: outbound\r\n"
                f"Service-Route: <{SERVICE_ROUTE}>\r\n"))
            self.registered.set()
            return
        status = self.answers.get(method, "200 OK")
        if method == "INVITE" and status == "200 OK":
            await ws.send_bytes(self._pick_up(msg))
        elif status:  # None: keep ringing
            await ws.send_bytes(self._response(msg, status))

    def _digest_ok(self, header: str, method: str) -> bool:
        fields = dict(re.findall(r'(\w+)="?([^",]*)"?', header))
        if fields.get("username") != self.username:
            return False
        ha1 = _md5(f"{self.username}:{REALM}:{self.password}")
        ha2 = _md5(f"{method}:{fields['uri']}")
        if "qop" in fields:
            expected = _md5(f"{ha1}:{fields['nonce']}:{fields['nc']}:{fields['cnonce']}:auth:{ha2}")
        else:
            expected = _md5(f"{ha1}:{fields['nonce']}:{ha2}")
        return fields.get("response") == expected

    @staticmethod
    def _response(msg, status: str, extra: str = "") -> bytes:
        lines = [f"SIP/2.0 {status}"]
        for name in ("via", "from", "to", "call-id", "cseq"):
            for value in msg.values(name):
                if name == "to" and "tag=" not in value and not status.startswith("1"):
                    value += ";tag=google"
                lines.append(f"{name.title()}: {value}")
        return ("\r\n".join(lines) + "\r\n" + extra + "Content-Length: 0\r\n\r\n").encode()

    def _pick_up(self, msg) -> bytes:
        """Answer a call out in Opus, with the payload number the offer gave it."""
        payload = re.search(r"a=rtpmap:(\d+) opus/", msg.body.decode()).group(1)
        sdp = WEBRTC_SDP.replace("SAVPF 111", f"SAVPF {payload}").replace(
            ":111 ", f":{payload} ").replace("setup:actpass", "setup:active")
        head = self._response(
            msg, "200 OK", "Contact: <sip:callee@media.voice.example;transport=ws>\r\n"
            "Content-Type: application/sdp\r\n").decode()
        return head.replace("Content-Length: 0", f"Content-Length: {len(sdp)}").encode() \
            + sdp.encode()

    @staticmethod
    def _ack(msg) -> bytes:
        target = re.search(r"<([^>]+)>", msg.values("contact")[0]).group(1)
        number = msg.values("cseq")[0].split()[0]
        return (
            f"ACK {target} SIP/2.0\r\n"
            f"Via: SIP/2.0/WSS edge.voice.example;branch=z9hG4bK{secrets.token_hex(6)}\r\n"
            f"Route: <sip:rr.voice.example;transport=ws;lr>\r\n"
            f"From: {msg.values('from')[0]}\r\nTo: {msg.values('to')[0]}\r\n"
            f"Call-ID: {msg.values('call-id')[0]}\r\nCSeq: {number} ACK\r\n"
            f"Max-Forwards: 70\r\nContent-Length: 0\r\n\r\n").encode()

    def invite(self, request_uri: str, call_id: str) -> str:
        return (
            f"INVITE {request_uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/WSS edge.voice.example;branch=z9hG4bK{secrets.token_hex(6)}\r\n"
            f"Record-Route: <sip:rr.voice.example;transport=ws;lr>\r\n"
            f"From: \"Caller\" <sip:+15557654321@{REALM}>;tag=caller\r\n"
            f"To: <{request_uri}>\r\n"
            f"Call-ID: {call_id}\r\nCSeq: 1 INVITE\r\nMax-Forwards: 70\r\n"
            f"Contact: <sip:caller@media.voice.example;transport=ws>\r\n"
            f"Content-Type: application/sdp\r\nContent-Length: {len(WEBRTC_SDP)}\r\n\r\n{WEBRTC_SDP}"
        )
