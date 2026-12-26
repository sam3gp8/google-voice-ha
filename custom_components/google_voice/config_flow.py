"""Config flow: one short form per way of signing in."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import voluptuous as vol
from homeassistant.components import http
from homeassistant.config_entries import (
    SOURCE_REAUTH, ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import HEADER_FRONTEND_BASE
from homeassistant.helpers.network import get_url
from homeassistant.helpers.selector import (
    TextSelector, TextSelectorConfig, TextSelectorType,
)

from .api import AuthRejected, GoogleVoiceClient, GoogleVoiceError
from .auth import (
    AuthError, TokenProvider, clean_oauth_token, exchange_oauth_token,
    generate_android_id, normalize_android_id,
)
from .const import (
    CONF_ANDROID_ID, CONF_AUTH_TOKEN, CONF_CALLER_NAMES, CONF_EMAIL,
    CONF_MASTER_TOKEN, CONF_OAUTH_TOKEN, DOMAIN, EMBEDDED_SETUP_URL, EXTENSION_FRAGMENT,
    EXTENSION_HELP_URL,
)
from .incoming import parse_caller_name
from .sign_in_view import async_register_view, callback_path

_EMAIL = TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL))
_SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

# The labels are given here and not as translations. The frontend keeps the
# translations of the version it loaded first, which left the menu blank after
# an update until the page was refreshed.
_BROWSER_LABEL = "Sign in with Google, using the browser extension"
_PASTE_LABEL = "Sign in with Google, copying the cookie myself"
_SIGN_IN_OPTIONS = {"browser": _BROWSER_LABEL, "sign_in": _PASTE_LABEL}

_BROWSER_SCHEMA = vol.Schema({vol.Required(CONF_EMAIL): _EMAIL})
_SIGN_IN_SCHEMA = vol.Schema({
    vol.Required(CONF_EMAIL): _EMAIL,
    vol.Required(CONF_OAUTH_TOKEN): _SECRET,
})
_MASTER_SCHEMA = vol.Schema({
    vol.Required(CONF_EMAIL): _EMAIL,
    vol.Required(CONF_MASTER_TOKEN): _SECRET,
    vol.Required(CONF_ANDROID_ID): TextSelector(),
})
_OPTIONS_SCHEMA = vol.Schema({
    vol.Optional(CONF_CALLER_NAMES): TextSelector(TextSelectorConfig(multiple=True)),
})
_BEARER_SCHEMA = vol.Schema({vol.Required(CONF_AUTH_TOKEN): _SECRET})


class GoogleVoiceConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._detail = ""
        self._email = ""
        self._oauth_token = ""
        self._credentials: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return GoogleVoiceOptionsFlow()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options={
            **_SIGN_IN_OPTIONS,
            "master_token": "Use a master token I already have",
            "bearer": "Use a temporary access token (testing)",
        })

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._email = entry_data.get(CONF_EMAIL, "")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="reauth_confirm", menu_options=_SIGN_IN_OPTIONS)

    async def async_step_sign_in(self, user_input=None) -> ConfigFlowResult:
        error = None
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip().lower()
            self._oauth_token = clean_oauth_token(user_input[CONF_OAUTH_TOKEN])
            error = await self._async_try_sign_in()
            if not error:
                return await self._async_finish(self._credentials)
        return self._show(
            "sign_in", _SIGN_IN_SCHEMA, user_input or {CONF_EMAIL: self._email}, error)

    async def async_step_browser(self, user_input=None) -> ConfigFlowResult:
        """Ask for the account, then send the browser to Google."""
        error = None
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip().lower()
            if "@" not in self._email:
                error = "invalid_email"
            else:
                return await self.async_step_google()
        return self._show(
            "browser", _BROWSER_SCHEMA, {CONF_EMAIL: self._email}, error)

    async def async_step_google(self, user_input=None) -> ConfigFlowResult:
        """Wait on Google's page until the extension posts the token to the view."""
        if user_input is not None:
            self._oauth_token = clean_oauth_token(user_input[CONF_OAUTH_TOKEN])
            return self.async_external_step_done(next_step_id="browser_finish")
        async_register_view(self.hass)
        request = http.current_request.get()
        base = request.headers.get(HEADER_FRONTEND_BASE) if request else None
        target = (base or get_url(self.hass)) + callback_path(self.flow_id)
        return self.async_external_step(
            step_id="google",
            url=f"{EMBEDDED_SETUP_URL}#{EXTENSION_FRAGMENT}={quote(target, safe='')}")

    async def async_step_browser_finish(self, user_input=None) -> ConfigFlowResult:
        error = await self._async_try_sign_in()
        if not error:
            return await self._async_finish(self._credentials)
        return self._show(
            "browser", _BROWSER_SCHEMA, {CONF_EMAIL: self._email}, error)

    async def _async_try_sign_in(self) -> str | None:
        """Exchange the token and read the inbox, or return an error key."""
        if "@" not in self._email:
            return "invalid_email"
        if error := await self._async_exchange(self._email, self._oauth_token):
            return error
        error = await self._async_check(self._credentials)
        # The sign-in token is spent by now. If only the inbox is out of reach,
        # save the account anyway: Home Assistant shows the reason on the entry
        # and keeps retrying, also after an update, without a new sign-in.
        return None if error == "cannot_connect" else error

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
                "signin_url": EMBEDDED_SETUP_URL,
                "extension_url": EXTENSION_HELP_URL,
                "detail": self._detail,
            },
        )

    async def _async_exchange(self, email: str, token: str) -> str | None:
        """Fill self._credentials from the one-time token, or return an error key."""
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


class GoogleVoiceOptionsFlow(OptionsFlow):
    """Names for callers. Read at each call, so no reload is needed."""

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        errors, detail = {}, ""
        if user_input is not None:
            names = [line.strip() for line in user_input.get(CONF_CALLER_NAMES, [])
                     if line.strip()]
            for line in names:
                try:
                    parse_caller_name(line)
                except ValueError:
                    errors, detail = {"base": "invalid_caller_name"}, line
                    break
            else:
                return self.async_create_entry(data={CONF_CALLER_NAMES: names})
        return self.async_show_form(
            step_id="init", errors=errors, description_placeholders={"detail": detail},
            data_schema=self.add_suggested_values_to_schema(
                _OPTIONS_SCHEMA, user_input or self.config_entry.options))
