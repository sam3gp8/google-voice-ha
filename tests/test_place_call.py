"""google_voice.place_call, with the SIP gateway add-on faked."""
import io
import wave
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.components import tts
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.google_voice.const import DOMAIN
from custom_components.google_voice.place_call import GATEWAY_URL, STORAGE_KEY

NUMBER = "+15552345678"
URL = f"{GATEWAY_URL}?number=%2B15552345678"
RESULT = {"call_id": "ab12", "number": NUMBER, "status": "completed", "answered": True,
          "duration": 7.5, "reason": "The whole message was played"}


class Voice(tts.TextToSpeechEntity):
    """Speaks a second of silence in a format phones don't use."""

    _attr_name = "Test"
    _attr_default_language = "en"
    _attr_supported_languages = ["en", "de"]
    _attr_supported_options = [tts.ATTR_VOICE]
    voices = {"en": ["ryan", "amy"], "de": ["thorsten"]}

    def __init__(self):
        self.said = []

    def async_get_supported_voices(self, language):
        return [tts.Voice(v, v.title()) for v in self.voices.get(language, [])] or None

    def get_tts_audio(self, message, language, options):
        self.said.append((message, language))
        self.spoke_as = options.get(tts.ATTR_VOICE)
        out = io.BytesIO()
        with wave.open(out, "wb") as f:
            f.setnchannels(2)
            f.setsampwidth(2)
            f.setframerate(22050)
            f.writeframes(bytes(4 * 22050))
        return "wav", out.getvalue()


@pytest.fixture
async def voice(hass, tmp_path):
    # Its own cache, or a message said in an earlier run would not be said again.
    with patch("homeassistant.components.tts._init_tts_cache_dir", return_value=str(tmp_path)):
        await async_setup_component(hass, "tts", {})
    entity = Voice()
    await hass.data[tts.DATA_COMPONENT].async_add_entities([entity])
    await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    return entity


async def call(hass, **data):
    return await hass.services.async_call(
        DOMAIN, "place_call", {"number": NUMBER, "message": "The door is open", **data},
        blocking=True, return_response=True)


async def test_call(hass, aioclient_mock, voice, hass_storage):
    aioclient_mock.post(URL, json=RESULT)
    ended = async_capture_events(hass, "google_voice_call_ended")
    assert await call(hass, number="(555) 234-5678") == RESULT
    assert [e.data for e in ended] == [RESULT]
    assert voice.said == [("The door is open", "en")]
    _, url, audio, headers = aioclient_mock.mock_calls[0]
    assert url.query["number"] == NUMBER
    with wave.open(io.BytesIO(audio)) as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (16000, 1, 2)
        assert len(f.readframes(20000)) == pytest.approx(32000, abs=400)
    key = hass_storage[STORAGE_KEY]["data"]["key"]
    assert len(key) >= 32 and headers["Authorization"] == f"Bearer {key}"

    # The key is made up once, and the voice can be chosen.
    await call(hass, tts_entity=voice.entity_id, language="de")
    assert aioclient_mock.mock_calls[1][3] == headers
    assert voice.said[-1][1] == "de"


async def test_voice(hass, aioclient_mock, voice):
    aioclient_mock.post(URL, json=RESULT)
    await call(hass)
    assert voice.spoke_as is None  # the engine's own default
    await call(hass, voice="amy")
    assert (voice.spoke_as, voice.said[-1][1]) == ("amy", "en")
    await call(hass, voice="ryan", language="en")
    assert voice.spoke_as == "ryan"
    await call(hass, voice="thorsten")  # brings its own language
    assert (voice.spoke_as, voice.said[-1][1]) == ("thorsten", "de")
    voice.voices = {}  # an engine that doesn't list them
    await call(hass, voice="custom")
    assert voice.spoke_as == "custom"


async def test_missing_voice_places_no_call(hass, aioclient_mock, voice):
    with pytest.raises(ServiceValidationError, match="tts.test has no voice bob"):
        await call(hass, voice="bob")
    with pytest.raises(ServiceValidationError, match="no voice ryan for de"):
        await call(hass, voice="ryan", language="de")
    voice._attr_supported_options = []
    with pytest.raises(ServiceValidationError, match="does not let you choose"):
        await call(hass, voice="ryan")
    assert not aioclient_mock.mock_calls


async def test_unanswered_call_is_a_result_not_an_error(hass, aioclient_mock, voice):
    aioclient_mock.post(URL, json={**RESULT, "status": "no_answer", "answered": False})
    assert (await call(hass))["status"] == "no_answer"
    await hass.services.async_call(  # without asking for the result
        DOMAIN, "place_call", {"number": NUMBER, "message": "x"}, blocking=True)


@pytest.mark.parametrize(("status", "error"), [
    (403, ServiceValidationError), (400, ServiceValidationError),
    (401, HomeAssistantError), (409, HomeAssistantError), (502, HomeAssistantError)])
async def test_gateway_reasons_are_shown(hass, aioclient_mock, voice, status, error):
    aioclient_mock.post(URL, status=status, json={"error": "because of this"})
    ended = async_capture_events(hass, "google_voice_call_ended")
    with pytest.raises(error, match="because of this"):
        await call(hass)
    assert not ended


async def test_gateway_not_running(hass, aioclient_mock, voice):
    aioclient_mock.post(URL, exc=aiohttp.ClientConnectorError(None, OSError()))
    with pytest.raises(HomeAssistantError, match="add-on is not running"):
        await call(hass)


async def test_bad_input_never_reaches_the_gateway(hass, aioclient_mock, voice):
    with pytest.raises(ServiceValidationError, match="not a phone number"):
        await call(hass, number="bob")
    with pytest.raises(ServiceValidationError, match="no such text-to-speech"):
        await call(hass, tts_entity="tts.missing")
    with pytest.raises(Exception, match="length of value"):
        await call(hass, message="  ")
    with pytest.raises(Exception, match="caller_id"):
        await call(hass, caller_id="+15550000000")
    assert not aioclient_mock.mock_calls


async def test_no_text_to_speech(hass, aioclient_mock):
    await async_setup_component(hass, DOMAIN, {})
    with pytest.raises(ServiceValidationError, match="not set up"):
        await call(hass)
