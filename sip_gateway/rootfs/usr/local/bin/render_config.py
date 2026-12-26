#!/usr/bin/env python3
"""Write Asterisk's configuration from the add-on's options.

Usage: render_config.py OPTIONS_JSON OUTPUT_DIR [CALL_SIGN_IN_JSON]

CALL_SIGN_IN_JSON is the file the Google Voice integration keeps up to date
with Google's sign-in for calls (google_voice_mode: web).

Only the standard library is used, so the script runs in the add-on image and
in tests alike. Every option is checked before anything is written, because a
value with a line break or a semicolon could add its own lines to Asterisk's
configuration.
"""
from __future__ import annotations

import json
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

from call_rules import ANY, NumberRefused, check_number

# Google Voice's SIP service as used by Obihai devices and Asterisk's GVSIP
# support. Google asked in 2018 that Asterisk stop using it, so it is only
# offered as an experiment.
GVSIP_REGISTRAR = "obihai.sip.google.com"
GVSIP_PROXY = "obihai.telephony.goog:5061"
GOOGLE_STUN = "stun.l.google.com:19302"
# Google Voice's web app: SIP over a WebSocket, reached through gv_ws_relay.py.
# The web app registers as sip:...@web.c.pbx.voice.sip.google.com, sent over
# wss://web.voice.telephony.goog/websocket (captured from voice.google.com).
WEB_SIP_DOMAIN = "web.c.pbx.voice.sip.google.com"

_EXTENSION = re.compile(r"[1-9][0-9]{1,5}")
_SAFE_TEXT = re.compile(r"[^\r\n;\[\]\"<>\\]*")
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]+")
_E164 = re.compile(r"\+[1-9][0-9]{6,14}")
_HOST = re.compile(r"[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]")
MIN_PASSWORD = 8

# Ports on this machine only, for calls Home Assistant starts. The integration
# knows the first one (GATEWAY_URL in place_call.py), so they are not options.
CALL_API_PORT = 5091
MANAGER_PORT = 5092
MANAGER_SECRET_FILE = "manager_secret"

# "If you know your party's extension, you may dial it at any time."
MENU_GREETING = "/usr/share/gv-gateway/extension-menu"
MENU_WAIT = 4     # seconds to wait for a key, after the greeting and between keys
MENU_ROUNDS = 3   # times a caller hears the greeting before the gateway hangs up


class OptionError(ValueError):
    """An option cannot be used. The message is meant for the add-on log."""


@dataclass(frozen=True)
class Extension:
    number: str
    name: str
    password: str
    codecs: tuple[str, ...] = ()
    auto_answers: bool = False
    # Who may enter this extension from outside: None is anyone.
    callers: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Options:
    sip_port: int
    rtp_start: int
    rtp_end: int
    extensions: tuple[Extension, ...]
    ring_on_incoming: tuple[str, ...]
    ha_extension: str | None
    ha_host: str
    ha_port: int
    gv_mode: str
    gv_number: str | None
    gv_refresh_token: str | None
    gv_client_id: str | None
    gv_client_secret: str | None
    relay_port: int = 5090
    call_numbers: tuple[str, ...] = ()
    hide_caller_id: bool = False
    extension_calling: bool = False
    call_menu: bool = False
    outside_extensions: tuple[str, ...] = ()  # none listed: all of them
    ha_callers: tuple[str, ...] | None = ()

    @property
    def rings(self) -> tuple[str, ...]:
        """Extensions that ring for every call.

        One that answers by itself would take each call before a person could.
        """
        auto = {e.number for e in self.extensions if e.auto_answers} | {self.ha_extension}
        return tuple(n for n in self.ring_on_incoming if n not in auto)

    @property
    def outside(self) -> dict[str, tuple[str, ...] | None]:
        """Extensions a caller from outside can enter, with who may (None: anyone)."""
        if not self.extension_calling:
            return {}
        callers = {e.number: e.callers for e in self.extensions}
        if self.ha_extension:
            callers[self.ha_extension] = self.ha_callers
        return {number: who for number, who in callers.items()
                if who != () and number in (self.outside_extensions or callers)}


@dataclass(frozen=True)
class WebSignIn:
    """Google's sign-in for calls, as the integration stores it."""
    username: str
    password: str
    domain: str
    expires: int


def parse_sign_in(raw: dict) -> WebSignIn:
    data = raw.get("data", raw)
    domain = _text(data.get("domain") or WEB_SIP_DOMAIN, "call sign-in domain")
    if not _HOST.fullmatch(domain):
        raise OptionError("the call sign-in has a bad domain")
    expires = data.get("expires")
    if not isinstance(expires, int):
        raise OptionError("the call sign-in has no expiry time")
    return WebSignIn(
        username=_token(data.get("username"), "call sign-in user name"),
        password=_token(data.get("password"), "call sign-in password"),
        domain=domain, expires=expires)


