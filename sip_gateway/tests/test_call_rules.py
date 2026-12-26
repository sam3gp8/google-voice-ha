"""Numbers that software may and may not have the gateway call."""
import pytest

import render_config as rc
from call_rules import NumberRefused, check_number

from test_render import BASE


@pytest.mark.parametrize("value", [
    "+15552345678", "15552345678", "5552345678", "(555) 234-5678", "555.234.5678"])
def test_us_numbers_are_normalized(value):
    assert check_number(value) == "+15552345678"


@pytest.mark.parametrize(("value", "why"), [
    ("911", "emergency"), ("988", "emergency"), ("+911", "emergency"), ("112", "emergency"),
    ("411", "emergency"), ("22395", "emergency"), ("+19115550100", "phone number|emergency"),
    ("+15559115555", "emergency"),
    ("+19005550100", "premium"), ("900-555-0100", "premium"), ("+12129765555", "premium"),
    ("+18765550100", "US and Canada"), ("+442079460000", "US and Canada"),
    ("011442079460000", "US and Canada"),
    ("", "not a phone number"), ("+1555234567", "not a phone number"),
    ("+15552345678@evil", "not a phone number"), ("+15552345678\r\nAction: x", "not a phone"),
    ("+15552345678\n", None), ("+1555234567８", "not a phone number"),
])
def test_other_numbers_are_refused(value, why):
    if why is None:  # white space around a number is harmless
        assert check_number(value) == "+15552345678"
        return
    with pytest.raises(NumberRefused, match=why):
        check_number(value)


def test_call_numbers_option():
    opts = rc.parse_options({**BASE, "call_numbers": ["555-234-5678", "Any", "+15552345678"]})
    assert opts.call_numbers == ("+15552345678", "any")
    assert rc.parse_options(BASE).call_numbers == ()
    for bad in ("911", "+19005550100", "bob"):
        with pytest.raises(rc.OptionError, match="call_numbers"):
            rc.parse_options({**BASE, "call_numbers": [bad]})


def test_calls_out_are_off_until_a_number_is_listed():
    sign_in = rc.WebSignIn("user", "password", rc.WEB_SIP_DOMAIN, 2_000_000_000)
    web = {**BASE, "google_voice_mode": "web"}
    off = rc.render(rc.parse_options(web), sign_in, "s3cret")
    # Only the user that reports incoming calls, which may not start any.
    assert "[incoming]" in off["manager.conf"]
    assert "[calls]" not in off["manager.conf"] and "write=" not in off["manager.conf"]
    assert "[announce]" not in off["extensions.conf"]
    on = rc.render(rc.parse_options({**web, "call_numbers": ["any"]}), sign_in, "s3cret")
    assert "bindaddr=127.0.0.1" in on["manager.conf"]
    assert "[calls]\nsecret=s3cret" in on["manager.conf"]
    assert "[announce]" in on["extensions.conf"]
    unused = rc.render(rc.parse_options({**web, "google_voice_mode": "off"}), None, "s3cret")
    assert unused["manager.conf"] == "[general]\nenabled=no\n"


def test_ports_for_calls_are_kept_free():
    with pytest.raises(rc.OptionError, match="5091"):
        rc.parse_options({**BASE, "sip_port": 5090, "relay_port": 5095})


def test_manager_secret_survives_a_reload(tmp_path):
    first = rc._manager_secret(tmp_path)
    assert len(first) == 48 and rc._manager_secret(tmp_path) == first
    assert (tmp_path / rc.MANAGER_SECRET_FILE).stat().st_mode & 0o777 == 0o600
