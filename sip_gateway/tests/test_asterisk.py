"""Run the generated configuration in a real Asterisk and place test calls.

Skipped when Asterisk is not installed. No call leaves the machine: Google
Voice is either off, or its host names cannot be reached from the test.
"""
from __future__ import annotations

import glob
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

import render_config as rc
from sipua import UA

ASTERISK = shutil.which("asterisk")
MODULES = next(iter(glob.glob("/usr/lib*/asterisk/modules")
                    + glob.glob("/usr/lib/*/asterisk/modules")), None)
pytestmark = [
    pytest.mark.skipif(not (ASTERISK and MODULES), reason="Asterisk is not installed"),
]

SIP_PORT, HA_PORT = 25070, 25060


def options(**extra):
    return {
        "sip_port": SIP_PORT, "rtp_start": 26000, "rtp_end": 26100,
        "extensions": [
            {"number": "101", "name": "Kitchen", "password": "secret-101"},
            {"number": "102", "name": "Jarvis", "password": "secret-102"},
        ],
        "ring_on_incoming": ["101"],
        "home_assistant_extension": "200",
        "home_assistant_port": HA_PORT,
        **extra,
    }


@pytest.fixture
def gateway():
    # Asterisk's control socket needs a short path, which pytest's tmp_path is not.
    tmp_path = Path(tempfile.mkdtemp(prefix="gvgw", dir="/tmp"))
    started = []

    def start(raw, files=None):
        etc = tmp_path / "etc"
        etc.mkdir(exist_ok=True)
        for name, text in (files or rc.render(rc.parse_options(raw))).items():
            (etc / name).write_text(text)
        dirs = {d: tmp_path / d for d in ("lib", "data", "spool", "run", "log")}
        for path in dirs.values():
            path.mkdir(exist_ok=True)
        conf = etc / "asterisk.conf"
        conf.write_text(
            "[directories]\n"
            f"astetcdir => {etc}\nastmoddir => {MODULES}\n"
            f"astvarlibdir => {dirs['lib']}\nastdbdir => {dirs['data']}\n"
            f"astkeydir => {dirs['lib']}\nastdatadir => /usr/share/asterisk\n"
            f"astspooldir => {dirs['spool']}\nastrundir => {dirs['run']}\n"
            f"astlogdir => {dirs['log']}\n[options]\n")
        proc = subprocess.Popen([ASTERISK, "-C", str(conf), "-f"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started.append(proc)

        def cli(command):
            return subprocess.run([ASTERISK, "-C", str(conf), "-rx", command],
                                  capture_output=True, text=True, timeout=10).stdout

        deadline = time.monotonic() + 90
        while "fully booted" not in (shown := cli("core waitfullybooted")):
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"Asterisk did not start (exit {proc.poll()}): {shown!r}")
            time.sleep(1)
        return cli

    def replace(raw):
        """Stop the gateway and start it in a new container: only /data is kept."""
        started[-1].terminate()
        started[-1].wait(10)
        for name in ("etc", "lib", "spool", "run", "log"):
            shutil.rmtree(tmp_path / name)
        return start(raw)

    start.replace = replace
    yield start
    for proc in started:
        proc.terminate()
        proc.wait(10)
    shutil.rmtree(tmp_path, ignore_errors=True)


def in_thread(func, *args):
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("value", func(*args)))
    thread.start()
    return thread, result


def test_extensions_register_and_call_each_other(gateway):
    gateway(options())
    caller, callee = UA("101", "secret-101", SIP_PORT), UA("102", "secret-102", SIP_PORT)
    try:
        assert caller.register().startswith("SIP/2.0 200")
        assert callee.register().startswith("SIP/2.0 200")
        thread, ring = in_thread(callee.wait_for_invite)
        final = caller.call("102")
        thread.join()
        assert ring["value"]["from"].startswith('"Kitchen" <sip:101@')
        assert final.startswith("SIP/2.0 486")
    finally:
        caller.close()
        callee.close()


