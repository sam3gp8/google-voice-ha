"""The WebSocket relay between Asterisk and Google Voice."""
from __future__ import annotations

import pytest

import gv_ws_relay as relay
from gv_ws_relay import Rewriter, parse, split_stream

REGISTER = (
    b"REGISTER sip:web.c.pbx.voice.sip.google.com SIP/2.0\r\n"
    b"Via: SIP/2.0/TCP 127.0.0.1:5070;rport;branch=z9hG4bKabc\r\n"
    b"Route: <sip:127.0.0.1:5090;transport=tcp;lr>\r\n"
    b"From: <sip:user@web.c.pbx.voice.sip.google.com>;tag=1\r\n"
    b"To: <sip:user@web.c.pbx.voice.sip.google.com>\r\n"
    b"Contact: <sip:user@127.0.0.1:5070;transport=TCP;line=xyz>;reg-id=1\r\n"
    b"Call-ID: c1\r\nCSeq: 1 REGISTER\r\nContent-Length: 0\r\n\r\n"
)


def rewriter():
    return Rewriter("127.0.0.1", 5090, fake_host="abc.invalid")


def test_split_stream_handles_keepalives_and_bodies():
    buffer = bytearray(b"\r\n\r\n" + REGISTER + b"INVITE sip:x SIP/2.0\r\nl: 3\r\n\r\nabcOPT")
    messages = split_stream(buffer)
    assert [m.split(b" ")[0] for m in messages] == [b"REGISTER", b"INVITE"]
    assert messages[1].endswith(b"abc")
    assert bytes(buffer) == b"OPT"


def test_register_goes_out_as_a_browser_would():
    out = rewriter().outgoing(parse(REGISTER))
    assert out.values("via") == ["SIP/2.0/WSS abc.invalid;rport;keep;branch=z9hG4bKabc"]
    assert out.values("route") == []
    assert out.values("contact") == ["<sip:user@abc.invalid;transport=wss;line=xyz>;reg-id=1"]
    assert out.values("x-google-client-info") == [relay.CLIENT_INFO]


def test_register_carries_the_web_apps_contact_parameters(tmp_path):
    sign_in = tmp_path / "sign_in.json"
    sign_in.write_text('{"data": {"device_id": "AbCdEf123456", '
                       '"instance_id": "3BF6BA1D-F42D-D5E9-291F-4DE970135203"}}')
    params = relay.Relay("ws://x", "127.0.0.1", 5090, sign_in=sign_in)._register_params()
    rw = Rewriter("127.0.0.1", 5090, fake_host="abc.invalid", register_params=params)
    contact = rw.outgoing(parse(REGISTER.replace(b";reg-id=1", b""))).values("contact")[0]
    assert contact == (
        '<sip:user@abc.invalid;transport=wss;line=xyz>;reg-id=1'
        ';+g.3gpp.icsi-ref="urn%3Aurn-7%3A3gpp-service.ims.icsi.mmtel"'
        ';+sip.instance="<urn:uuid:3BF6BA1D-F42D-D5E9-291F-4DE970135203>"'
        ';device-id="AbCdEf123456"')
    user_agent = parse(REGISTER.replace(b"Content-Length", b"User-Agent: Asterisk\r\nContent-Length"))
    assert rw.outgoing(user_agent).values("user-agent") == [relay.WEB_USER_AGENT]


