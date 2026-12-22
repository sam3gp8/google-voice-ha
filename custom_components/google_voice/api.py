"""Async client for the reverse-engineered Google Voice voiceclient API."""
from __future__ import annotations

import html
import re
import secrets
from dataclasses import dataclass, field

import aiohttp

from . import protolite as pb
from .const import API_BASE, CLIENT_PACKAGE, CLIENT_SIG, GOOG_API_KEY, RPC

_TIMEOUT = aiohttp.ClientTimeout(total=30)
_FOLDER_ALL = 1
_READ_ONLY = frozenset({"sip_register_info", "account_get"})
_SMS_IN = 10          # Message.type
_COARSE_SMS_IN = 5    # Message.coarse_type


class GoogleVoiceError(Exception):
    """Base error."""


class AuthRejected(GoogleVoiceError):
    """The API did not accept the bearer token (401)."""


@dataclass
class Message:
    message_id: str = ""
    timestamp: int = 0  # milliseconds
    text: str = ""
    sender: str = ""  # empty if Google does not name one
    incoming: bool = False  # a text someone sent to this account


@dataclass
class ThreadItem:
    thread_id: str
    snippet: str = ""
    read: bool = False
    timestamp: int = 0
    messages: list[Message] = field(default_factory=list)


@dataclass
class Inbox:
    threads: list[ThreadItem] = field(default_factory=list)
    pagination_token: str | None = None


class GoogleVoiceClient:
    def __init__(self, session: aiohttp.ClientSession, token_provider) -> None:
        self._session = session
        self._tokens = token_provider

    async def _rpc(self, method_key: str, body: bytes) -> bytes:
        try:
            return await self._post(method_key, body)
        except AuthRejected:
            if not self._tokens.can_refresh:
                raise
        # The cached bearer may have been revoked early: try once with a new one.
        self._tokens.invalidate()
        return await self._post(method_key, body)

    async def _post(self, method_key: str, body: bytes) -> bytes:
        headers = {
            "Authorization": f"Bearer {await self._tokens.async_get()}",
            "X-Goog-Api-Key": GOOG_API_KEY,
            # The key is restricted to the Android app: without these, Google
            # answers 403 "Requests from this Android client application
            # <empty> are blocked".
            "X-Android-Package": CLIENT_PACKAGE,
            "X-Android-Cert": CLIENT_SIG.upper(),
            "Content-Type": "application/x-protobuf",
            "Accept": "application/x-protobuf",
            "User-Agent": "GoogleVoiceHA/0.3",
        }
        try:
            async with self._session.post(
                API_BASE + RPC[method_key], params={"alt": "proto"},
                data=body, headers=headers, timeout=_TIMEOUT,
            ) as resp:
                data = await resp.read()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise GoogleVoiceError(
                f"Could not reach Google Voice ({type(err).__name__})") from err
        if status == 401:
            raise AuthRejected("Google Voice rejected the access token (HTTP 401)")
        if status >= 400:
            # Google escapes its error text for HTML, and the frontend does so again.
            text = html.unescape(data[:200].decode("utf-8", "replace"))
            raise GoogleVoiceError(f"{method_key} failed with HTTP {status}: {text}")
        return data

    # ---- api2thread/list ----
    async def list_threads(self, folder: int = _FOLDER_ALL) -> Inbox:
        # The counts and the trailing wrapper are what Google's web app sends.
        body = (
            pb.enc_varint(1, folder)
            + pb.enc_varint(2, 20)
            + pb.enc_varint(3, 15)
            + pb.enc_msg(6, pb.enc_varint(2, 1) + pb.enc_varint(3, 1))
        )
        raw = await self._rpc("thread_list", body)
        try:
            return _parse_list(raw)
        except (IndexError, ValueError, AttributeError) as err:
            raise GoogleVoiceError("Google Voice sent a reply that could not be read") from err

    # ---- api2thread/sendsms ----
    async def send_sms(self, text: str, *, thread_id: str | None = None,
                       recipient: str | None = None) -> None:
        """Send an SMS to a thread_id (reply) or a recipient (phone number)."""
        if bool(thread_id) == bool(recipient):
            raise ValueError("Give either thread_id or recipient")
        body = pb.enc_str(5, text)
        if thread_id:
            body += pb.enc_str(6, thread_id)
        if recipient:
            body += pb.enc_str(7, normalize_number(recipient))
        # A plain integer, not a message: web clients send JSON, where the two
        # look the same.
        body += pb.enc_varint(9, secrets.randbelow(10**14))
        await self._rpc("send_sms", body)

    async def call_raw(self, method_key: str, body: bytes = b"") -> bytes:
        """Call a read-only method and return Google's reply undecoded."""
        if method_key not in _READ_ONLY:
            raise ValueError(f"{method_key} is not a read-only method")
        return await self._rpc(method_key, body)

    async def mark_all_read(self) -> None:
        await self._rpc("mark_all_read", b"")

    async def get_recording(self, recording_id: str) -> bytes:
        raw = await self._rpc("recordings_get", pb.enc_str(1, recording_id))
        for number, wire, value in pb.iter_fields(raw):
            if number == 1 and wire == pb.WIRE_LEN:
                return value
        return b""