def test_phones_stay_registered_when_the_container_is_replaced(gateway):
    gateway(options())
    phone, caller = UA("101", "secret-101", SIP_PORT), UA("102", "secret-102", SIP_PORT)
    try:
        assert phone.register().startswith("SIP/2.0 200")
        gateway.replace(options())
        caller.register()
        thread, ring = in_thread(phone.wait_for_invite)  # without signing in again
        final = caller.call("101")
        thread.join()
        assert ring["value"]["from"].startswith('"Jarvis" <sip:102@')
        assert final.startswith("SIP/2.0 486")
    finally:
        phone.close()
        caller.close()


def test_a_phone_that_moved_during_a_restart_still_rings(gateway):
    """The old address is restored too, and must not take the call alone."""
    gateway(options())
    before = UA("101", "secret-101", SIP_PORT)
    before.register()
    before.close()
    gateway.replace(options())
    after, caller = UA("101", "secret-101", SIP_PORT), UA("102", "secret-102", SIP_PORT)
    try:
        after.register()
        caller.register()
        thread, answered = in_thread(after.answer_call)
        final = caller.call("101")
        thread.join()
        assert final.startswith("SIP/2.0 200")
        assert after.hang_up(answered["value"]).startswith("SIP/2.0 200")
    finally:
        after.close()
        caller.close()


def test_calling_a_phone_that_is_not_signed_in(gateway):
    gateway(options())
    caller = UA("101", "secret-101", SIP_PORT)
    try:
        caller.register()
        # Not 603, which would tell Google to stop ringing other devices.
        assert caller.call("102").startswith("SIP/2.0 404")
    finally:
        caller.close()


def test_wrong_password_is_refused(gateway):
    gateway(options())
    ua = UA("101", "not-the-password", SIP_PORT)
    try:
        assert ua.register().split()[1] in ("401", "403")
    finally:
        ua.close()


def test_home_assistant_extension_rings_home_assistant(gateway):
    gateway(options())
    caller = UA("101", "secret-101", SIP_PORT)
    home_assistant = UA("ha", "", SIP_PORT, port=HA_PORT)
    try:
        caller.register()
        thread, ring = in_thread(home_assistant.wait_for_invite)
        caller.call("200")
        thread.join()
        assert ring["value"]["to"].startswith("<sip:127.0.0.1:%d>" % HA_PORT) \
            or "127.0.0.1" in ring["value"]["to"]
    finally:
        caller.close()
        home_assistant.close()


def test_outside_number_without_google_voice_is_refused(gateway):
    cli = gateway(options())
    caller = UA("101", "secret-101", SIP_PORT)
    try:
        caller.register()
        final = caller.call("5552345678")
        assert final.split()[1] in ("503", "486", "480")
        assert "google-voice" not in cli("pjsip show endpoints")
    finally:
        caller.close()


def test_gvsip_trunk_loads_with_google_oauth(gateway):
    cli = gateway(options(
        google_voice_mode="gvsip", google_voice_number="+15552345678",
        google_refresh_token="1//test", google_oauth_client_id="id.apps.googleusercontent.com",
        google_oauth_client_secret="test-secret"))
    auth = cli("pjsip show auth google-voice")
    assert "google_oauth" in auth
    assert "obihai.sip.google.com" in cli("pjsip show registrations")
    # An outside number is sent to the Google Voice trunk.
    assert "PJSIP/${EXTEN}@google-voice" in cli("dialplan show outbound")


# ------------------------------------------------- Menu for outside callers

@pytest.fixture
def menu(outside):
    return outside(call_menu=True, outside_extensions=["103"])


@pytest.fixture
def outside(gateway, monkeypatch):
    """The gateway with extension calling, phones at 101 and 103, and an outside caller.

    The caller signs in as 102, which is moved to where Google's calls come in.
    """
    monkeypatch.setattr(rc, "MENU_GREETING", str(
        Path(rc.__file__).parents[2] / "share/gv-gateway/extension-menu"))
    uas = {}

    def start(caller="102", **extra):
        raw = options(google_voice_mode="gvsip", google_voice_number="+15552345678",
                      google_refresh_token="1//test", google_oauth_client_id="id",
                      google_oauth_client_secret="test-secret", extension_calling=True, **extra)
        raw["extensions"].append({"number": "103", "name": "Office", "password": "secret-103"})
        files = rc.render(rc.parse_options(raw))
        before, after = files["pjsip.conf"].split("[102]", 1)
        files["pjsip.conf"] = before + "[102]" + after.replace(
            "context=from-local", "context=from-google-voice", 1).replace(
            "<102>", f"<{caller}>", 1)
        gateway(None, files=files)
        uas.update({n: UA(n, f"secret-{n}", SIP_PORT) for n in ("101", "102", "103")})
        for ua in uas.values():
            assert ua.register().startswith("SIP/2.0 200")
        uas["200"] = UA("ha", "", SIP_PORT, port=HA_PORT)
        return uas

    yield start
    for ua in uas.values():
        ua.close()


