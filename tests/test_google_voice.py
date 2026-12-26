"""Run the integration inside Home Assistant, with Google's replies faked."""
import re
from unittest.mock import patch

import pytest
import requests
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.google_voice import protolite as pb
from custom_components.google_voice.api import normalize_number
from custom_components.google_voice.auth import clean_oauth_token, normalize_android_id
from custom_components.google_voice.const import API_BASE, DOMAIN, RPC

LIST = f"{API_BASE}{RPC['thread_list']}?alt=proto"
SEND = f"{API_BASE}{RPC['send_sms']}?alt=proto"
EMAIL = "someone@example.com"
SIGN_IN = {"email": EMAIL, "oauth_token": "oauth2_4/one-time"}
SAVED = {"email": EMAIL, "master_token": "aas_et/m", "android_id": "0123456789abcdef"}


def message(timestamp, text):
    return pb.enc_varint(2, timestamp) + pb.enc_str(10, text)


INBOX = (
    pb.enc_msg(1, pb.enc_str(1, "t.old") + pb.enc_varint(2, 1)
               + pb.enc_msg(3, message(100, "old")))
    + pb.enc_msg(1, pb.enc_str(1, "t.new")
                 + pb.enc_msg(3, message(300, "newest")) + pb.enc_msg(3, message(200, "older"))
                 + pb.enc_str(4, "page-token"))
)


@pytest.fixture(autouse=True)
def no_gateway():
    """tests/test_incoming.py fakes the add-on. Here there is none."""
    with patch("custom_components.google_voice.incoming.IncomingCalls.async_run"):
        yield


@pytest.fixture(autouse=True)
def quiet_sign_in_keeper(request):
    """Most tests don't fake the calls the sign-in keeper makes at start."""
    if "keeper" in request.fixturenames:
        yield
        return
    with patch("custom_components.google_voice.sip_sign_in.SignInKeeper.async_start"):
        yield


@pytest.fixture
def keeper():
    return None


@pytest.fixture
def exchange():
    with patch("gpsoauth.exchange_token", return_value={"Token": "aas_et/m"}) as mock:
        yield mock


@pytest.fixture
def mint():
    with patch("gpsoauth.perform_oauth", return_value={"Auth": "bearer"}) as mock:
        yield mock


async def open_step(hass, step):
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert flow["type"] is FlowResultType.MENU
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": step})
    assert flow["step_id"] == step
    return flow["flow_id"]