def _port(raw: dict, key: str, default: int) -> int:
    value = raw.get(key, default)
    if not isinstance(value, int) or not 1024 <= value <= 65535:
        raise OptionError(f"{key} must be a port number from 1024 to 65535")
    return value


def _text(value, what: str) -> str:
    value = "" if value is None else str(value).strip()
    if not _SAFE_TEXT.fullmatch(value):
        raise OptionError(f"{what} cannot contain line breaks or any of ; [ ] \" < > \\")
    return value


def _number(value, what: str) -> str:
    value = _text(value, what)
    if not _EXTENSION.fullmatch(value):
        raise OptionError(f"{what} must be 2 to 6 digits and cannot start with 0, got {value!r}")
    return value


def _phone(value, what: str = "google_voice_number") -> str:
    digits = re.sub(r"[\s().-]", "", _text(value, what))
    if re.fullmatch(r"1?[2-9][0-9]{9}", digits):
        digits = "+1" + digits[-10:]
    if not _E164.fullmatch(digits):
        raise OptionError(f"{what} must be a phone number such as +15551234567")
    return digits


def _callers(values, what: str) -> tuple[str, ...] | None:
    """Phone numbers that may enter an extension. None is anyone, for "any"."""
    if isinstance(values, str):
        values = values.split(",")
    values = [text for v in values or [] if (text := _text(v, what))]
    if any(v.lower() == ANY for v in values):
        return None
    return tuple(dict.fromkeys(_phone(v, what) for v in values))


def _call_numbers(values) -> tuple[str, ...]:
    numbers = []
    for value in values or []:
        value = _text(value, "call_numbers")
        if value.lower() == ANY:
            numbers.append(ANY)
            continue
        try:
            numbers.append(check_number(value))
        except NumberRefused as err:
            raise OptionError(f"call_numbers has {value!r}: {err}") from err
    return tuple(dict.fromkeys(numbers))


# Codecs Asterisk can convert between, so phones that speak different ones can
# be on the same call. Google Voice's calls carry Opus.
CODECS = ("opus", "g722", "ulaw", "alaw", "gsm")
DEFAULT_CODECS = ("opus", "g722", "ulaw", "alaw")
GOOGLE_CODECS = ("opus", "g722", "ulaw", "alaw")


def _codecs(value, what: str) -> tuple[str, ...]:
    if value in (None, "", []):
        return ()
    items = value if isinstance(value, list) else str(value).split(",")
    codecs = tuple(dict.fromkeys(str(c).strip().lower() for c in items if str(c).strip()))
    unknown = [c for c in codecs if c not in CODECS]
    if unknown:
        raise OptionError(f"{what} has codecs the gateway can't convert: {', '.join(unknown)}. "
                          f"Use any of {', '.join(CODECS)}")
    return codecs


def _token(value, what: str) -> str:
    value = _text(value, what)
    if not _TOKEN.fullmatch(value):
        raise OptionError(f"{what} is empty or has characters a Google token never has")
    return value