def test_an_outside_caller_reaches_the_extension_they_enter(menu):
    port = menu["102"].call_with_keys("s1")
    time.sleep(2)  # during the greeting
    thread, answered = in_thread(menu["103"].answer_call)
    menu["102"].press("103", port)
    thread.join()
    assert menu["103"].hang_up(answered["value"]).startswith("SIP/2.0 200")
    menu["102"].wait_for_bye()


def test_an_outside_caller_who_enters_nothing_rings_the_usual_phones(menu):
    menu["102"].call_with_keys("s1")
    answered = menu["101"].answer_call(timeout=20)
    assert menu["101"].hang_up(answered).startswith("SIP/2.0 200")
    menu["102"].wait_for_bye()


def test_an_outside_caller_cannot_enter_an_extension_that_is_not_listed(menu):
    thread, ring = in_thread(menu["103"].wait_for_invite, 20)
    port = menu["102"].call_with_keys("s1")
    time.sleep(2)
    menu["102"].press("101", port)
    with pytest.raises(TimeoutError):
        menu["101"].wait_for_invite(timeout=1.5)
    # Told so, and heard when they try again before the message ends.
    menu["102"].press("103", port)
    thread.join()
    assert "from" in ring["value"]


def test_secret_menu_rings_the_usual_phones_until_an_extension_is_entered(outside):
    uas = outside(ring_on_incoming=["101", "200"])
    ringing, rang = in_thread(uas["101"].wait_for_invite, 10, "180 Ringing")
    port = uas["102"].call_with_keys("s1")
    ringing.join()
    assert "from" in rang["value"]
    with pytest.raises(TimeoutError):  # it would pick up at once
        uas["200"].wait_for_invite(timeout=1)
    thread, answered = in_thread(uas["103"].answer_call)
    uas["102"].press("103", port)
    thread.join()
    assert uas["103"].hang_up(answered["value"]).startswith("SIP/2.0 200")
    uas["102"].wait_for_bye()


@pytest.mark.parametrize(("caller", "accepted"), [("+15552223333", True), ("+15554445555", False)])
def test_home_assistant_answers_only_accepted_callers(outside, caller, accepted):
    uas = outside(caller, home_assistant_callers=["555-222-3333"])
    ringing, _ = in_thread(uas["101"].wait_for_invite, 10, "180 Ringing")
    port = uas["102"].call_with_keys("s1")
    ringing.join()
    thread, answered = in_thread(uas["200"].wait_for_invite, 6)
    uas["102"].press("200", port)
    thread.join()
    assert ("value" in answered) is accepted


def test_secret_menu_when_no_usual_phone_is_signed_in(outside):
    uas = outside(ring_on_incoming=["200"])  # so nothing rings
    port = uas["102"].call_with_keys("s1")
    time.sleep(2)
    thread, ring = in_thread(uas["103"].wait_for_invite, 10)
    uas["102"].press("103", port)
    thread.join()
    assert "from" in ring["value"]


def test_a_caller_on_no_list_is_not_answered(outside):
    uas = outside("+15554445555", outside_extensions=["200"],
                  home_assistant_callers=["+15552223333"])
    thread, _ = in_thread(uas["101"].wait_for_invite)  # says it is busy
    assert uas["102"].call("s1").startswith("SIP/2.0 486")
    thread.join()


# ------------------------------------------------- Google Voice, web app way

import asyncio
import re

import json

from fake_google import SERVICE_ROUTE, FakeGoogle
from gv_ws_relay import Relay

