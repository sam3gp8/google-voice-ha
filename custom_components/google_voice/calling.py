"""Read-only look at how Google Voice offers calling to this account.

Google's web app fetches its calling sign-in from sipregisterinfo/get. Its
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


# Account fields used below, as named by mautrix-gvoice's account.proto.
_CLIENT_TYPES = {3: "web"}
_SETTINGS = {1: "disabled", 2: "enabled"}
_SUPPORT = {1: "supported", 2: "unsupported"}
_GV_WEB = 3


def _fields(raw: bytes) -> list[tuple[int, int, object]]:
    return list(pb.iter_fields(raw))


def parse_calling(raw: bytes) -> tuple[dict[str, Any], list[str]]:
    """Pick the calling settings out of an account/get reply.

    Returns a summary that is safe to show and the full ids of the browsers
    registered for calls, which are only used for requests.
    """
    summary: dict[str, Any] = {"linked_voip_devices": []}
    web_ids: list[str] = []
    account = next((v for n, w, v in _fields(raw) if n == 1 and w == pb.WIRE_LEN), b"")
    for number, wire, value in _fields(account):
        if number == 3 and wire == pb.WIRE_LEN:  # phones
            for p_num, p_wire, p_val in _fields(value):
                if p_num == 5 and p_wire == pb.WIRE_LEN:
                    device = _device(p_val)
                    summary["linked_voip_devices"].append(device.pop("summary"))
                    if device["client_type"] == _GV_WEB and device["id"]:
                        web_ids.append(device["id"])
                elif p_num == 6 and p_wire == pb.WIRE_LEN:
                    prefer = dict((n, v) for n, _, v in _fields(p_val)).get(1)
                    summary["prefer_voip"] = _SETTINGS.get(prefer, prefer)
        elif number == 4 and wire == pb.WIRE_LEN:  # communication
            for c_num, c_wire, c_val in _fields(value):
                if c_num == 4 and c_wire == pb.WIRE_LEN:
                    summary["supported_actions"] = _actions(c_val)
    return summary, web_ids


def _device(raw: bytes) -> dict[str, Any]:
    found = {n: v for n, _, v in _fields(raw)}
    device_id = found.get(1, b"").decode("utf-8", "replace")
    client_type = found.get(2, 0)
    return {
        "id": device_id,
        "client_type": client_type,
        "summary": {
            "id_ends": "…" + device_id[-4:] if device_id else "",
            "client_type": _CLIENT_TYPES.get(client_type, client_type),
            "name": found.get(3, b"").decode("utf-8", "replace"),
            "inbound_calls": _SETTINGS.get(found.get(6), found.get(6)),
            "outbound_calls": _SETTINGS.get(found.get(7), found.get(7)),
        },
    }


def _actions(raw: bytes) -> dict[str, Any]:
    names = {1: "click_to_call", 3: "intercept_android_dialer", 4: "emergency_voip_call",
             7: "transfer_call", 8: "use_hangouts_for_calling",
             10: "arbitrary_number_dialing"}
    out: dict[str, Any] = {}
    for number, wire, value in _fields(raw):
        if number in names and wire == pb.WIRE_VARINT:
            out[names[number]] = bool(value) if number in (1, 3) else _SUPPORT.get(value, value)
    return out


def sip_request_shapes(web_ids: list[str]) -> list[tuple[str, bytes]]:
    """Request bodies to try for sipregisterinfo/get, most likely first.

    The field layout is not known. Every shape only reads, and none makes up a
    device id: the ids come from browsers already registered for calls.
    """
    shapes = [
        ("empty", b""),
        ("client type web", pb.enc_varint(1, _GV_WEB)),
        ("flag like account/get", pb.enc_varint(2, 1)),
    ]
    for index, device_id in enumerate(web_ids[:2], start=1):
        shapes += [
            (f"web device {index} as field 1", pb.enc_str(1, device_id)),
            (f"client type web and web device {index}",
             pb.enc_varint(1, _GV_WEB) + pb.enc_str(2, device_id)),
            (f"web device {index} and client type web",
             pb.enc_str(1, device_id) + pb.enc_varint(2, _GV_WEB)),
        ]
    return shapes


async def probe(client: GoogleVoiceClient) -> dict[str, Any]:
    """Ask Google how this account would place calls. Changes nothing."""
    result: dict[str, Any] = {}
    web_ids: list[str] = []
    try:
        # mautrix-gvoice sends field 2 = 1; without it Google sends only the
        # number and a version token.
        raw = await client.call_raw("account_get", pb.enc_varint(2, 1))
        result["calling"], web_ids = parse_calling(raw)
    except (IndexError, ValueError):
        result["calling"] = {"error": "the account reply could not be decoded"}
    except GoogleVoiceError as err:
        result["calling"] = {"error": _redact_error(str(err))}

    attempts = []
    for label, body in sip_request_shapes(web_ids):
        try:
            tree = describe(await client.call_raw("sip_register_info", body))
        except (IndexError, ValueError):
            attempts.append({"request": label, "error": "the reply could not be decoded"})
            continue
        except GoogleVoiceError as err:
            attempts.append({"request": label, "error": _short_error(str(err))})
            continue
        attempts.append({"request": label, "fields": tree, "addresses": addresses(tree)})
        break
    result["sip_register_info"] = attempts
    if not web_ids:
        result["note"] = (
            "No browser is registered for calls on this account. Open "
            "voice.google.com in a browser once, allow the microphone, then run "
            "this again so the probe can try the request with that browser's id.")
    return result


def _short_error(text: str) -> str:
    text = _redact_error(text)
    return text.removeprefix("sip_register_info failed with ")


def _redact_error(text: str) -> str:
    # Google's error text names fields and reasons, never tokens, but cut any
    # long unbroken run just in case.
    return re.sub(r"[A-Za-z0-9._~+/=-]{40,}", "<hidden>", text)