def parse_options(raw: dict) -> Options:
    sip_port = _port(raw, "sip_port", 5070)
    rtp_start = _port(raw, "rtp_start", 10000)
    rtp_end = _port(raw, "rtp_end", 10100)
    if rtp_end - rtp_start < 10:
        raise OptionError("rtp_end must be at least 10 above rtp_start")
    if rtp_start <= sip_port <= rtp_end:
        raise OptionError("sip_port cannot be inside the RTP range")

    default_codecs = _codecs(raw.get("codecs"), "codecs") or DEFAULT_CODECS
    extensions: list[Extension] = []
    for index, item in enumerate(raw.get("extensions") or [], start=1):
        number = _number(item.get("number"), f"extension {index} number")
        password = _text(item.get("password"), f"extension {number} password")
        if len(password) < MIN_PASSWORD:
            raise OptionError(
                f"extension {number} needs a password of at least {MIN_PASSWORD} characters")
        name = _text(item.get("name") or number, f"extension {number} name")
        codecs = _codecs(item.get("codecs"), f"extension {number} codecs") or default_codecs
        auto_answers = item.get("auto_answers") is True
        callers = _callers(item.get("callers"), f"extension {number} callers")
        if callers == () and not auto_answers:
            callers = None  # a person decides whether to pick up
        extensions.append(Extension(number, name, password, codecs, auto_answers, callers))
    numbers = [ext.number for ext in extensions]

    ha_extension = raw.get("home_assistant_extension") or None
    if ha_extension is not None:
        ha_extension = _number(ha_extension, "home_assistant_extension")
        numbers.append(ha_extension)
    if len(set(numbers)) != len(numbers):
        raise OptionError("two extensions have the same number")
    if not numbers:
        raise OptionError("add at least one extension")

    ring = tuple(_number(n, "ring_on_incoming") for n in raw.get("ring_on_incoming") or [])
    unknown = [n for n in ring if n not in numbers]
    if unknown:
        raise OptionError(f"ring_on_incoming lists unknown extensions: {', '.join(unknown)}")
    outside = tuple(dict.fromkeys(
        _number(n, "outside_extensions") for n in raw.get("outside_extensions") or []))
    unknown = [n for n in outside if n not in numbers]
    if unknown:
        raise OptionError(f"outside_extensions lists unknown extensions: {', '.join(unknown)}")

    ha_host = _text(raw.get("home_assistant_host") or "127.0.0.1", "home_assistant_host")
    if not _HOST.fullmatch(ha_host):
        raise OptionError("home_assistant_host must be a host name or IP address")
    ha_port = _port(raw, "home_assistant_port", 5060)
    if ha_extension and ha_port == sip_port and ha_host in ("127.0.0.1", "localhost"):
        raise OptionError("home_assistant_port and sip_port cannot be the same")

    gv_mode = raw.get("google_voice_mode") or "off"
    if gv_mode not in ("off", "web", "gvsip"):
        raise OptionError("google_voice_mode must be off, web or gvsip")
    relay_port = _port(raw, "relay_port", 5090)
    if relay_port in (sip_port, sip_port + 1) or rtp_start <= relay_port <= rtp_end:
        raise OptionError("relay_port must differ from sip_port, sip_port + 1 and the RTP range")
    taken = {sip_port, sip_port + 1, relay_port, *range(rtp_start, rtp_end + 1)}
    if taken & {CALL_API_PORT, MANAGER_PORT}:
        raise OptionError(f"ports {CALL_API_PORT} and {MANAGER_PORT} are used for calls Home "
                          "Assistant starts, so sip_port, relay_port and the RTP range must "
                          "avoid them")
    gv = dict(gv_number=None, gv_refresh_token=None, gv_client_id=None, gv_client_secret=None)
    if gv_mode == "gvsip":
        gv = dict(
            gv_number=_phone(raw.get("google_voice_number")),
            gv_refresh_token=_token(raw.get("google_refresh_token"), "google_refresh_token"),
            gv_client_id=_token(raw.get("google_oauth_client_id"), "google_oauth_client_id"),
            gv_client_secret=_token(
                raw.get("google_oauth_client_secret"), "google_oauth_client_secret"),
        )
    if gv_mode != "off" and not ring:
        raise OptionError("ring_on_incoming needs at least one extension for Google Voice calls")

    return Options(
        sip_port=sip_port, rtp_start=rtp_start, rtp_end=rtp_end,
        extensions=tuple(extensions), ring_on_incoming=ring,
        ha_extension=ha_extension, ha_host=ha_host, ha_port=ha_port,
        gv_mode=gv_mode, relay_port=relay_port,
        call_numbers=_call_numbers(raw.get("call_numbers")),
        hide_caller_id=raw.get("hide_caller_id") is True,
        extension_calling=raw.get("extension_calling") is True,
        call_menu=raw.get("call_menu") is True, outside_extensions=outside,
        ha_callers=_callers(raw.get("home_assistant_callers"), "home_assistant_callers"), **gv,
    )


# ---------------------------------------------------------------- pjsip.conf

def _pjsip(opts: Options, sign_in: WebSignIn | None) -> str:
    out = [
        "; Written by the add-on from its options. Changes here are overwritten.",
        "[global]",
        "type=global",
        "user_agent=Google Voice SIP gateway",
        "keep_alive_interval=90",
        # Phones and Jarvis may run on the same host as Home Assistant, so a
        # matching user name has to win over Home Assistant's address.
        "endpoint_identifier_order=username,ip",
        "",
        "[transport-udp]",
        "type=transport",
        "protocol=udp",
        f"bind=0.0.0.0:{opts.sip_port}",
        "",
        "[transport-tcp]",
        "type=transport",
        "protocol=tcp",
        f"bind=0.0.0.0:{opts.sip_port}",
        "",
    ]
    for ext in opts.extensions:
        out += [
            f"[{ext.number}]",
            "type=endpoint",
            "context=from-local",
            "disallow=all",
            # Several codecs at once, in this order. A call is offered in the
            # codecs both sides share, so Opus passes straight through to an
            # Opus phone; with none shared, in all of these, and Asterisk converts.
            f"allow={','.join(ext.codecs)}",
            "codec_prefs_outgoing_offer=prefer: configured, operation: intersect, keep: all,"
            " transcode: allow",
            f"auth={ext.number}",
            f"aors={ext.number}",
            f'callerid="{ext.name}" <{ext.number}>',
            "direct_media=no",
            "rtp_symmetric=yes",
            "force_rport=yes",
            "rewrite_contact=yes",
            "",
            f"[{ext.number}]",
            "type=auth",
            "auth_type=userpass",
            f"username={ext.number}",
            f"password={ext.password}",
            "",
            f"[{ext.number}]",
            "type=aor",
            "max_contacts=3",
            "remove_existing=yes",
            "qualify_frequency=60",
            "",
        ]
    if opts.ha_extension:
        # Home Assistant's VoIP integration answers calls itself and needs no
        # sign-in. Calls from it are only allowed to reach the extensions.
        out += [
            "[home-assistant]",
            "type=endpoint",
            "context=from-home-assistant",
            "disallow=all",
            "allow=opus,ulaw",
            "aors=home-assistant",
            'callerid="Home Assistant" <%s>' % opts.ha_extension,
            "direct_media=no",
            "",
            "[home-assistant]",
            "type=aor",
            f"contact=sip:{opts.ha_host}:{opts.ha_port}",
            "",
            "[home-assistant]",
            "type=identify",
            "endpoint=home-assistant",
            f"match={opts.ha_host}",
            "",
        ]
    if opts.gv_mode == "gvsip":
        out += _gvsip(opts)
    elif opts.gv_mode == "web" and sign_in:
        out += _web(opts, sign_in)
    return "\n".join(out)


