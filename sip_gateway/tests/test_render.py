"""Check the options the add-on accepts and the configuration it writes."""
import json
from pathlib import Path

import pytest

import render_config as rc

BASE = {
    "extensions": [{"number": "101", "name": "Kitchen", "password": "secret-101"}],
    "ring_on_incoming": ["101"],
}
GVSIP = {
    "google_voice_mode": "gvsip", "google_voice_number": "555-234-5678",
    "google_refresh_token": "1//refresh", "google_oauth_client_id": "id.apps.googleusercontent.com",
    "google_oauth_client_secret": "secret",
}


def files(**extra):
    return rc.render(rc.parse_options({**BASE, **extra}))


def test_defaults_avoid_home_assistants_sip_port():
    opts = rc.parse_options(BASE)
    assert opts.sip_port == 5070
    assert "bind=0.0.0.0:5070" in files()["pjsip.conf"]


def test_google_voice_off_has_no_trunk():
    out = files()
    assert "google" not in out["pjsip.conf"]
    assert "Congestion" in out["extensions.conf"]
    assert "stunaddr" not in out["rtp.conf"]


def test_gvsip_trunk():
    out = files(**GVSIP)
    pjsip = out["pjsip.conf"]
    assert "auth_type=google_oauth" in pjsip
    assert "client_uri=sip:+15552345678@obihai.sip.google.com" in pjsip
    assert "media_encryption=sdes" in pjsip
    assert "Dial(PJSIP/${EXTEN}@google-voice,60)" in out["extensions.conf"]
    assert "Dial(${PJSIP_DIAL_CONTACTS(101)},30)" in out["extensions.conf"].split("[from-google-voice]")[1]


ALL = {
    **GVSIP, "home_assistant_extension": "104", "ring_on_incoming": ["101", "102", "104"],
    "extensions": [{"number": n, "password": f"secret-{n}"} for n in ("101", "102")]}
ME, OTHER = "+15552223333", "+15554445555"


def incoming(**extra):
    text = files(**{**ALL, **extra})["extensions.conf"]
    return text.split("[from-google-voice]")[1]


def test_home_assistant_does_not_take_ordinary_calls():
    out = incoming()
    assert "home-assistant" not in out and "PJSIP_DIAL_CONTACTS(102)" in out
    assert "104 answers by itself" in rc.summary(rc.parse_options({**BASE, **ALL}))
    # A phone that answers by itself can be marked, and then only its callers reach it.
    auto = [{**ALL["extensions"][0]}, {**ALL["extensions"][1], "auto_answers": True}]
    assert "(102)" not in incoming(extensions=auto)
    opts = rc.parse_options({**BASE, **ALL, "extensions": auto, "extension_calling": True})
    assert opts.outside == {"101": None}


def test_menu_needs_extension_calling():
    for extra in ({}, {"call_menu": True}, {"outside_extensions": ["101"]}):
        assert "Answer" not in incoming(**extra) and "extension-menu" not in incoming(**extra)
    opts = rc.parse_options({**BASE, **ALL, "call_menu": True})
    assert "needs extension calling" in rc.summary(opts)
    secret = incoming(extension_calling=True)
    assert "Answer" in secret and rc.MENU_GREETING not in secret
    assert rc.MENU_GREETING in incoming(extension_calling=True, call_menu=True)


def test_who_may_enter_which_extension():
    def outside(**extra):
        return rc.parse_options({**BASE, **ALL, "extension_calling": True, **extra}).outside

    assert outside() == {"101": None, "102": None}  # nobody is accepted by 104 yet
    assert outside(home_assistant_callers=["(555) 222-3333"]) == {
        "101": None, "102": None, "104": (ME,)}
    assert outside(home_assistant_callers=["Any"])["104"] is None
    assert outside(outside_extensions=["102", "104"]) == {"102": None}
    phones = [{**ALL["extensions"][0], "callers": f"{ME}, {OTHER}"}, ALL["extensions"][1]]
    assert outside(extensions=phones) == {"101": (ME, OTHER), "102": None}


def test_only_accepted_callers_are_answered_when_every_extension_has_a_list():
    out = incoming(extension_calling=True, outside_extensions=["104"],
                   home_assistant_callers=[ME]).split("[extension-menu]")[0]
    before, after = out.split("(known),Answer()")
    assert "\"${CALLER}\"=\"+15552223333\"" in before and "Dial(" in before
    assert "Answer" not in before


def test_home_assistant_cannot_call_outside_numbers():
    out = files(**GVSIP, home_assistant_extension="200")
    from_ha = out["extensions.conf"].split("[from-home-assistant]")[1].split("[outbound]")[0]
    assert from_ha.strip() == "include => internal"


@pytest.mark.parametrize(("change", "message"), [
    ({"extensions": [{"number": "101", "password": "short"}]}, "at least 8"),
    ({"extensions": [{"number": "101", "password": "long-enough\n[evil]"}]}, "line breaks"),
    ({"extensions": [{"number": "101", "name": "a;b", "password": "long-enough"}]}, "line breaks"),
    ({"extensions": [{"number": "0", "password": "long-enough"}]}, "2 to 6 digits"),
    ({"extensions": []}, "at least one extension"),
    ({"ring_on_incoming": ["999"]}, "unknown extensions"),
    ({"outside_extensions": ["999"]}, "outside_extensions lists unknown"),
    ({"home_assistant_callers": ["bob"]}, "home_assistant_callers must be"),
    ({"sip_port": 10050}, "inside the RTP range"),
    ({"home_assistant_extension": "101"}, "same number"),
    ({"google_voice_mode": "webrtc"}, "off, web or gvsip"),
    ({**GVSIP, "google_voice_number": "12"}, "phone number"),
    ({**GVSIP, "google_refresh_token": "a b"}, "google_refresh_token"),
    ({**GVSIP, "ring_on_incoming": []}, "ring_on_incoming"),
])
def test_bad_options_are_refused(change, message):
    with pytest.raises(rc.OptionError, match=message):
        rc.parse_options({**BASE, **change})


