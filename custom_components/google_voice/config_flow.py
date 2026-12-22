"""Config flow: one short form per way of signing in."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector, TextSelectorConfig, TextSelectorType,
)

from .api import AuthRejected, GoogleVoiceClient, GoogleVoiceError
from .auth import (
    AuthError, TokenProvider, clean_oauth_token, exchange_oauth_token,
    generate_android_id, normalize_android_id,
)
from .const import (
    CONF_ANDROID_ID, CONF_AUTH_TOKEN, CONF_EMAIL, CONF_MASTER_TOKEN,
    CONF_OAUTH_TOKEN, DOMAIN, EMBEDDED_SETUP_URL,
)

_EMAIL = TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL))
_SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

_SIGN_IN_SCHEMA = vol.Schema({
    vol.Required(CONF_EMAIL): _EMAIL,
    vol.Required(CONF_OAUTH_TOKEN): _SECRET,
})
_MASTER_SCHEMA = vol.Schema({
    vol.Required(CONF_EMAIL): _EMAIL,
    vol.Required(CONF_MASTER_TOKEN): _SECRET,
    vol.Required(CONF_ANDROID_ID): TextSelector(),
})
_BEARER_SCHEMA = vol.Schema({vol.Required(CONF_AUTH_TOKEN): _SECRET})


class GoogleVoiceConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._detail = ""
        # The sign-in token works once. Keep what it bought, so that a later
        # failure in the same dialog can be retried without a new token.
        self._exchanged: tuple[str, str] | None = None
        self._credentials: dict[str, str] = {}

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user", menu_options=["sign_in", "master_token", "bearer"])

    async def async_step_sign_in(self, user_input=None) -> ConfigFlowResult:
        return await self._async_sign_in("sign_in", user_input)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None) -> ConfigFlowResult:
        return await self._async_sign_in("reauth_confirm", user_input)

    async def _async_sign_in(self, step_id: str, user_input) -> ConfigFlowResult:
        error = None
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip().lower()
            token = clean_oauth_token(user_input[CONF_OAUTH_TOKEN])
            if "@" not in email:
                error = "invalid_email"
            else:
                error = await self._async_exchange(email, token)
            if not error:
                error = await self._async_check(self._credentials)
            if not error:
                return await self._async_finish(self._credentials)
        elif self.source == SOURCE_REAUTH:
            user_input = {CONF_EMAIL: self._get_reauth_entry().data.get(CONF_EMAIL, "")}
        return self._show(step_id, _SIGN_IN_SCHEMA, user_input, error)

    async def async_step_master_token(self, user_input=None) -> ConfigFlowResult:
        error = None
        if user_input is not None:
            data = {
                CONF_EMAIL: user_input[CONF_EMAIL].strip().lower(),
                CONF_MASTER_TOKEN: user_input[CONF_MASTER_TOKEN].strip(),
                CONF_ANDROID_ID: normalize_android_id(user_input[CONF_ANDROID_ID]),
            }
            if "@" not in data[CONF_EMAIL]:
                error = "invalid_email"
            elif data[CONF_ANDROID_ID] is None:
                error = "invalid_android_id"
            else:
                error = await self._async_check(data)
            if not error:
                return await self._async_finish(data)
        return self._show("master_token", _MASTER_SCHEMA, user_input, error)

    async def async_step_bearer(self, user_input=None) -> ConfigFlowResult:
        error = None
        if user_input is not None:
            data = {CONF_AUTH_TOKEN: user_input[CONF_AUTH_TOKEN].strip()}
            error = await self._async_check(data)
            if not error:
                return await self._async_finish(data)
        return self._show("bearer", _BEARER_SCHEMA, user_input, error)

    def _show(self, step_id, schema, values, error) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors={"base": error} if error else {},
            description_placeholders={
                "signin_url": EMBEDDED_SETUP_URL, "detail": self._detail},
        )

    async def _async_exchange(self, email: str, token: str) -> str | None:
        """Fill self._credentials from the one-time token, or return an error key."""
        if self._exchanged == (email, token):
            return None
        android_id = generate_android_id()
        try:
            master = await self.hass.async_add_executor_job(
                exchange_oauth_token, email, token, android_id)
        except AuthError as err:
            self._detail = str(err)
            return "exchange_refused"
        except GoogleVoiceError as err:
            self._detail = str(err)
            return "cannot_connect"
        self._exchanged = (email, token)
        self._credentials = {
            CONF_EMAIL: email,
            CONF_MASTER_TOKEN: master,
            CONF_ANDROID_ID: android_id,
        }
        return None

    async def _async_check(self, data: Mapping[str, str]) -> str | None:
        """Read the inbox with these credentials, or return an error key."""
        tokens = TokenProvider(
            self.hass,
            email=data.get(CONF_EMAIL),
            master_token=data.get(CONF_MASTER_TOKEN),
            android_id=data.get(CONF_ANDROID_ID),
            static_token=data.get(CONF_AUTH_TOKEN),
        )
        client = GoogleVoiceClient(async_get_clientsession(self.hass), tokens)
        try:
            await client.list_threads()
        except (AuthError, AuthRejected) as err:
            self._detail = str(err)
            return "voice_refused"
        except GoogleVoiceError as err:
            self._detail = str(err)
            return "cannot_connect"
        return None

    async def _async_finish(self, data: dict[str, str]) -> ConfigFlowResult:
        email = data.get(CONF_EMAIL)
        await self.async_set_unique_id(email or DOMAIN)
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            # A test entry made from a bearer token has no account to compare.
            if entry.data.get(CONF_EMAIL):
                self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                entry, unique_id=email, title=email, data=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=email or "Google Voice", data=data)