RELAY_PORT = 25090
SIGN_IN = rc.WebSignIn(username="AXWRtest-user_0123456789abcdefghijklmnopqrstuvwxyzABCDEFG=", password="cGFzc3dvcmQrLzEyMzQ1Ng==", domain=rc.WEB_SIP_DOMAIN,
                       expires=2_000_000_000)


@pytest.fixture
def google(tmp_path):
    """A fake Google Voice and the relay, on an event loop in a thread."""
    sign_in_file = tmp_path / "sign_in.json"
    sign_in_file.write_text(json.dumps({"data": {
        "device_id": "HaGateway012", "instance_id": "3BF6BA1D-F42D-D5E9-291F-4DE970135203"}}))
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    def run(coro, timeout=15):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)

    fake = FakeGoogle(SIGN_IN.username, SIGN_IN.password)
    run(fake.start())
    bridge = Relay(fake.url, "127.0.0.1", RELAY_PORT, sign_in=sign_in_file)
    run(bridge.start())
    fake.run, fake.loop = run, loop
    yield fake
    run(bridge.close())
    run(fake.close())
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


async def _wait(awaitable, timeout=15):
    return await asyncio.wait_for(awaitable, timeout)


def test_web_trunk_registers_and_places_calls(gateway, google, caplog):
    caplog.set_level("INFO", logger="gv_ws_relay")
    opts = rc.parse_options(options(google_voice_mode="web", relay_port=RELAY_PORT))
    cli = gateway_with(gateway, opts)
    google.run(_wait(google.registered.wait()), timeout=20)
    assert google.origins == ["https://voice.google.com"]
    register = [m for m in google.received if m.start.startswith("REGISTER")][-1]
    assert register.start == f"REGISTER sip:{rc.WEB_SIP_DOMAIN} SIP/2.0"
    assert register.values("via")[0].startswith("SIP/2.0/WSS ")
    contact = register.values("contact")[0]
    assert ".invalid;transport=wss" in contact
    assert 'device-id="HaGateway012"' in contact and "reg-id=1" in contact
    assert register.values("user-agent")[0].startswith("GoogleVoice voice.web-frontend")
    assert register.values("route") == []
    assert "Registered" in cli("pjsip show registrations")

    caller = UA("101", "secret-101", SIP_PORT)
    try:
        caller.register()
        invite = google.run(_waiter(google, "INVITE"))
        final = caller.call("5552345678")
        sent = google.run(_wait(_future(invite)))
        assert sent.start == f"INVITE sip:+15552345678@{rc.WEB_SIP_DOMAIN} SIP/2.0"
        assert sent.values("route") == [f"<{SERVICE_ROUTE}>"]
        assert sent.values("from")[0].startswith("<sip:")  # not "Anonymous"
        assert "UDP/TLS/RTP/SAVPF" in sent.body.decode()  # WebRTC audio
        assert final.startswith("SIP/2.0 486")
        logged = [r.getMessage() for r in caplog.records]
        assert "Google Voice accepted the sign-in. Calls can come in and go out." in logged
        assert "Outgoing call to …5678" in logged
        assert "Google Voice answered the call: 486 Busy Here" in logged
    finally:
        caller.close()


async def _future(future):
    return await future


async def _waiter(google, start):
    return google.wait_for(start)


def test_web_trunk_takes_calls_and_hangs_up_through_the_relay(gateway, google):
    opts = rc.parse_options(options(google_voice_mode="web", relay_port=RELAY_PORT))
    gateway_with(gateway, opts)
    google.run(_wait(google.registered.wait()), timeout=20)
    phone = UA("101", "secret-101", SIP_PORT)
    try:
        phone.register()
        target = re.search(r"<([^>]+)>", google.contact).group(1)
        thread, answered = in_thread(phone.answer_call)
        google.run(_future_call(google, google.invite(target, "call-1")))
        thread.join()
        bye = google.run(_bye_after(google, phone, answered["value"]))
        assert bye.start == "BYE sip:caller@media.voice.example;transport=ws SIP/2.0"
        assert bye.values("route") == ["<sip:rr.voice.example;transport=ws;lr>"]
    finally:
        phone.close()


async def _future_call(google, invite):
    await google.send(invite)


