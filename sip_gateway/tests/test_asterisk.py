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

    def start(raw):
        etc = tmp_path / "etc"
        etc.mkdir()
        for name, text in rc.render(rc.parse_options(raw)).items():
            (etc / name).write_text(text)
        dirs = {d: tmp_path / d for d in ("lib", "spool", "run", "log")}
        for path in dirs.values():
            path.mkdir()
        conf = etc / "asterisk.conf"
        conf.write_text(
            "[directories]\n"
            f"astetcdir => {etc}\nastmoddir => {MODULES}\n"
            f"astvarlibdir => {dirs['lib']}\nastdbdir => {dirs['lib']}\n"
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