def normalize_number(value: str) -> str:
    """Return the number in the +15551234567 form Google expects.

    A number without a country code is taken as US or Canadian, the countries
    personal Google Voice numbers come from. Raises ValueError if it is not a
    phone number.
    """
    digits = re.sub(r"[\s().-]", "", value)
    if re.fullmatch(r"\+[1-9]\d{6,14}", digits):
        return digits
    if re.fullmatch(r"1?[2-9]\d{9}", digits):
        return "+1" + digits[-10:]
    if re.fullmatch(r"\d{5,6}", digits):  # short code
        return digits
    raise ValueError(f"{value} is not a phone number. Use the form +15551234567")


def _text(value: bytes) -> str:
    return value.decode("utf-8", "replace")


def _parse_list(raw: bytes) -> Inbox:
    inbox = Inbox()
    for number, _, value in pb.iter_fields(raw):
        if number == 1:
            inbox.threads.append(_parse_thread(value))
        elif number == 2:
            inbox.pagination_token = _text(value)
    inbox.threads.sort(key=lambda thread: thread.timestamp, reverse=True)
    return inbox


def _parse_thread(raw: bytes) -> ThreadItem:
    # An unread thread has no "read" field at all: protobuf omits false.
    thread = ThreadItem(thread_id="")
    for number, _, value in pb.iter_fields(raw):
        if number == 1:
            thread.thread_id = _text(value)
        elif number == 2:
            thread.read = bool(value)
        elif number == 3:
            message = _parse_message(value)
            thread.messages.append(message)
            if message.timestamp >= thread.timestamp:
                thread.timestamp, thread.snippet = message.timestamp, message.text
    return thread


def _parse_message(raw: bytes) -> Message:
    message = Message()
    mms_text = mms_sender = ""
    for number, wire, value in pb.iter_fields(raw):
        if number == 1 and wire == pb.WIRE_LEN:
            message.message_id = _text(value)
        elif number == 2:
            message.timestamp = value
        elif number == 4:
            message.sender = _string_field(value, 2)
        elif number == 5:
            message.incoming |= value == _SMS_IN
        elif number == 10:
            message.text = _text(value)
        elif number == 13:
            message.incoming |= value == _COARSE_SMS_IN
        elif number == 15:
            mms_text = _string_field(value, 1)
            mms_sender = _string_field(value, 5)
    # For a picture message, text is only a label such as "MMS Received".
    message.text = mms_text or message.text
    message.sender = mms_sender or message.sender
    return message


def _string_field(raw: bytes, wanted: int) -> str:
    """Return a string inside a nested message, or "" if it is not there.

    Never raises: an odd sender must not stop the inbox from loading.
    """
    try:
        for number, wire, value in pb.iter_fields(raw):
            if number == wanted and wire == pb.WIRE_LEN:
                return _text(value)
    except (IndexError, TypeError, ValueError):
        pass
    return ""