async def loaded_entry(hass, aioclient_mock):
    aioclient_mock.post(LIST, content=INBOX)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=EMAIL, data=SAVED)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_sign_in(hass, aioclient_mock, exchange, mint):
    aioclient_mock.post(LIST, content=INBOX)
    flow_id = await open_step(hass, "sign_in")
    result = await hass.config_entries.flow.async_configure(flow_id, SIGN_IN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The generated id must be the one used for every later refresh.
    android_id = exchange.call_args.args[2]
    assert result["data"] == {**SAVED, "android_id": android_id}
    assert {call.args[2] for call in mint.call_args_list} == {android_id}
    assert result["result"].state is ConfigEntryState.LOADED


@pytest.fixture
async def browser(hass, hass_client_no_auth):
    """Return a function that opens the Google step, and a browser without a login."""
    await async_setup_component(hass, "http", {})
    hass.config.internal_url = "http://ha.example:8123"

    async def start():
        flow_id = await open_step(hass, "browser")
        result = await hass.config_entries.flow.async_configure(flow_id, {"email": EMAIL})
        assert result["type"] is FlowResultType.EXTERNAL_STEP
        assert result["url"] == (
            "https://accounts.google.com/EmbeddedSetup#google_voice_ha="
            f"http%3A%2F%2Fha.example%3A8123%2Fapi%2Fgoogle_voice%2Fsign_in%2F{flow_id}")
        return flow_id, f"/api/google_voice/sign_in/{flow_id}", await hass_client_no_auth()

    return start


async def test_browser_sign_in(hass, aioclient_mock, exchange, mint, browser):
    aioclient_mock.post(LIST, content=INBOX)
    flow_id, path, client = await browser()
    assert (await client.post(path)).status == 400
    response = await client.post(path, data={"oauth_token": "oauth2_4/one-time"})
    assert response.status == 200
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["master_token"] == "aas_et/m"
    assert exchange.call_args.args[:2] == (EMAIL, "oauth2_4/one-time")
    assert (await client.post(path, data={"oauth_token": "x"})).status == 404


async def test_browser_refused_goes_back_to_google(hass, exchange, browser):
    exchange.return_value = {"Error": "BadAuthentication"}
    flow_id, path, client = await browser()
    await client.post(path, data={"oauth_token": "used"})
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["errors"] == {"base": "exchange_refused"}
    result = await hass.config_entries.flow.async_configure(flow_id, {"email": EMAIL})
    assert result["type"] is FlowResultType.EXTERNAL_STEP


async def test_view_only_serves_waiting_dialog(hass, browser):
    _, _, client = await browser()
    other = await open_step(hass, "sign_in")
    for flow_id in (other, "unknown"):
        response = await client.post(
            f"/api/google_voice/sign_in/{flow_id}", data={"oauth_token": "x"})
        assert response.status == 404


async def test_partial_email_does_not_spend_token(hass, exchange):
    flow_id = await open_step(hass, "sign_in")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**SIGN_IN, "email": "someone"})
    assert result["errors"] == {"base": "invalid_email"}
    exchange.assert_not_called()


async def test_refused_token_shows_code_only(hass, exchange, caplog):
    exchange.return_value = {"Error": "BadAuthentication", "Url": "https://x/?t=private"}
    flow_id = await open_step(hass, "sign_in")
    result = await hass.config_entries.flow.async_configure(flow_id, SIGN_IN)
    assert result["errors"] == {"base": "exchange_refused"}
    assert result["description_placeholders"]["detail"] == "BadAuthentication"
    assert "private" not in caplog.text


async def test_google_unreachable(hass, exchange):
    exchange.side_effect = requests.ConnectionError
    flow_id = await open_step(hass, "sign_in")
    result = await hass.config_entries.flow.async_configure(flow_id, SIGN_IN)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_unreadable_inbox_saves_account(hass, aioclient_mock, exchange, mint):
    aioclient_mock.post(LIST, status=403, text="application &lt;empty&gt; blocked")
    flow_id = await open_step(hass, "sign_in")
    result = await hass.config_entries.flow.async_configure(flow_id, SIGN_IN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "HTTP 403: application <empty> blocked" in entry.reason

    aioclient_mock.clear_requests()
    aioclient_mock.post(LIST, content=INBOX)
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    exchange.assert_called_once()


async def test_voice_scope_refused(hass, exchange, mint):
    mint.return_value = {"Error": "ServiceDisabled"}
    flow_id = await open_step(hass, "sign_in")
    result = await hass.config_entries.flow.async_configure(flow_id, SIGN_IN)
    assert result["errors"] == {"base": "voice_refused"}


async def test_master_token_needs_valid_android_id(hass, aioclient_mock, mint):
    aioclient_mock.post(LIST, content=INBOX)
    flow_id = await open_step(hass, "master_token")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**SAVED, "android_id": "my phone"})
    assert result["errors"] == {"base": "invalid_android_id"}
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**SAVED, "android_id": " 0123456789ABCDEF "})
    assert result["data"] == SAVED


async def test_bearer(hass, aioclient_mock):
    aioclient_mock.post(LIST, content=INBOX)
    flow_id = await open_step(hass, "bearer")
    result = await hass.config_entries.flow.async_configure(flow_id, {"auth_token": "b"})
    assert result["data"] == {"auth_token": "b"}