def _gvsip(opts: Options) -> list[str]:
    proxy = f"sip:{GVSIP_PROXY}\\;transport=tls\\;lr\\;hide"
    return [
        "; Google Voice through GVSIP. Experimental: Google may refuse it.",
        "[transport-tls]",
        "type=transport",
        "protocol=tls",
        f"bind=0.0.0.0:{opts.sip_port + 1}",
        "method=tlsv1_2",
        "",
        "[google-voice]",
        "type=registration",
        "transport=transport-tls",
        "outbound_auth=google-voice",
        f"outbound_proxy={proxy}",
        f"server_uri=sip:{GVSIP_REGISTRAR}",
        f"client_uri=sip:{opts.gv_number}@{GVSIP_REGISTRAR}",
        f"contact_user={opts.gv_number}",
        "retry_interval=60",
        "forbidden_retry_interval=600",
        "max_retries=10000",
        "expiration=3600",
        "line=yes",
        "endpoint=google-voice",
        "support_path=yes",
        "support_outbound=yes",
        "",
        "[google-voice]",
        "type=auth",
        "auth_type=google_oauth",
        f"username={opts.gv_number}",
        f"realm={GVSIP_REGISTRAR}",
        f"refresh_token={opts.gv_refresh_token}",
        f"oauth_clientid={opts.gv_client_id}",
        f"oauth_secret={opts.gv_client_secret}",
        "",
        "[google-voice]",
        "type=aor",
        f"contact=sip:{GVSIP_REGISTRAR}",
        "",
        "[google-voice]",
        "type=endpoint",
        "context=from-google-voice",
        "transport=transport-tls",
        "disallow=all",
        # Google's calls in carry Opus only. A call out offers the phone's own
        # codec first, so an Opus phone needs no conversion, then the rest.
        f"allow={','.join(GOOGLE_CODECS)}",
        "codec_prefs_outgoing_offer=prefer: pending, operation: union, keep: all,"
        " transcode: allow",
        "outbound_auth=google-voice",
        f"outbound_proxy={proxy}",
        "aors=google-voice",
        f"from_user={opts.gv_number}",
        "direct_media=no",
        "rtp_symmetric=yes",
        "ice_support=yes",
        "rtcp_mux=yes",
        "media_encryption=sdes",
        "",
    ]


def _web(opts: Options, sign_in: WebSignIn) -> list[str]:
    # Asterisk cannot open a WebSocket, so everything to Google goes through
    # gv_ws_relay.py on this machine, as Asterisk's outbound proxy over TCP.
    # The audio is WebRTC, which Asterisk handles itself.
    proxy = f"sip:127.0.0.1:{opts.relay_port}\\;transport=tcp\\;lr"
    user, domain = sign_in.username, sign_in.domain
    return [
        "; Google Voice the way its web app connects. Sign-in from the integration,",
        f"; valid until {sign_in.expires} (Unix time).",
        "[google-voice]",
        "type=registration",
        "transport=transport-tcp",
        "outbound_auth=google-voice",
        f"outbound_proxy={proxy}",
        f"server_uri=sip:{domain}",
        f"client_uri=sip:{user}@{domain}",
        f"contact_user={user}",
        "retry_interval=60",
        "forbidden_retry_interval=600",
        "max_retries=10000",
        "expiration=3600",
        "line=yes",
        "endpoint=google-voice",
        # As Google's web app: RFC 5626 outbound and Path.
        "support_outbound=yes",
        "support_path=yes",
        "",
        "[google-voice]",
        "type=auth",
        "auth_type=userpass",
        f"realm={domain}",
        f"username={user}",
        f"password={sign_in.password}",
        "",
        "[google-voice]",
        "type=aor",
        f"contact=sip:{domain}",
        "",
        "[google-voice]",
        "type=endpoint",
        "context=from-google-voice",
        "transport=transport-tcp",
        "disallow=all",
        # Google's calls in carry Opus only. A call out offers the phone's own
        # codec first, so an Opus phone needs no conversion, then the rest.
        f"allow={','.join(GOOGLE_CODECS)}",
        "codec_prefs_outgoing_offer=prefer: pending, operation: union, keep: all,"
        " transcode: allow",
        "outbound_auth=google-voice",
        f"outbound_proxy={proxy}",
        "aors=google-voice",
        f"from_user={user}",
        f"from_domain={domain}",
        "webrtc=yes",
        "dtls_auto_generate_cert=yes",
        "direct_media=no",
        "",
    ]