async def _bye_after(google, phone, dialog):
    waiter = google.wait_for("BYE")
    loop = asyncio.get_running_loop()
    final = await loop.run_in_executor(None, phone.hang_up, dialog)
    assert final.startswith("SIP/2.0 200")
    return await asyncio.wait_for(waiter, 10)


def gateway_with(start, opts):
    """Start the gateway from parsed options and the test sign-in."""
    return start(None, files=rc.render(opts, SIGN_IN))


@pytest.mark.parametrize(("codecs", "answer", "converts"), [
    (None, "opus", False),        # an Opus phone, such as the WP816: passed through
    (["g722", "ulaw"], "G722", True),
    (["ulaw"], "PCMU", True),
])
def test_google_opus_reaches_phones_with_other_codecs(gateway, google, codecs, answer, converts):
    extension = {"number": "101", "name": "Kitchen", "password": "secret-101"}
    if codecs:
        extension["codecs"] = codecs
    opts = rc.parse_options(options(google_voice_mode="web", relay_port=RELAY_PORT,
                                    extensions=[extension]))
    cli = gateway_with(gateway, opts)
    google.run(_wait(google.registered.wait()), timeout=20)
    phone = UA("101", "secret-101", SIP_PORT)
    try:
        phone.register()
        target = re.search(r"<([^>]+)>", google.contact).group(1)
        thread, answered = in_thread(lambda: phone.answer_call(codec=answer))
        google.run(_future_call(google, google.invite(target, f"call-{answer}")))
        thread.join()
        dialog = answered["value"]
        first = (codecs or ["opus"])[0].replace("ulaw", "pcmu")
        assert dialog["offered"].lower().split(",")[0] == first
        channel = next(line.split("!")[0] for line in cli("core show channels concise").splitlines()
                       if line.startswith("PJSIP/101-"))
        shown = cli(f"core show channel {channel}")
        assert ("ReadTranscode: Yes" in shown) is converts, shown
        bye = google.run(_bye_after(google, phone, dialog))
        assert bye.start.startswith("BYE ")
    finally:
        phone.close()


def test_one_call_rings_phones_with_different_codecs(gateway, google):
    extensions = [
        {"number": "101", "name": "Desk", "password": "secret-101"},
        {"number": "102", "name": "Kitchen", "password": "secret-102", "codecs": ["ulaw"]},
    ]
    opts = rc.parse_options(options(google_voice_mode="web", relay_port=RELAY_PORT,
                                    extensions=extensions, ring_on_incoming=["101", "102"]))
    gateway_with(gateway, opts)
    google.run(_wait(google.registered.wait()), timeout=20)
    desk, kitchen = UA("101", "secret-101", SIP_PORT), UA("102", "secret-102", SIP_PORT)
    try:
        desk.register()
        kitchen.register()
        target = re.search(r"<([^>]+)>", google.contact).group(1)
        ringing, rang = in_thread(desk.wait_for_invite, 10.0, "180 Ringing")
        answering, answered = in_thread(lambda: kitchen.answer_call(codec="PCMU"))
        google.run(_future_call(google, google.invite(target, "call-both")))
        ringing.join()
        answering.join()
        assert rang["value"]["call-id"]  # the desk phone rang at the same time
        assert answered["value"]["offered"].lower().startswith("pcmu")
        assert "opus" not in answered["value"]["offered"].lower()
        bye = google.run(_bye_after(google, kitchen, answered["value"]))
        assert bye.start.startswith("BYE ")
    finally:
        desk.close()
        kitchen.close()


def test_google_call_rings_the_phone_that_is_signed_in(gateway, google):
    opts = rc.parse_options(options(google_voice_mode="web", relay_port=RELAY_PORT,
                                    ring_on_incoming=["101", "102"]))
    gateway_with(gateway, opts)
    google.run(_wait(google.registered.wait()), timeout=20)
    phone = UA("102", "secret-102", SIP_PORT)  # 101 is not signed in
    try:
        phone.register()
        target = re.search(r"<([^>]+)>", google.contact).group(1)
        thread, answered = in_thread(lambda: phone.answer_call(codec="opus"))
        google.run(_future_call(google, google.invite(target, "call-one")))
        thread.join()
        assert google.run(_bye_after(google, phone, answered["value"])).start.startswith("BYE ")
    finally:
        phone.close()