async def test_requests_name_the_android_app(hass, aioclient_mock, mint):
    await loaded_entry(hass, aioclient_mock)
    headers = aioclient_mock.mock_calls[0][3]
    assert headers["X-Android-Package"] == "com.google.android.apps.googlevoice"
    assert headers["X-Android-Cert"] == "24BB24C05E47E0AEFA68A58A766179D9B613A600"


async def test_sensors(hass, aioclient_mock, mint):
    await loaded_entry(hass, aioclient_mock)
    assert hass.states.get("sensor.google_voice_unread").state == "1"
    latest = hass.states.get("sensor.google_voice_latest")
    assert latest.state == "newest"
    assert latest.attributes["thread_id"] == "t.new"
    assert latest.attributes["message_event"] == "google_voice_message_received"


def sms(message_id, timestamp, text, sender="+14155550100", kind=10, coarse=5):
    return pb.enc_msg(3, (
        pb.enc_str(1, message_id) + message(timestamp, text)
        + pb.enc_msg(4, pb.enc_str(1, "Name") + pb.enc_str(2, sender))
        + pb.enc_varint(5, kind) + pb.enc_varint(13, coarse)))


def thread(thread_id, *messages):
    return pb.enc_msg(1, pb.enc_str(1, thread_id) + b"".join(messages))


ONE, TWO = "t.+14155550100", "t.+14155550101"
HISTORY = sms("m1", 1000, "hello")


@pytest.fixture
async def texts(hass, aioclient_mock, mint):
    """Start with one old text; return a function that polls a new inbox."""
    events = async_capture_events(hass, "google_voice_message_received")
    aioclient_mock.post(LIST, content=thread(ONE, HISTORY))
    entry = MockConfigEntry(domain=DOMAIN, unique_id=EMAIL, data=SAVED)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    async def poll(*threads, status=200):
        events.clear()
        aioclient_mock.clear_requests()
        aioclient_mock.post(LIST, content=b"".join(threads), status=status)
        await hass.data[DOMAIN][entry.entry_id].async_refresh()
        await hass.async_block_till_done()
        return [event.data["text"] for event in events]

    poll.events, poll.entry = events, entry
    return poll


async def test_history_is_not_reported(hass, texts):
    assert texts.events == []
    assert await texts(thread(ONE, HISTORY)) == []
    await hass.config_entries.async_reload(texts.entry.entry_id)
    await hass.async_block_till_done()
    assert texts.events == []


async def test_new_text_is_reported_once(texts):
    inbox = thread(ONE, sms("m2", 2000, "lights?"), HISTORY)
    assert await texts(inbox) == ["lights?"]
    assert texts.events[0].data == {
        "entry_id": texts.entry.entry_id, "message_id": "m2", "thread_id": ONE,
        "sender": "+14155550100", "text": "lights?", "timestamp": 2000, "read": False}
    assert await texts(inbox) == []


async def test_texts_within_one_poll_are_all_reported_in_order(texts):
    assert await texts(
        thread(ONE, sms("m4", 4000, "third"), sms("m2", 2000, "first"), HISTORY),
        thread(TWO, sms("m3", 3000, "second", "+14155550101")),
    ) == ["first", "second", "third"]


async def test_repeated_text_is_reported_again(texts):
    first = sms("m2", 2000, "status")
    assert await texts(thread(ONE, first, HISTORY)) == ["status"]
    assert await texts(thread(ONE, sms("m3", 3000, "status"), first, HISTORY)) == ["status"]


async def test_sent_texts_and_calls_are_not_reported(texts):
    assert await texts(thread(
        ONE, sms("m2", 2000, "mine", kind=11, coarse=6),
        sms("m3", 3000, "missed call", kind=0, coarse=0), HISTORY)) == []


async def test_old_conversation_that_resurfaces_is_not_reported(texts):
    assert await texts(thread(TWO, sms("m0", 500, "last year"))) == []