# ------------------------------------------------------------ extensions.conf

def _dial_target(opts: Options, number: str) -> str:
    if number == opts.ha_extension:
        return "PJSIP/home-assistant"
    # Every address the phone is signed in from, not only the first. After a
    # restart that can be an old one, if the phone has moved in the meantime.
    return f"${{PJSIP_DIAL_CONTACTS({number})}}"


def _not_delivered(numbers: tuple[str, ...]) -> str:
    return (f"Call not delivered: {' and '.join(numbers)} not signed in to the gateway"
            if numbers else "Call not delivered: no phone rings for every call")


def _ring(opts: Options, numbers: tuple[str, ...]) -> list[str]:
    """Dialplan steps, after the first, that ring numbers and end the call."""
    targets = [_dial_target(opts, n) for n in numbers]
    return [
        f' same => n,GotoIf($["{"".join(targets)}"=""]?offline)',
        f" same => n,Dial({'&'.join(targets)},30)",
        " same => n,Hangup()",
        f" same => n(offline),Log(WARNING,{_not_delivered(numbers)})",
        # 404, which only says that this device can't take the call. Without a
        # cause it is 603, which asks the caller's side to stop ringing others.
        " same => n,Hangup(3)",
    ]


def _is_caller(numbers: tuple[str, ...], label: str) -> list[str]:
    """Dialplan steps that go to label when CALLER is one of numbers."""
    forms = [form for number in numbers for form in
             (number, number[1:], *([number[2:]] if number.startswith("+1") else []))]
    return [f' same => n,GotoIf($["${{CALLER}}"="{form}"]?{label})' for form in forms]


def _offer(opts: Options) -> list[str]:
    """Dialplan steps, after the first, for a call from outside."""
    outside = opts.outside
    if not outside:
        return _ring(opts, opts.rings)
    # A caller's keys don't come through before the call is answered. The wait
    # lets the audio connect.
    answer = ["Answer()", " same => n,Wait(1)", " same => n,Goto(extension-menu,s,1)"]
    # Digits and + only, because CALLER goes into expressions.
    out = [" same => n,Set(CALLER=${FILTER(0-9+,${CALLERID(num)})})"]
    if None in outside.values():
        return [*out, f" same => n,{answer[0]}", *answer[1:]]
    # Everyone else's call stays unanswered while it rings, so that Google's
    # voicemail still works for them.
    known = tuple(dict.fromkeys(n for who in outside.values() for n in who))
    return [*out, *_is_caller(known, "known"), *_ring(opts, opts.rings),
            f" same => n(known),{answer[0]}", *answer[1:]]


def _ring_answered(opts: Options, numbers: tuple[str, ...], flags: str,
                   offline: list[str], then: list[str]) -> list[str]:
    """Dialplan steps, after the first, that ring numbers in an answered call.

    When nobody picks up, the steps in then have to tell the caller.
    """
    targets = [_dial_target(opts, n) for n in numbers]
    return [
        f' same => n,GotoIf($["{"".join(targets)}"=""]?offline)',
        # r: the caller's side stopped its own ringing tone when we answered.
        f" same => n,Dial({'&'.join(targets)},30,{flags})",
        " same => n,Goto(unanswered)",
        f" same => n(offline),Log(WARNING,{_not_delivered(numbers)})",
        *offline,
        " same => n(unanswered),NoOp()",
        *then,
    ]


