"""Config flow. User signs in once and pastes the resulting one-time token;
the integration does the full gpsoauth exchange and stores only long-lived creds.
"""
from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import GoogleVoiceClient, GoogleVoiceError
from .auth import (
    AuthError, TokenProvider, exchange_oauth_token, generate_android_id,
)
from .const import (
    CONF_ANDROID_ID, CONF_AUTH_TOKEN, CONF_EMAIL, CONF_MASTER_TOKEN,
    CONF_OAUTH_TOKEN, DOMAIN, EMBEDDED_SETUP_URL,
)


class GoogleVoiceConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _detail: str = ""

    async def async_step_user(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            data, err = await self._build_entry(user_input)
            if err:
                errors["base"] = err
            else:
                await self.async_set_unique_id(data.get(CONF_EMAIL) or "google_voice")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=data.get(CONF_EMAIL) or "Google Voice", data=data)

        schema = vol.Schema({
            vol.Optional(CONF_EMAIL): str,
            vol.Optional(CONF_OAUTH_TOKEN): str,
            vol.Optional(CONF_MASTER_TOKEN): str,   # reusable creds (mint_bearer.py)
            vol.Optional(CONF_ANDROID_ID): str,
            vol.Optional(CONF_AUTH_TOKEN): str,     # testing-only bearer
        })
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "signin_url": EMBEDDED_SETUP_URL,
                "detail": self._detail,
            },
        )

    async def _build_entry(self, user_input) -> tuple[dict, str | None]:
        """Return (entry_data, error_key)."""
        session = async_get_clientsession(self.hass)

        # Testing shortcut: a pasted bearer, no exchange.
        if user_input.get(CONF_AUTH_TOKEN):
            data = {CONF_AUTH_TOKEN: user_input[CONF_AUTH_TOKEN]}
            tokens = TokenProvider(self.hass, static_token=data[CONF_AUTH_TOKEN])
            return await self._smoke(session, tokens, data)

        email = user_input.get(CONF_EMAIL)

        # Preferred path: reusable master token + android_id (from mint_bearer.py).
        if user_input.get(CONF_MASTER_TOKEN):
            data = {
                CONF_EMAIL: email,
                CONF_MASTER_TOKEN: user_input[CONF_MASTER_TOKEN],
                CONF_ANDROID_ID: user_input.get(CONF_ANDROID_ID) or generate_android_id(),
            }
            tokens = TokenProvider(
                self.hass, email=email,
                master_token=data[CONF_MASTER_TOKEN],
                android_id=data[CONF_ANDROID_ID])
            return await self._smoke(session, tokens, data)

        oauth_token = user_input.get(CONF_OAUTH_TOKEN)
        if not (email and oauth_token):
            return {}, "need_signin"

        android_id = generate_android_id()
        try:
            master = await self.hass.async_add_executor_job(
                exchange_oauth_token, email, oauth_token, android_id)
        except AuthError as exc:
            self._detail = f"Google said: {exc}"
            return {}, "auth"

        data = {
            CONF_EMAIL: email,
            CONF_MASTER_TOKEN: master,
            CONF_ANDROID_ID: android_id,
        }
        tokens = TokenProvider(
            self.hass, email=email, master_token=master, android_id=android_id)
        return await self._smoke(session, tokens, data)

    async def _smoke(self, session, tokens, data) -> tuple[dict, str | None]:
        client = GoogleVoiceClient(session, tokens)
        try:
            await client.list_threads()
        except AuthError as exc:
            self._detail = f"Google said: {exc}"
            return {}, "auth"
        except GoogleVoiceError as exc:
            self._detail = str(exc)[:200]
            return {}, "cannot_connect"
        return data, None