async def test_text_is_reported_after_a_failed_poll(texts):
    assert await texts(status=500) == []
    assert await texts(thread(ONE, sms("m2", 2000, "still here"), HISTORY)) == ["still here"]


async def test_first_text_to_an_empty_inbox(hass, aioclient_mock, mint):
    events = async_capture_events(hass, "google_voice_message_received")
    aioclient_mock.post(LIST, content=b"")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=EMAIL, data=SAVED)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()
    aioclient_mock.post(LIST, content=thread(ONE, HISTORY))
    await hass.data[DOMAIN][entry.entry_id].async_refresh()
    assert [event.data["text"] for event in events] == ["hello"]


async def test_unreadable_sender_does_not_hide_the_text(texts):
    odd = pb.enc_msg(3, (
        pb.enc_varint(1, 7) + message(2000, "hi") + pb.enc_varint(4, 7)
        + pb.enc_varint(5, 10)))
    assert await texts(thread(ONE, odd, HISTORY)) == ["hi"]
    assert texts.events[0].data["sender"] == ""


async def test_group_picture_names_its_sender(texts):
    picture = pb.enc_msg(3, (
        pb.enc_str(1, "m2") + message(2000, "MMS Received") + pb.enc_varint(5, 10)
        + pb.enc_msg(15, pb.enc_str(1, "look") + pb.enc_str(5, "+14155550102"))))
    assert await texts(thread("g.Group Message.x", picture)) == ["look"]
    assert texts.events[0].data["sender"] == "+14155550102"


async def test_send(hass, aioclient_mock, mint):
    await loaded_entry(hass, aioclient_mock)
    aioclient_mock.post(SEND, content=b"")
    await hass.services.async_call(
        "notify", DOMAIN, {"message": "hi", "target": [4155550100]}, blocking=True)
    sent = {n: v for n, _, v in pb.iter_fields(aioclient_mock.mock_calls[-1][2])}
    assert (sent[5], sent.get(6), sent[7]) == (b"hi", None, b"+14155550100")
    assert set(sent) == {5, 7, 9}
    assert isinstance(sent[9], int)
    await hass.services.async_call(
        DOMAIN, "send_sms", {"message": "yo", "thread_id": "t.new"}, blocking=True)
    sent = {n: v for n, _, v in pb.iter_fields(aioclient_mock.mock_calls[-1][2])}
    assert (sent[5], sent[6], sent.get(7)) == (b"yo", b"t.new", None)


async def test_send_failure_and_unloaded(hass, aioclient_mock, mint):
    entry = await loaded_entry(hass, aioclient_mock)
    aioclient_mock.post(SEND, status=500)
    call = (DOMAIN, "send_sms", {"message": "hi", "recipient": "+14155550100"})
    with pytest.raises(HomeAssistantError, match="HTTP 500"):
        await hass.services.async_call(*call, blocking=True)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="not signed in"):
        await hass.services.async_call(*call, blocking=True)


async def test_rejected_bearer_is_renewed_then_reauth(hass, aioclient_mock, mint, exchange):
    aioclient_mock.post(LIST, status=401)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=EMAIL, data=SAVED)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert mint.call_count == 2
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flow = hass.config_entries.flow.async_progress()[0]
    assert flow["context"]["source"] == SOURCE_REAUTH

    aioclient_mock.clear_requests()
    aioclient_mock.post(LIST, content=INBOX)
    exchange.return_value = {"Token": "aas_et/new"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "sign_in"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], SIGN_IN)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["master_token"] == "aas_et/new"
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_without_entry(hass):
    assert await async_setup_component(hass, DOMAIN, {})


@pytest.mark.parametrize("value", [
    "+14155550100", "14155550100", "4155550100", "(415) 555-0100", "+1 415-555-0100"])
def test_normalize_number(value):
    assert normalize_number(value) == "+14155550100"