def _menu(opts: Options) -> list[str]:
    """Where outside callers enter an extension, with or without a greeting.

    What a caller enters is only looked up in [outside-extensions], so it can
    never reach another extension or place a call out.
    """
    outside = opts.outside
    longest = max(map(len, outside))
    look_up = [" same => n,Log(NOTICE,Outside caller entered ${ENTERED})",
               " same => n,Goto(outside-extensions,${ENTERED},1)"]
    out = ["", "[extension-menu]", "exten => s,1,Set(ROUND=1)",
           # While phones ring, Dial's d option sends a key pressed to this context.
           " same => n,Set(EXITCONTEXT=first-key)"]
    if opts.call_menu:
        out += [
            f" same => n,Set(PROMPT={MENU_GREETING})",
            # Every message before a new try is part of PROMPT, because Read hears
            # keys pressed while it speaks and Playback would lose them.
            f" same => n(ask),Read(ENTERED,${{PROMPT}},{longest},,1,{MENU_WAIT})",
            ' same => n,GotoIf($["${ENTERED}"=""]?everyone,1)',
            *look_up,
        ]
    else:
        out.append(" same => n(ask),Goto(everyone,1)")
    # With no phone to ring, someone who knows an extension still gets time to
    # enter it, while hearing the ringing tone.
    quiet = [] if opts.call_menu else [
        f" same => n,Read(ENTERED,ring,{longest},i,1,{2 * MENU_WAIT})",
        ' same => n,GotoIf($["${ENTERED}"=""]?unanswered)', *look_up]
    out += [
        " same => n(again),Set(ROUND=$[${ROUND}+1])",
        f" same => n,GotoIf($[${{ROUND}}<={MENU_ROUNDS}]?ask:bye,1)",
        "exten => everyone,1,NoOp()",
        *([" same => n,Log(NOTICE,Outside caller entered no extension)",
           " same => n,Playback(pls-hold-while-try)"] if opts.call_menu else []),
        *_ring_answered(opts, opts.rings, "rd", quiet, [
            " same => n,Playback(vm-nobodyavail)", " same => n,Goto(bye,1)"]),
        "exten => bye,1,Playback(vm-goodbye)",
        " same => n,Hangup()",
        "",
        "[first-key]",
        # Read returns at once when it has nothing to play.
        f"exten => _[0-9],1,Read(REST,silence/1,{longest - 1},,1,{MENU_WAIT})",
        " same => n,Set(ENTERED=${EXTEN}${REST})",
        *look_up,
        "",
        "[outside-extensions]",
    ]
    for number, callers in outside.items():
        out.append(f"exten => {number},1,NoOp()")
        if callers is not None:
            out += [*_is_caller(callers, "allowed"),
                    f" same => n,Log(NOTICE,Caller is not on the list for {number})",
                    " same => n,Goto(0,1)",
                    " same => n(allowed),NoOp()"]
        nobody = [f" same => n,Set(PROMPT=vm-nobodyavail&{MENU_GREETING})"] \
            if opts.call_menu else [" same => n,Playback(vm-nobodyavail)"]
        out += [*([" same => n,Playback(transfer)"] if opts.call_menu else []),
                *_ring_answered(opts, (number,), "r", [], [
                    *nobody, " same => n,Goto(extension-menu,s,again)"])]
    # A wrong number, and one that the caller may not reach, sound the same.
    # Without the menu the phones just go on ringing.
    return out + [
        "exten => _[0-9*A-D]!,1,Set(PROMPT=pbx-invalid)",
        " same => n,Goto(extension-menu,s,again)",
    ]


def _extensions(opts: Options, trunk: bool) -> str:
    out = [
        "; Written by the add-on from its options. Changes here are overwritten.",
        "[general]",
        "static=yes",
        "writeprotect=yes",
        "",
        "[internal]",
    ]
    for ext in opts.extensions:
        out += [f"exten => {ext.number},1,NoOp()", *_ring(opts, (ext.number,))]
    if opts.ha_extension:
        out += [f"exten => {opts.ha_extension},1,Dial(PJSIP/home-assistant,30)",
                " same => n,Hangup()"]
    out += [
        "",
        "[from-local]",
        "include => internal",
        # North American numbers dialed the way people dial them, then E.164.
        "exten => _NXXNXXXXXX,1,Goto(outbound,+1${EXTEN},1)",
        "exten => _1NXXNXXXXXX,1,Goto(outbound,+${EXTEN},1)",
        "exten => _011X.,1,Goto(outbound,+${EXTEN:3},1)",
        "exten => _+X.,1,Goto(outbound,${EXTEN},1)",
        "",
        "[from-home-assistant]",
        "include => internal",
        "",
        "[outbound]",
    ]
    if trunk:
        out += [
            # Withheld, Asterisk names the caller "Anonymous", and Google then
            # hides the account's number. gv_call_api.py does the same.
            *(["exten => _+X.,1,Set(CALLERID(pres)=prohib)",
               " same => n,Dial(PJSIP/${EXTEN}@google-voice,60)"] if opts.hide_caller_id else
              ["exten => _+X.,1,Dial(PJSIP/${EXTEN}@google-voice,60)"]),
            " same => n,Hangup()",
        ]
    else:
        out += [
            "exten => _+X.,1,Verbose(1,Outside call to ${EXTEN} refused: no Google Voice trunk)",
            " same => n,Congestion(5)",
        ]
    out += ["", "[from-google-voice]"]
    if trunk:
        out += [
            # GVSIP adds a suffix to the caller's number; keep the number only.
            "exten => s,1,Set(CALLERID(num)=${CUT(CALLERID(num),.,1)})",
            # Tells Home Assistant who is calling. Asterisk adds the caller's
            # number and name to the event itself. See incoming_calls.py.
            " same => n,UserEvent(IncomingCall)",
            *_offer(opts),
            # Google calls the registered contact, whose user part is the
            # account's number (GVSIP) or its long sign-in name (web).
            "exten => _[-_+0-9A-Za-z].,1,Goto(s,1)",
        ]
        if opts.outside:
            out += _menu(opts)
    if trunk and opts.call_numbers:
        out += [
            "",
            "; Calls Home Assistant starts, once answered. See gv_call_api.py.",
            "[announce]",
            # Let a person say hello, or a voicemail greeting finish: go on after
            # 1.5 seconds of silence, or after 20 seconds in any case.
            "exten => s,1,WaitForSilence(1500,1,20)",
            " same => n,Playback(${GV_MESSAGE})",
            " same => n,UserEvent(MessagePlayed,CallID: ${GV_CALL_ID},Status: ${PLAYBACKSTATUS})",
            " same => n,Wait(1)",
            " same => n,Hangup()",
        ]
    out.append("")
    return "\n".join(out)


