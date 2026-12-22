"""Async client for the reverse-engineered Google Voice voiceclient API."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import aiohttp

from .const import API_BASE, GOOG_API_KEY, RPC
from . import protolite as pb

_LOGGER = logging.getLogger(__name__)


class GoogleVoiceError(Exception):
    """Base error."""


class AuthRejected(GoogleVoiceError):
    """401/403 from the API."""


@dataclass
class ThreadItem:
    thread_id: str
    snippet: str = ""
    read: bool = True
    raw: bytes = b""


@dataclass
class Inbox:
    threads: list[ThreadItem] = field(default_factory=list)
    pagination_token: str | None = None


class GoogleVoiceClient:
    def __init__(self, session: aiohttp.ClientSession, token_provider):
        self._session = session
        self._tokens = token_provider

    async def _rpc(self, method_key: str, body: bytes) -> bytes:
        token = await self._tokens.async_get()
        url = API_BASE + RPC[method_key]
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Goog-Api-Key": GOOG_API_KEY,
            "Content-Type": "application/x-protobuf",
            "Accept": "application/x-protobuf",
            # The app also sends a versioned UA; a generic one is usually fine.
            "User-Agent": "GoogleVoiceHA/0.1 (grpc-web-lite)",
        }
        async with self._session.post(url, data=body, headers=headers) as resp:
            data = await resp.read()
            if resp.status in (401, 403):
                raise AuthRejected(f"{resp.status}: {data[:200]!r}")
            if resp.status >= 400:
                raise GoogleVoiceError(f"{method_key} -> HTTP {resp.status}: {data[:200]!r}")
            return data

    # ---- api2thread/list (qab response of repeated qbe) ----
    async def list_threads(self, folder: int = 0, page_size: int = 50) -> Inbox:
        # Request (pow query + nyd + size). Minimal encoding: the app sends a
        # small request proto; an empty body returns the default (all) folder on
        # this endpoint. Field numbers for the query filter are in the proto file
        # if you need to scope by folder/label.
        body = b""  # default query; refine with folder filter once qab's request proto is decoded
        raw = await self._rpc("thread_list", body)
        return self._parse_list(raw)

    def _parse_list(self, raw: bytes) -> Inbox:
        inbox = Inbox()
        for field_num, wire, val in pb.iter_fields(raw):
            if field_num == 1 and wire == pb.WIRE_LEN:   # repeated Thread (qbe)
                inbox.threads.append(self._parse_thread(val))
            elif field_num == 2 and wire == pb.WIRE_LEN:  # pagination token
                inbox.pagination_token = val.decode("utf-8", "replace")
        return inbox

    def _parse_thread(self, raw: bytes) -> ThreadItem:
        tid, snippet, read = "", "", True
        for field_num, wire, val in pb.iter_fields(raw):
            if field_num == 1 and wire == pb.WIRE_LEN:
                tid = val.decode("utf-8", "replace")
            elif field_num == 2 and wire == pb.WIRE_VARINT:
                read = bool(val)
            elif field_num == 4 and wire == pb.WIRE_LEN:
                snippet = val.decode("utf-8", "replace")
        return ThreadItem(thread_id=tid, snippet=snippet, read=read, raw=raw)

    # ---- api2thread/sendsms (qai request) ----
    async def send_sms(self, text: str, *, thread_id: str | None = None,
                       recipient: str | None = None) -> bytes:
        """Send an SMS. Provide thread_id to reply, or recipient (E.164) to start new."""
        body = b""
        if thread_id:
            body += pb.enc_str(5, thread_id)      # qai field 5
        body += pb.enc_str(6, text)               # qai field 6 (body)
        if recipient:
            body += pb.enc_str(7, recipient)      # qai field 7 (repeated recipients)
            # New-thread sends also set the qah recipient (field 10); the string
            # form (qah case 4) is accepted for a bare number:
            qah = pb.enc_str(4, recipient)        # qah oneof case 4 = raw string
            body += pb.enc_msg(10, qah)           # qai field 10 = Recipient
        return await self._rpc("send_sms", body)

    async def mark_all_read(self) -> None:
        await self._rpc("mark_all_read", b"")

    async def get_recording(self, recording_id: str) -> bytes:
        body = pb.enc_str(1, recording_id)
        raw = await self._rpc("recordings_get", body)
        # response wraps audio bytes in field 1
        for f, w, v in pb.iter_fields(raw):
            if f == 1 and w == pb.WIRE_LEN:
                return v
        return b""