def test_normalize_other_numbers():
    assert normalize_number("+442079460000") == "+442079460000"
    assert normalize_number("72727") == "72727"
    for value in ("", "Sam", "555-0100"):
        with pytest.raises(ValueError):
            normalize_number(value)


def test_cleaning():
    assert clean_oauth_token(' oauth_token="oauth2_4%2Fabc"; ') == "oauth2_4/abc"
    assert normalize_android_id("0xABC") == "0000000000000abc"
    assert normalize_android_id("") is None


SIP_INFO = f"{API_BASE}{RPC['sip_register_info']}?alt=proto"
ACCOUNT = f"{API_BASE}{RPC['account_get']}?alt=proto"


DEVICE_ID = "web-device-0123456789abcd"
ACCOUNT_REPLY = pb.enc_msg(1, (
    pb.enc_str(1, "+15552349609")
    + pb.enc_msg(3, pb.enc_msg(5, pb.enc_str(1, DEVICE_ID) + pb.enc_varint(2, 3)
                               + pb.enc_str(3, "Chrome") + pb.enc_varint(6, 2)
                               + pb.enc_varint(7, 2))
                 + pb.enc_msg(6, pb.enc_varint(1, 2)))
    + pb.enc_msg(4, pb.enc_msg(4, pb.enc_varint(1, 1) + pb.enc_varint(10, 1)))
    + pb.enc_msg(13, pb.enc_str(1, "v" * 16))
))
SIP_REPLY = (
    pb.enc_str(1, "wss://web.voice.telephony.goog/websocket")
    + pb.enc_str(2, "ya29.a0AfH6SM" + "x" * 80)
    + pb.enc_msg(3, pb.enc_str(1, "sip:+15552345678@voice.telephony.goog")
                 + pb.enc_varint(2, 3600))
    + pb.enc_str(4, "+15552345678")
)


def reply_to(accepted: bytes, content: bytes):
    async def side_effect(method, url, data):
        if data == accepted:
            return AiohttpClientMockResponse(method, url, response=content)
        return AiohttpClientMockResponse(
            method, url, status=400,
            text='voice_error: {"error_code":"INVALID_ARGUMENT"}')
    return side_effect


async def test_probe_calling_finds_the_request_google_accepts(hass, aioclient_mock, mint):
    await loaded_entry(hass, aioclient_mock)
    aioclient_mock.post(ACCOUNT, side_effect=reply_to(pb.enc_varint(2, 1), ACCOUNT_REPLY))
    accepted = pb.enc_varint(1, 3) + pb.enc_str(2, DEVICE_ID)
    aioclient_mock.post(SIP_INFO, side_effect=reply_to(accepted, SIP_REPLY))
    result = await hass.services.async_call(
        DOMAIN, "probe_calling", {}, blocking=True, return_response=True)

    assert result["calling"] == {
        "linked_voip_devices": [{
            "id_ends": "…abcd", "client_type": "web", "name": "Chrome",
            "inbound_calls": "enabled", "outbound_calls": "enabled"}],
        "prefer_voip": "enabled",
        "supported_actions": {"click_to_call": True, "arbitrary_number_dialing": "supported"},
    }
    attempts = result["sip_register_info"]
    assert [a["request"] for a in attempts] == [
        "empty", "client type web", "flag like account/get", "web device 1 as field 1",
        "client type web and web device 1"]
    assert attempts[0]["error"] == 'HTTP 400: voice_error: {"error_code":"INVALID_ARGUMENT"}'
    found = attempts[-1]
    assert found["addresses"] == [
        "wss://web.voice.telephony.goog/websocket", "sip:+…5678@voice.telephony.goog"]
    assert found["fields"][1]["value"] == "<hidden, 93 characters>"
    assert found["fields"][3]["value"] == "…5678"
    text = repr(result)
    assert "x" * 40 not in text and "2345678" not in text and DEVICE_ID not in text
    assert "note" not in result