def _manager(opts: Options, secret: str | None) -> str:
    """Asterisk's manager, for gv_call_api.py on this machine and nothing else.

    The user that follows incoming calls can only read. The one that places
    calls exists only when there are numbers that may be called.
    """
    if not secret or (opts.gv_mode == "off" and not opts.call_numbers):
        return "[general]\nenabled=no\n"
    return "\n".join([
        "[general]", "enabled=yes", "webenabled=no", "bindaddr=127.0.0.1",
        f"port={MANAGER_PORT}", "",
        "[incoming]", f"secret={secret}",
        "deny=0.0.0.0/0.0.0.0", "permit=127.0.0.1/255.255.255.255",
        "read=call,user", "",
        *(["[calls]", f"secret={secret}",
           "deny=0.0.0.0/0.0.0.0", "permit=127.0.0.1/255.255.255.255",
           "read=call,user", "write=call,originate", ""] if opts.call_numbers else []),
    ])


def _rtp(opts: Options, trunk: bool) -> str:
    out = [
        "[general]",
        f"rtpstart={opts.rtp_start}",
        f"rtpend={opts.rtp_end}",
        "icesupport=yes",
    ]
    if trunk:
        out.append(f"stunaddr={GOOGLE_STUN}")
    return "\n".join(out) + "\n"


# Only what the gateway uses. Loading everything, as Asterisk does by default,
# fills the log with errors from modules that have no configuration here.
MODULES = """\
[modules]
autoload=no
; Configuration, timing, crypto
load => res_sorcery_config.so
load => res_sorcery_memory.so
load => res_sorcery_astdb.so
load => res_timing_timerfd.so
; SIP
load => res_pjproject.so
load => res_pjsip.so
load => res_pjsip_session.so
load => res_pjsip_pubsub.so
load => chan_pjsip.so
load => res_pjsip_authenticator_digest.so
load => res_pjsip_outbound_authenticator_digest.so
load => res_pjsip_endpoint_identifier_user.so
load => res_pjsip_endpoint_identifier_ip.so
load => res_pjsip_registrar.so
load => res_pjsip_outbound_registration.so
load => res_pjsip_path.so
load => res_pjsip_nat.so
load => res_pjsip_sdp_rtp.so
load => res_pjsip_caller_id.so
load => res_pjsip_rfc3326.so
load => res_pjsip_dtmf_info.so
load => res_pjsip_dlg_options.so
load => res_pjsip_logger.so
; Audio
load => res_rtp_asterisk.so
load => res_srtp.so
load => bridge_simple.so
load => bridge_native_rtp.so
load => chan_bridge_media.so
load => codec_ulaw.so
load => codec_alaw.so
load => codec_a_mu.so
load => codec_g722.so
load => codec_resample.so
load => codec_gsm.so
; Google Voice's calls carry Opus only, and phones mostly speak ulaw or G.722,
; so Asterisk has to convert between them.
load => res_format_attr_opus.so
load => codec_opus_open_source.so
load => format_pcm.so
; Dialplan
load => pbx_config.so
load => app_dial.so
load => app_verbose.so
load => func_callerid.so
load => func_cut.so
load => func_strings.so
; The menu for outside callers
load => app_read.so
load => format_gsm.so
; Calls Home Assistant starts, and reporting incoming ones
load => app_waitforsilence.so
load => app_playback.so
load => app_userevent.so
load => format_sln.so
"""

# Asterisk core reads these and logs an error when they are missing, though
# their defaults suit the gateway. Alpine's package ships none of them.
QUIET_FILES = ("udptl.conf", "acl.conf", "features.conf", "ccss.conf",
               "pjproject.conf", "stasis.conf", "dsp.conf")

# Ring and busy tones for Congestion() and early media, North American.
INDICATIONS = """\
[general]
country=us
[us]
description = United States / North America
ringcadence = 2000,4000
dial = 350+440
busy = 480+620/500,0/500
ring = 440+480/2000,0/4000
congestion = 480+620/250,0/250
"""

