"""Which outside numbers Home Assistant may have the gateway call.

These limits are for calls that software starts. People dialing from a phone
are not held to them.
"""
from __future__ import annotations

import re

ANY = "any"

# +1 numbers outside the US and Canada, which Google bills as international and
# which "one ring" scams use.
_ABROAD = frozenset(
    "242 246 264 268 284 345 441 473 649 658 664 721 758 767 784 809 829 849 868 869 876"
    .split())


class NumberRefused(ValueError):
    """The number is never called. The message says why."""


def check_number(value: str) -> str:
    """Return a US or Canadian number as +15551234567, or raise NumberRefused."""
    digits = re.sub(r"[\s().-]", "", value)
    if re.fullmatch(r"\+?[0-9]{1,6}", digits):
        raise NumberRefused("emergency, service and other short numbers can't be called")
    if re.fullmatch(r"1?[2-9][0-9]{9}", digits):
        digits = "+1" + digits[-10:]
    if re.fullmatch(r"\+(?!1)[1-9][0-9]{6,14}|011[0-9]+", digits):
        raise NumberRefused("only numbers in the US and Canada can be called")
    match = re.fullmatch(r"\+1([2-9][0-9]{2})([2-9][0-9]{2})[0-9]{4}", digits)
    if not match:
        raise NumberRefused("that is not a phone number. Use the form +15551234567")
    area, exchange = match.groups()
    if area == "900" or exchange == "976":
        raise NumberRefused("premium numbers can't be called")
    if area in _ABROAD:
        raise NumberRefused("only numbers in the US and Canada can be called")
    if area.endswith("11") or exchange.endswith("11"):
        raise NumberRefused("emergency, service and other short numbers can't be called")
    return digits


def is_allowed(number: str, allowed: tuple[str, ...]) -> bool:
    return ANY in allowed or number in allowed