async def test_probe_calling_without_a_web_device(hass, aioclient_mock, mint):
    await loaded_entry(hass, aioclient_mock)
    aioclient_mock.post(ACCOUNT, status=400, text="Request contains an invalid argument.")
    aioclient_mock.post(SIP_INFO, status=400, text="bad")
    result = await hass.services.async_call(
        DOMAIN, "probe_calling", {}, blocking=True, return_response=True)
    assert "invalid argument" in result["calling"]["error"]
    assert len(result["sip_register_info"]) == 3
    assert "voice.google.com" in result["note"]


async def test_probe_calling_needs_sign_in(hass):
    assert await async_setup_component(hass, DOMAIN, {})
    with pytest.raises(HomeAssistantError, match="not signed in"):
        await hass.services.async_call(
            DOMAIN, "probe_calling", {}, blocking=True, return_response=True)


async def test_call_raw_refuses_writes():
    from custom_components.google_voice.api import GoogleVoiceClient
    with pytest.raises(ValueError):
        await GoogleVoiceClient(None, None).call_raw("send_sms")


SIGN_IN_REPLY = (
    pb.enc_msg(1, pb.enc_varint(1, 1798094544) + pb.enc_varint(2, 999774000))
    + pb.enc_msg(4, pb.enc_str(1, "u" * 55 + "=") + pb.enc_str(2, "p" * 24))
)


def sign_in_side_effect(seen):
    async def side_effect(method, url, data):
        fields = {n: v for n, _, v in pb.iter_fields(data)}
        seen.append(fields)
        if fields.get(1) == 3 and len(fields.get(2, b"")) == 12:
            return AiohttpClientMockResponse(method, url, response=SIGN_IN_REPLY)
        return AiohttpClientMockResponse(method, url, status=400, text="INVALID_ARGUMENT")
    return side_effect


async def test_sign_in_for_calls_is_saved_for_the_gateway(
        hass, aioclient_mock, mint, hass_storage, keeper):
    seen = []
    aioclient_mock.post(SIP_INFO, side_effect=sign_in_side_effect(seen))
    await loaded_entry(hass, aioclient_mock)
    await hass.async_block_till_done()
    saved = hass_storage["google_voice.sip_sign_in"]["data"]
    device_id = seen[0][2].decode()
    assert saved == {"username": "u" * 55 + "=", "password": "p" * 24,
                     "domain": "web.c.pbx.voice.sip.google.com", "expires": 1798094544,
                     "device_id": device_id, "instance_id": saved["instance_id"]}
    assert re.fullmatch(r"[A-Za-z0-9]{12}", device_id)
    assert re.fullmatch(r"[0-9A-F-]{36}", saved["instance_id"])

    from custom_components.google_voice.sip_sign_in import SignInKeeper
    entry_keeper = SignInKeeper(hass, next(iter(hass.data[DOMAIN].values())).client)
    # Still valid for more than a day: no new request.
    with patch("time.time", return_value=1798094544 - 2 * 86400):
        assert (await entry_keeper.async_refresh()).username == "u" * 55 + "="
    assert len(seen) == 1
    # Less than a day left: renewed with the same device id and instance.
    instance = saved["instance_id"]
    with patch("time.time", return_value=1798094544 - 3600):
        await entry_keeper.async_refresh()
    assert len(seen) == 2 and seen[1][2].decode() == device_id
    assert hass_storage["google_voice.sip_sign_in"]["data"]["instance_id"] == instance


async def test_refused_sign_in_saves_nothing(hass, aioclient_mock, mint, hass_storage, keeper):
    aioclient_mock.post(SIP_INFO, status=400, text="INVALID_ARGUMENT")
    await loaded_entry(hass, aioclient_mock)
    await hass.async_block_till_done()
    assert "google_voice.sip_sign_in" not in hass_storage
