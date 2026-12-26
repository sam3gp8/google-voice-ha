"""google_voice.place_call: call a number and speak a message.

Home Assistant turns the message into audio, and the SIP gateway add-on on the
same machine places the call through Asterisk and plays it. The add-on accepts
only requests with a key that this module makes up once and keeps in
Home Assistant's private storage (.storage/google_voice.call_gateway), where
the add-on reads it. The add-on also decides which numbers may be called.
"""
from __future__ import annotations

import asyncio
import secrets

import aiohttp
import voluptuous as vol
from homeassistant.components import tts
from homeassistant.core import (
    HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .api import normalize_number
from .const import DOMAIN

EVENT_CALL_ENDED = f"{DOMAIN}_call_ended"
# CALL_API_PORT in the add-on's render_config.py. Only this machine can reach it.
GATEWAY = "http://127.0.0.1:5091"
GATEWAY_URL = f"{GATEWAY}/call"
STORAGE_KEY = f"{DOMAIN}.call_gateway"
STORAGE_VERSION = 1
_KEY_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_gateway_key_lock")
# The add-on ends a call itself well before this: 45 seconds of ringing, 40 for
# the greeting and 120 for the message.
_TIMEOUT = aiohttp.ClientTimeout(total=300, connect=10)

_AUDIO = {
    tts.ATTR_PREFERRED_FORMAT: "wav",
    tts.ATTR_PREFERRED_SAMPLE_RATE: 16000,
    tts.ATTR_PREFERRED_SAMPLE_CHANNELS: 1,
    tts.ATTR_PREFERRED_SAMPLE_BYTES: 2,
}

_SCHEMA = vol.Schema({
    vol.Required("number"): cv.string,
    vol.Required("message"): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
    vol.Optional("tts_entity"): cv.entity_id,
    vol.Optional("language"): cv.string,
    vol.Optional("voice"): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
})


@callback
def async_register(hass: HomeAssistant) -> None:
    async def _place_call(call: ServiceCall) -> ServiceResponse:
        try:
            number = normalize_number(call.data["number"])
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        audio = await _speak(hass, call.data["message"], call.data.get("tts_entity"),
                             call.data.get("language"), call.data.get("voice"))
        result = await _ask_gateway(hass, number, audio, await async_gateway_key(hass))
        hass.bus.async_fire(EVENT_CALL_ENDED, result, context=call.context)
        return result

    hass.services.async_register(DOMAIN, "place_call", _place_call, schema=_SCHEMA,
                                 supports_response=SupportsResponse.OPTIONAL)


async def async_gateway_key(hass: HomeAssistant) -> str:
    """Return the key the add-on expects, made up at the first use."""
    async with hass.data.setdefault(_KEY_LOCK, asyncio.Lock()):
        store: Store[dict] = Store(hass, STORAGE_VERSION, STORAGE_KEY, private=True)
        saved = await store.async_load()
        if saved and saved.get("key"):
            return saved["key"]
        key = secrets.token_urlsafe(32)
        await store.async_save({"key": key})
        return key


async def _speak(hass: HomeAssistant, message: str, engine: str | None,
                 language: str | None, voice: str | None) -> bytes:
    if tts.DOMAIN not in hass.config.components:
        raise ServiceValidationError("Text-to-speech is not set up in Home Assistant")
    if (engine := tts.async_resolve_engine(hass, engine)) is None:
        raise ServiceValidationError(
            "Home Assistant has no such text-to-speech voice. Add one, or check tts_entity")
    options = dict(_AUDIO)
    if voice:
        language = _voice_language(hass, engine, language, voice)
        options[tts.ATTR_VOICE] = voice
    source = tts.generate_media_source_id(
        hass, message, engine=engine, language=language, options=options)
    extension, audio = await tts.async_get_media_source_audio(hass, source)
    if extension != "wav" or not audio:
        raise HomeAssistantError(f"{engine} gave no audio that can be played in a call")
    return audio


def _voice_language(hass: HomeAssistant, engine: str, language: str | None,
                    voice: str) -> str | None:
    """Return the language to speak in with voice, or refuse a voice the engine lacks.

    Without a language, a voice of another language than the engine's default
    picks its own. An engine that does not list its voices gets it unchecked.
    """
    instance = tts.get_engine_instance(hass, engine)
    if tts.ATTR_VOICE not in (instance.supported_options or []):
        raise ServiceValidationError(f"{engine} does not let you choose a voice")
    languages = [language] if language else list(dict.fromkeys(
        [instance.default_language, *instance.supported_languages]))
    voices = {name: [v.voice_id for v in instance.async_get_supported_voices(name) or []]
              for name in languages}
    for name, ids in voices.items():
        if voice in ids:
            return name
    if any(voices.values()):
        raise ServiceValidationError(
            f"{engine} has no voice {voice}" + (f" for {language}" if language else ""))
    return language


async def _ask_gateway(hass: HomeAssistant, number: str, audio: bytes, key: str) -> dict:
    try:
        async with async_get_clientsession(hass).post(
                GATEWAY_URL, params={"number": number}, data=audio,
                headers={"Authorization": f"Bearer {key}"}, timeout=_TIMEOUT) as response:
            result = await response.json()
    except aiohttp.ClientConnectorError as err:
        raise HomeAssistantError(
            "The Google Voice SIP gateway add-on is not running, or is older than 0.4.0") from err
    except TimeoutError as err:
        raise HomeAssistantError("The SIP gateway did not say how the call went") from err
    except (aiohttp.ClientError, ValueError) as err:
        raise HomeAssistantError(f"The SIP gateway gave no usable answer: {err}") from err
    if response.status == 200:
        return result
    error = result.get("error", f"error {response.status}")
    if response.status in (400, 403):
        raise ServiceValidationError(error)
    raise HomeAssistantError(f"The SIP gateway did not place the call: {error}")