def test_service_route_goes_on_new_calls_only():
    rw = rewriter()
    rw.outgoing(parse(REGISTER))
    ok = rw.incoming(parse(
        b"SIP/2.0 200 OK\r\nVia: SIP/2.0/WSS abc.invalid;branch=z9hG4bKabc\r\n"
        b"Require: outbound\r\nService-Route: <sip:203.0.113.5:443;transport=udp;lr;uri-econt=x>\r\n"
        b"CSeq: 1 REGISTER\r\nContent-Length: 0\r\n\r\n"))
    assert ok.values("service-route") == []
    invite = rw.outgoing(parse(
        b"INVITE sip:+15552345678@web.c.pbx.voice.sip.google.com SIP/2.0\r\n"
        b"Via: SIP/2.0/TCP 127.0.0.1:5070;branch=z9hG4bKi\r\n"
        b"Route: <sip:127.0.0.1:5090;transport=tcp;lr>\r\nTo: <sip:+15552345678@x>\r\n"
        b"CSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n"))
    assert invite.values("route") == ["<sip:203.0.113.5:443;transport=udp;lr;uri-econt=x>"]
    in_call = rw.outgoing(parse(
        b"BYE sip:peer@x SIP/2.0\r\nVia: SIP/2.0/TCP 127.0.0.1:5070;branch=z9hG4bKb\r\n"
        b"To: <sip:peer@x>;tag=1\r\nCSeq: 2 BYE\r\nContent-Length: 0\r\n\r\n"))
    assert in_call.values("route") == []


def test_reply_comes_back_as_asterisk_sent_it():
    rw = rewriter()
    rw.outgoing(parse(REGISTER))
    reply = parse(
        b"SIP/2.0 200 OK\r\nVia: SIP/2.0/WSS abc.invalid;rport=1;received=1.2.3.4;branch=z9hG4bKabc\r\n"
        b"Contact: <sip:user@abc.invalid;transport=wss;line=xyz>;reg-id=1;expires=3600\r\n"
        b"CSeq: 1 REGISTER\r\nContent-Length: 0\r\n\r\n")
    back = rw.incoming(reply)
    assert back.values("via") == ["SIP/2.0/TCP 127.0.0.1:5070;rport;branch=z9hG4bKabc"]
    assert back.values("contact") == [
        "<sip:user@127.0.0.1:5070;transport=tcp;line=xyz>;reg-id=1;expires=3600"]


def test_googles_addresses_are_routed_back_through_the_relay():
    rw = rewriter()
    rw.outgoing(parse(REGISTER))
    invite = parse(
        b"INVITE sip:user@abc.invalid;transport=wss;line=xyz SIP/2.0\r\n"
        b"Via: SIP/2.0/WSS edge.google;branch=z9hG4bKg\r\n"
        b"Record-Route: <sip:rr1.google;transport=ws;lr>, <sip:rr2.google;lr>\r\n"
        b"Contact: <sip:peer@media.google;transport=ws>\r\n"
        b"CSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n")
    inside = rw.incoming(invite)
    assert inside.start == "INVITE sip:user@127.0.0.1:5070;transport=tcp;line=xyz SIP/2.0"
    assert inside.values("via") == ["SIP/2.0/WSS edge.google;branch=z9hG4bKg"]
    routes = [v.strip("<>") for v in relay.split_list(inside.values("record-route")[0])]
    assert all(r.startswith("sip:127.0.0.1:5090;transport=tcp;lr;gvr=") for r in routes)
    contact = inside.values("contact")[0].strip("<>")
    assert contact.startswith("sip:peer@127.0.0.1:5090;transport=tcp;gvr=")

    bye = parse((
        f"BYE {contact} SIP/2.0\r\n"
        f"Via: SIP/2.0/TCP 127.0.0.1:5070;rport;branch=z9hG4bKbye\r\n"
        f"Route: <sip:127.0.0.1:5090;transport=tcp;lr>, <{routes[0]}>, <{routes[1]}>\r\n"
        f"CSeq: 2 BYE\r\nContent-Length: 0\r\n\r\n").encode())
    out = rw.outgoing(bye)
    assert out.start == "BYE sip:peer@media.google;transport=ws SIP/2.0"
    assert out.values("route") == ["<sip:rr1.google;transport=ws;lr>, <sip:rr2.google;lr>"]


def test_responses_from_asterisk_keep_googles_via():
    rw = rewriter()
    rw.outgoing(parse(REGISTER))
    ok = parse(b"SIP/2.0 200 OK\r\nVia: SIP/2.0/WSS edge.google;branch=z9hG4bKg\r\n"
               b"Contact: <sip:user@127.0.0.1:5070;transport=TCP>\r\n"
               b"CSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n")
    out = rw.outgoing(ok)
    assert out.values("via") == ["SIP/2.0/WSS edge.google;branch=z9hG4bKg"]
    assert out.values("contact") == ["<sip:user@abc.invalid;transport=wss>"]
    assert out.values("x-google-client-info") == []