# The add-on's /data folder is kept when the container is replaced. Asterisk's
# database there holds the phones' registrations, so calls reach them right
# after a restart instead of when each phone next signs in.
ASTERISK = """\
[directories]
astdbdir => /data/asterisk
[options]
; Only notices, warnings and errors in the add-on log. The relay and run.sh
; log the Google Voice sign-in and calls themselves.
verbose=0
"""

LOGGER = """\
[general]
dateformat=%F %T
[logfiles]
console => notice,warning,error
"""


def has_trunk(opts: Options, sign_in: WebSignIn | None) -> bool:
    return opts.gv_mode == "gvsip" or (opts.gv_mode == "web" and sign_in is not None)


def render(opts: Options, sign_in: WebSignIn | None = None,
           manager_secret: str | None = None) -> dict[str, str]:
    """Return the files to write, by name."""
    trunk = has_trunk(opts, sign_in)
    quiet = {name: "; Asterisk's defaults.\n" for name in QUIET_FILES}
    return {
        **quiet,
        "manager.conf": _manager(opts, manager_secret),
        "cdr.conf": "[general]\nenable=no\n",
        "cel.conf": "[general]\nenable=no\n",
        "indications.conf": INDICATIONS,
        "asterisk.conf": ASTERISK,
        "pjsip.conf": _pjsip(opts, sign_in),
        "extensions.conf": _extensions(opts, trunk),
        "rtp.conf": _rtp(opts, trunk),
        "modules.conf": MODULES,
        "logger.conf": LOGGER,
    }


def _calling_summary(opts: Options) -> list[str]:
    """What callers from outside can do, for the log."""
    lines = []
    if skipped := [n for n in opts.ring_on_incoming if n not in opts.rings]:
        lines.append(f"{', '.join(skipped)} answers by itself, so it does not ring for every "
                     "call. Only accepted callers who enter it get through.")
    if opts.outside:
        lines.append("Extension calling is on, " + ("with" if opts.call_menu else "without")
                     + " the call menu. Outside callers can enter " + ", ".join(
                         number + ("" if who is None else
                                   f" (only {', '.join('…' + n[-4:] for n in who)})")
                         for number, who in opts.outside.items()) + ".")
    elif opts.extension_calling:
        lines.append("Extension calling is on, but there is no extension that anyone may enter.")
    elif opts.call_menu:
        lines.append("The call menu is off, because it needs extension calling.")
    return lines


def summary(opts: Options, sign_in: WebSignIn | None = None) -> str:
    lines = [f"SIP server on port {opts.sip_port} (UDP and TCP)."]
    lines.append("Extensions: " + ", ".join(f"{e.number} ({e.name})" for e in opts.extensions))
    if opts.ha_extension:
        lines.append(f"Extension {opts.ha_extension} rings Home Assistant at "
                     f"{opts.ha_host}:{opts.ha_port}.")
    if opts.gv_mode == "gvsip":
        lines.append("Google Voice: experimental GVSIP trunk. Incoming calls ring "
                     + (", ".join(opts.rings) or "no phone") + ".")
    elif opts.gv_mode == "web" and sign_in:
        lines.append("Google Voice: web app trunk through the relay. Incoming calls ring "
                     + (", ".join(opts.rings) or "no phone") + ".")
    elif opts.gv_mode == "web":
        lines.append("Google Voice: waiting for the Google Voice integration to share its "
                     "sign-in for calls. Only calls between extensions work until then.")
    else:
        lines.append("Google Voice: off. Only calls between extensions work.")
    if opts.gv_mode != "off":
        lines += _calling_summary(opts)
    if opts.hide_caller_id and opts.gv_mode != "off":
        lines.append("Calls out hide your number. Some phones block such calls.")
    if opts.call_numbers and opts.gv_mode != "off":
        lines.append("Home Assistant can call "
                     + ("any US or Canadian number." if ANY in opts.call_numbers else
                        ", ".join(f"…{n[-4:]}" for n in opts.call_numbers) + "."))
    return "\n".join(lines)


def _manager_secret(target: Path) -> str:
    """The manager's password, made up once so that a reload does not change it."""
    path = target / MANAGER_SECRET_FILE
    if not path.is_file():
        path.touch(mode=0o600)
        path.write_text(secrets.token_hex(24))
    return path.read_text()


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    try:
        opts = parse_options(json.loads(Path(argv[1]).read_text()))
    except OptionError as err:
        print(f"Option problem: {err}", file=sys.stderr)
        return 1
    sign_in = None
    if opts.gv_mode == "web" and len(argv) == 4 and Path(argv[3]).is_file():
        try:
            sign_in = parse_sign_in(json.loads(Path(argv[3]).read_text()))
        except (OptionError, ValueError, AttributeError) as err:
            print(f"Call sign-in problem: {err}", file=sys.stderr)
    target = Path(argv[2])
    for name, text in render(opts, sign_in, _manager_secret(target)).items():
        path = target / name
        path.write_text(text)
        path.chmod(0o640)
    print(summary(opts, sign_in))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