def test_main_writes_files_and_says_what_it_did(tmp_path, capsys):
    options = tmp_path / "options.json"
    options.write_text(json.dumps(BASE))
    assert rc.main(["render", str(options), str(tmp_path)]) == 0
    assert (tmp_path / "pjsip.conf").stat().st_mode & 0o777 == 0o640
    assert "Only calls between extensions work" in capsys.readouterr().out


def test_main_reports_bad_options(tmp_path, capsys):
    options = tmp_path / "options.json"
    options.write_text(json.dumps({**BASE, "ring_on_incoming": ["999"]}))
    assert rc.main(["render", str(options), str(tmp_path)]) == 1
    assert "Option problem" in capsys.readouterr().err
    assert not (tmp_path / "pjsip.conf").exists()


SIGN_IN_FILE = {"version": 1, "key": "google_voice.sip_sign_in", "data": {
    "username": "AXW-user_name=", "password": "pass+word/1==",
    "domain": "web.c.pbx.voice.sip.google.com", "expires": 1798094544}}


def test_web_mode_waits_for_the_sign_in():
    out = files(google_voice_mode="web")
    assert "google-voice" not in out["pjsip.conf"]
    assert "Congestion" in out["extensions.conf"]


def test_web_mode_with_sign_in():
    opts = rc.parse_options({**BASE, "google_voice_mode": "web"})
    out = rc.render(opts, rc.parse_sign_in(SIGN_IN_FILE))
    pjsip = out["pjsip.conf"]
    assert "outbound_proxy=sip:127.0.0.1:5090\\;transport=tcp\\;lr" in pjsip
    assert "client_uri=sip:AXW-user_name=@web.c.pbx.voice.sip.google.com" in pjsip
    assert "password=pass+word/1==" in pjsip
    assert "webrtc=yes" in pjsip
    assert "Dial(PJSIP/${EXTEN}@google-voice,60)" in out["extensions.conf"]


@pytest.mark.parametrize("change", [
    {"username": "a;b"}, {"password": ""}, {"expires": "soon"}, {"domain": "bad domain"}])
def test_bad_sign_in_is_refused(change):
    with pytest.raises(rc.OptionError):
        rc.parse_sign_in({"data": {**SIGN_IN_FILE["data"], **change}})


def test_main_reads_the_sign_in_file(tmp_path, capsys):
    options = tmp_path / "options.json"
    options.write_text(json.dumps({**BASE, "google_voice_mode": "web"}))
    sign_in = tmp_path / "sign_in.json"
    sign_in.write_text(json.dumps(SIGN_IN_FILE))
    assert rc.main(["render", str(options), str(tmp_path), str(sign_in)]) == 0
    assert "web app trunk" in capsys.readouterr().out
    assert "google-voice" in (tmp_path / "pjsip.conf").read_text()
    sign_in.unlink()
    assert rc.main(["render", str(options), str(tmp_path), str(sign_in)]) == 0
    assert "waiting for the Google Voice integration" in capsys.readouterr().out


def test_asterisk_loads_only_what_it_needs_and_stays_quiet():
    out = files()
    assert "autoload=no" in out["modules.conf"]
    assert "verbose=0" in out["asterisk.conf"]
    # Registrations live here, and only /data outlives the add-on's container.
    assert "[directories]\nastdbdir => /data/asterisk\n" in out["asterisk.conf"]
    for name in ("udptl.conf", "acl.conf", "manager.conf", "cdr.conf", "indications.conf"):
        assert name in out


def test_codecs_default_and_per_extension():
    opts = rc.parse_options({**BASE, "codecs": "g722, ulaw", "extensions": [
        {"number": "101", "password": "secret-101"},
        {"number": "102", "password": "secret-102", "codecs": ["opus", "ulaw", "opus"]}]})
    assert [e.codecs for e in opts.extensions] == [("g722", "ulaw"), ("opus", "ulaw")]
    pjsip = rc.render(opts)["pjsip.conf"]
    assert "allow=g722,ulaw" in pjsip and "allow=opus,ulaw" in pjsip
    assert rc.parse_options(BASE).extensions[0].codecs == rc.DEFAULT_CODECS


def test_unknown_codec_is_refused():
    with pytest.raises(rc.OptionError, match="g729"):
        rc.parse_options({**BASE, "codecs": "opus,g729"})


def test_every_option_has_a_label():
    yaml = pytest.importorskip("yaml")
    folder = Path(__file__).parents[1]
    labels = yaml.safe_load((folder / "translations/en.yaml").read_text())["configuration"]
    config = yaml.safe_load((folder / "config.yaml").read_text())
    assert set(labels) == set(config["schema"])
    # Home Assistant hides an option that is optional and has no value yet.
    for name in ("extension_calling", "call_menu"):
        assert config["schema"][name] == "bool" and config["options"][name] is False