def test_body_is_untouched_and_length_recomputed():
    body = b"v=0\r\na=fingerprint:sha-256 AB\r\n"
    msg = parse(b"INVITE sip:x SIP/2.0\r\nVia: SIP/2.0/TCP 127.0.0.1:5070;branch=z9hG4bKi\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
    encoded = rewriter().outgoing(msg).encode()
    assert encoded.endswith(b"\r\n\r\n" + body)
    assert f"Content-Length: {len(body)}".encode() in encoded


def _setup(start, *events):
    body = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\n" + "".join(
        f"a=rtpmap:{pt} telephone-event/{rate}\r\n" for pt, rate in events)
    return parse(f"{start}\r\nFrom: <sip:+15557654321@x>;tag=a\r\nTo: <sip:u@x>\r\n"
                 f"Call-ID: k1\r\nCSeq: 1 INVITE\r\n\r\n{body}".encode())


def test_key_presses_at_48000_are_shown_to_asterisk_as_8000():
    rw = rewriter()
    seen = rw.incoming(_setup("INVITE sip:u@x SIP/2.0", (110, 48000)))
    assert b"a=rtpmap:110 telephone-event/8000\r\n" in seen.body
    assert b"opus/48000/2" in seen.body
    answer = rw.outgoing(_setup("SIP/2.0 200 OK", (110, 8000)))
    assert b"a=rtpmap:110 telephone-event/48000\r\n" in answer.body


def test_key_presses_already_at_8000_are_left_alone():
    rw = rewriter()
    offer = _setup("INVITE sip:u@x SIP/2.0", (110, 48000), (126, 8000))
    assert rw.incoming(offer).body == offer.body
    answer = _setup("SIP/2.0 200 OK", (126, 8000))
    assert rw.outgoing(answer).body == answer.body


def test_the_log_says_when_a_call_carries_no_key_presses():
    assert "no key presses" in relay.describe(_setup("INVITE sip:u@x SIP/2.0"), "in")
    assert relay.describe(_setup("INVITE sip:u@x SIP/2.0", (126, 8000)), "in") \
        == "Incoming call from …4321"


def test_bad_message_is_refused():
    with pytest.raises(relay.SipError):
        parse(b"REGISTER sip:x SIP/2.0\r\nno colon here\r\n\r\n")


def test_log_lines_say_what_happened_without_full_numbers():
    ok = parse(b"SIP/2.0 200 OK\r\nCSeq: 2 REGISTER\r\nContent-Length: 0\r\n\r\n")
    assert "accepted the sign-in" in relay.describe(ok, "in")
    refused = parse(b"SIP/2.0 403 Forbidden\r\nCSeq: 2 REGISTER\r\nContent-Length: 0\r\n\r\n")
    assert relay.describe(refused, "in") == "Google Voice refused the sign-in: 403 Forbidden"
    challenge = parse(b"SIP/2.0 401 Unauthorized\r\nCSeq: 1 REGISTER\r\nContent-Length: 0\r\n\r\n")
    assert relay.describe(challenge, "in") is None
    out = parse(b"INVITE sip:+15552345678@x SIP/2.0\r\nTo: <sip:+15552345678@x>\r\n"
                b"CSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n")
    assert relay.describe(out, "out") == "Outgoing call to …5678"
    incoming = parse(b"INVITE sip:u@x SIP/2.0\r\nFrom: <sip:+15557654321@x>;tag=a\r\n"
                     b"To: <sip:u@x>\r\nCSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n")
    assert relay.describe(incoming, "in") == "Incoming call from …4321"
    busy = parse(b"SIP/2.0 486 Busy Here\r\nCSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n")
    assert relay.describe(busy, "in") == "Google Voice answered the call: 486 Busy Here"
