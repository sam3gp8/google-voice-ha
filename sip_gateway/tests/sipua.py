"""A tiny SIP user agent over UDP, just enough to test the gateway.

It registers with digest sign-in, places a call and listens for one. It sends
key presses, but no audio, and does not listen to any.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import socket
import struct
import time

SDP = (
    "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
    "m=audio 40000 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\n"
)
KEYS_SDP = SDP.replace("RTP/AVP 0", "RTP/AVP 0 101") + (
    "a=rtpmap:101 telephone-event/8000\r\na=fmtp:101 0-16\r\n")


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def parse(data: bytes) -> tuple[str, dict[str, str], str]:
    head, _, body = data.decode("utf-8", "replace").partition("\r\n\r\n")
    first, *lines = head.split("\r\n")
    headers: dict[str, str] = {}
    for line in lines:
        name, _, value = line.partition(":")
        headers.setdefault(name.strip().lower(), value.strip())
    return first, headers, body


class UA:
    def __init__(self, user: str, password: str, server_port: int, port: int = 0) -> None:
        self.user, self.password = user, password
        self.server = ("127.0.0.1", server_port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", port))
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp_sequence = 0
        self.cseq = 0
        self.call_id = secrets.token_hex(8)
        self.tag = secrets.token_hex(4)

    def close(self) -> None:
        self.sock.close()
        self.rtp.close()

    def _request(self, method: str, uri: str, to: str, extra: str = "", body: str = "") -> str:
        self.cseq += 1
        branch = "z9hG4bK" + secrets.token_hex(6)
        content = f"Content-Type: application/sdp\r\n" if body else ""
        return (
            f"{method} {uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch={branch};rport\r\n"
            f"Max-Forwards: 70\r\n"
            f"From: <sip:{self.user}@127.0.0.1>;tag={self.tag}\r\n"
            f"To: <{to}>\r\n"
            f"Call-ID: {self.call_id}\r\n"
            f"CSeq: {self.cseq} {method}\r\n"
            f"Contact: <sip:{self.user}@127.0.0.1:{self.port}>\r\n"
            f"{extra}{content}Content-Length: {len(body.encode())}\r\n\r\n{body}"
        )

    def _send(self, text: str) -> None:
        self.sock.sendto(text.encode(), self.server)

    def _wait_final(self, timeout: float = 15.0) -> tuple[str, dict[str, str], str]:
        """Return the final response to the latest request, acknowledging it."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            first, headers, body = parse(data)
            if first.startswith("SIP/2.0 1"):
                continue
            if first.startswith("SIP/2.0"):
                number, method = headers["cseq"].split()
                if method == "INVITE":
                    self._ack(headers)
                if int(number) == self.cseq:
                    return first, headers, body
            elif first.startswith(("OPTIONS", "BYE", "NOTIFY")):
                self._answer(data, "200 OK")
        raise TimeoutError("no final response")

    def _ack(self, headers: dict[str, str]) -> None:
        number = headers["cseq"].split()[0]
        uri = re.search(r"<([^>]+)>", headers["to"]).group(1)
        self._send(
            f"ACK {uri} SIP/2.0\r\nVia: {headers['via']}\r\nMax-Forwards: 70\r\n"
            f"From: {headers['from']}\r\nTo: {headers['to']}\r\n"
            f"Call-ID: {headers['call-id']}\r\nCSeq: {number} ACK\r\n"
            f"Content-Length: 0\r\n\r\n")

    def _authorization(self, method: str, uri: str, challenge: str, header: str) -> str:
        fields = dict(re.findall(r'(\w+)="?([^",]*)"?', challenge))
        ha1 = _md5(f"{self.user}:{fields['realm']}:{self.password}")
        ha2 = _md5(f"{method}:{uri}")
        nc, cnonce = "00000001", secrets.token_hex(4)
        if "auth" in fields.get("qop", ""):
            resp = _md5(f"{ha1}:{fields['nonce']}:{nc}:{cnonce}:auth:{ha2}")
            qop = f', qop=auth, nc={nc}, cnonce="{cnonce}"'
        else:
            resp = _md5(f"{ha1}:{fields['nonce']}:{ha2}")
            qop = ""
        return (f'{header}: Digest username="{self.user}", realm="{fields["realm"]}", '
                f'nonce="{fields["nonce"]}", uri="{uri}", response="{resp}", '
                f'algorithm=MD5{qop}\r\n')

    def _with_auth(self, method: str, uri: str, to: str, body: str = "") -> str:
        self._send(self._request(method, uri, to, body=body))
        first, headers, _ = self._wait_final()
        if first.split()[1] in ("401", "407"):
            name = "www-authenticate" if "401" in first else "proxy-authenticate"
            header = "Authorization" if "401" in first else "Proxy-Authorization"
            self._send(self._request(
                method, uri, to,
                extra=self._authorization(method, uri, headers[name], header), body=body))
            first, headers, _ = self._wait_final()
        return first

    def register(self) -> str:
        uri = f"sip:127.0.0.1:{self.server[1]}"
        return self._with_auth("REGISTER", uri, f"sip:{self.user}@127.0.0.1")

    def call(self, number: str) -> str:
        """Place a call and return the final response line."""
        self.call_id = secrets.token_hex(8)
        uri = f"sip:{number}@127.0.0.1:{self.server[1]}"
        first = self._with_auth("INVITE", uri, uri, body=SDP)
        return first

    def call_with_keys(self, number: str) -> int:
        """Place a call that can carry key presses. Returns the gateway's audio port."""
        self.call_id = secrets.token_hex(8)
        uri = f"sip:{number}@127.0.0.1:{self.server[1]}"
        self._send(self._request("INVITE", uri, uri, body=KEYS_SDP))
        _, headers, _ = self._wait_final()
        self._send(self._request("INVITE", uri, uri, body=KEYS_SDP, extra=self._authorization(
            "INVITE", uri, headers["www-authenticate"], "Authorization")))
        first, _, body = self._wait_final()
        assert first.startswith("SIP/2.0 200"), first
        return int(re.search(r"m=audio (\d+)", body).group(1))

    def press(self, keys: str, media_port: int) -> None:
        """Press keys in an answered call, as RFC 4733 events."""
        # One source for the whole call: Asterisk ignores audio from another.
        clock = int(time.monotonic() * 8000)
        for index, key in enumerate(keys):
            for step in range(8):
                self.rtp_sequence += 1
                self.rtp.sendto(
                    struct.pack("!BBHII", 0x80, 101 | (0x80 if step == 0 else 0),
                                self.rtp_sequence, (clock + 8000 * index) % 2**32, 1)
                    + struct.pack("!BBH", "0123456789*#".index(key), 0x8A if step > 4 else 10,
                                  160 * (min(step, 5) + 1)),
                    ("127.0.0.1", media_port))
                time.sleep(0.02)
            time.sleep(0.1)

    def wait_for_bye(self, timeout: float = 20.0) -> None:
        """Wait until the gateway ends the call."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            if data.startswith((b"BYE", b"OPTIONS")):
                self._answer(data, "200 OK")
                if data.startswith(b"BYE"):
                    return
        raise TimeoutError("the call did not end")

    def _answer(self, data: bytes, status: str) -> None:
        _, headers, _ = parse(data)
        text = (
            f"SIP/2.0 {status}\r\nVia: {headers['via']}\r\nFrom: {headers['from']}\r\n"
            f"To: {headers['to']};tag={self.tag}\r\nCall-ID: {headers['call-id']}\r\n"
            f"CSeq: {headers['cseq']}\r\nContent-Length: 0\r\n\r\n"
        )
        via = re.search(r"received=([\d.]+)|SIP/2.0/UDP ([\d.]+):(\d+)", headers["via"])
        port = re.search(r"rport=(\d+)", headers["via"]) or re.search(r":(\d+)", headers["via"])
        self.sock.sendto(text.encode(), ("127.0.0.1", int(port.group(1))))

    def wait_for_invite(self, timeout: float = 8.0, reply: str = "486 Busy Here") -> dict[str, str]:
        """Wait for an incoming call, refuse it, and return its headers."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            first, headers, _ = parse(data)
            if first.startswith("OPTIONS"):
                self._answer(data, "200 OK")
            elif first.startswith("INVITE"):
                self._answer(data, reply)
                return headers
        raise TimeoutError("no call arrived")

    def answer_call(self, timeout: float = 10.0, codec: str = "PCMU") -> dict[str, str]:
        """Answer the next incoming call in codec and wait for its ACK.

        The offer's codecs are kept in dialog["offered"], its audio port in
        dialog["media_port"].
        """
        deadline = time.monotonic() + timeout
        dialog: dict[str, str] | None = None
        while time.monotonic() < deadline:
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            first, headers, _ = parse(data)
            if first.startswith("OPTIONS"):
                self._answer(data, "200 OK")
            elif first.startswith("INVITE") and dialog is None:
                offer = data.decode("utf-8", "replace").partition("\r\n\r\n")[2]
                rtpmap = dict(re.findall(r"a=rtpmap:(\d+) ([\w.-]+)/", offer))
                payload = next((pt for pt, name in rtpmap.items()
                                if name.lower() == codec.lower()), None)
                if payload is None:
                    self._answer(data, "488 Not Acceptable Here")
                    raise AssertionError(f"{codec} not offered: {sorted(rtpmap.values())}")
                rate = "48000/2" if codec.lower() == "opus" else "8000"
                sdp = SDP.replace("RTP/AVP 0", f"RTP/AVP {payload}").replace(
                    "a=rtpmap:0 PCMU/8000", f"a=rtpmap:{payload} {codec}/{rate}")
                port = int((re.search(r"rport=(\d+)", headers["via"])
                            or re.search(r":(\d+)", headers["via"])).group(1))
                ok = (
                    f"SIP/2.0 200 OK\r\nVia: {headers['via']}\r\nFrom: {headers['from']}\r\n"
                    f"To: {headers['to']};tag={self.tag}\r\nCall-ID: {headers['call-id']}\r\n"
                    f"CSeq: {headers['cseq']}\r\n"
                    f"Contact: <sip:{self.user}@127.0.0.1:{self.port}>\r\n"
                    f"Content-Type: application/sdp\r\nContent-Length: {len(sdp)}\r\n\r\n{sdp}")
                self.sock.sendto(ok.encode(), ("127.0.0.1", port))
                dialog = {
                    "offered": ",".join(rtpmap.values()),
                    "media_port": re.search(r"m=audio (\d+)", offer).group(1),
                    "call_id": headers["call-id"], "local": f"{headers['to']};tag={self.tag}",
                    "remote": headers["from"],
                    "target": re.search(r"<([^>]+)>", headers["contact"]).group(1),
                }
            elif first.startswith("ACK") and dialog:
                return dialog
        raise TimeoutError("no call to answer")

    def hang_up(self, dialog: dict[str, str]) -> str:
        """Send BYE in an answered call and return the final response."""
        self.cseq += 1
        branch = "z9hG4bK" + secrets.token_hex(6)
        self._send(
            f"BYE {dialog['target']} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch={branch};rport\r\n"
            f"Max-Forwards: 70\r\nFrom: {dialog['local']}\r\nTo: {dialog['remote']}\r\n"
            f"Call-ID: {dialog['call_id']}\r\nCSeq: {self.cseq} BYE\r\nContent-Length: 0\r\n\r\n")
        return self._wait_final()[0]
