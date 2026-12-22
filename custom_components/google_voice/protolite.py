"""Minimal protobuf wire codec — just enough for the voiceclient messages we use.

Deliberately dependency-free (no protobuf/protoc) so it can't break on a HAOS
Python bump. Only implements the field types the recovered schemas need:
varint, length-delimited (string/bytes/message), and repeated of those.

See proto/voiceclient.proto for the field maps this encodes/decodes.
"""
from __future__ import annotations
from typing import Iterator

WIRE_VARINT = 0
WIRE_LEN = 2


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _tag(field: int, wire: int) -> bytes:
    return _varint((field << 3) | wire)


def enc_str(field: int, s: str) -> bytes:
    data = s.encode("utf-8")
    return _tag(field, WIRE_LEN) + _varint(len(data)) + data


def enc_bytes(field: int, data: bytes) -> bytes:
    return _tag(field, WIRE_LEN) + _varint(len(data)) + data


def enc_varint(field: int, n: int) -> bytes:
    return _tag(field, WIRE_VARINT) + _varint(n)


def enc_msg(field: int, sub: bytes) -> bytes:
    return _tag(field, WIRE_LEN) + _varint(len(sub)) + sub


def iter_fields(buf: bytes) -> Iterator[tuple[int, int, object]]:
    """Yield (field_number, wire_type, value) for each top-level field.

    value is int for varints, bytes for length-delimited fields.
    """
    i, n = 0, len(buf)
    while i < n:
        key, i = _read_varint(buf, i)
        field, wire = key >> 3, key & 7
        if wire == WIRE_VARINT:
            val, i = _read_varint(buf, i)
            yield field, wire, val
        elif wire == WIRE_LEN:
            ln, i = _read_varint(buf, i)
            yield field, wire, buf[i:i + ln]
            i += ln
        elif wire == 5:  # 32-bit
            yield field, wire, buf[i:i + 4]
            i += 4
        elif wire == 1:  # 64-bit
            yield field, wire, buf[i:i + 8]
            i += 8
        else:
            raise ValueError(f"unsupported wire type {wire} at offset {i}")


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
