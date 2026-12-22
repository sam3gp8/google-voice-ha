"""Read-only look at how Google Voice offers calling to this account.

Google's Voice apps fetch their calling sign-in from sipregisterinfo/get. Its
reply format is not known yet, so probe() decodes whatever comes back into a
plain tree that can be shared without giving away the account: secrets are
replaced by their length, phone numbers keep their last four digits, and only
addresses (host names and sip:, sips:, wss: or https: links without their
query) are kept whole. No call is placed.
"""
from __future__ import annotations

import re
from typing import Any

from . import protolite as pb
from .api import GoogleVoiceClient, GoogleVoiceError

_ADDRESS = re.compile(r"(?:sips?:|wss?://|https?://)[^\s?;#]*|[a-z0-9-]+(?:\.[a-z0-9-]+)+\.(?:goog|com|net)(?::\d+)?",
                      re.IGNORECASE)
_PHONE = re.compile(r"\+?[0-9]{7,15}")
_MAX_DEPTH = 8


def describe(raw: bytes, depth: int = 0) -> list[dict[str, Any]]:
    """Decode a protobuf message into fields, hiding anything secret."""
    fields = []
    for number, wire, value in pb.iter_fields(raw):
        fields.append({"field": number, "value": _describe_value(wire, value, depth)})
    return fields


def _describe_value(wire: int, value, depth: int):
    if wire == pb.WIRE_VARINT:
        return value
    if wire != pb.WIRE_LEN:
        return f"<{len(value)} bytes>"
    text = _as_text(value)
    if text is not None:
        return _redact(text)
    if depth < _MAX_DEPTH:
        try:
            return describe(value, depth + 1)
        except (IndexError, ValueError):
            pass
    return f"<{len(value)} bytes>"


def _as_text(value: bytes) -> str | None:
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if text and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
        return text
    return None


def _redact(text: str) -> str:
    if _PHONE.fullmatch(text):
        return "…" + text[-4:]
    if _ADDRESS.fullmatch(text):
        return _mask_numbers(text)
    if len(text) <= 12 and re.fullmatch(r"[A-Za-z_ ]+", text):
        return text  # a short word such as an enum name or a codec
    found = _ADDRESS.findall(text)
    hidden = f"<hidden, {len(text)} characters>"
    if not found:
        return hidden
    return f"{hidden} mentioning {', '.join(sorted({_mask_numbers(a) for a in found}))}"


def _mask_numbers(text: str) -> str:
    return re.sub(r"[0-9]{3,}(?=[0-9]{4})", "…", text)


def addresses(tree) -> list[str]:
    """Every address in a described tree, in order of first appearance."""
    seen: list[str] = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item["value"])
        elif isinstance(node, str):
            for match in _ADDRESS.findall(node):
                match = _mask_numbers(match)
                if match not in seen:
                    seen.append(match)

    walk(tree)
    return seen


async def probe(client: GoogleVoiceClient) -> dict[str, Any]:
    """Ask Google how this account would place calls. Changes nothing."""
    result: dict[str, Any] = {}
    for key in ("sip_register_info", "account_get"):
        try:
            tree = describe(await client.call_raw(key))
        except (IndexError, ValueError):
            result[key] = {"error": "the reply could not be decoded"}
        except GoogleVoiceError as err:
            result[key] = {"error": _redact_error(str(err))}
        else:
            result[key] = {"fields": tree, "addresses": addresses(tree)}
    return result


def _redact_error(text: str) -> str:
    # Google's error text names fields and reasons, never tokens, but cut any
    # long unbroken run just in case.
    return re.sub(r"[A-Za-z0-9._~+/=-]{40,}", "<hidden>", text)
