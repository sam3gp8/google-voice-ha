"""Google sign-in for the Voice API, built on gpsoauth.

1. exchange_oauth_token() runs once, in the config flow. It turns the one-time
   oauth_token cookie from Google's EmbeddedSetup page into a long-lived master
   token.
2. TokenProvider mints a short-lived bearer from the master token whenever one
   is needed, and caches it in memory.

A master token belongs to the android_id it was issued for, so the two are
always stored together. The integration generates the id; it does not have to
come from a real phone.

Risk note: the googlevoice scope is first-party. Google may challenge a new
device id, and heavy use outside the official app can get an account locked.
"""
from __future__ import annotations

import re
import secrets
import time
from urllib.parse import unquote

import gpsoauth
import requests

from .api import GoogleVoiceError
from .const import AUTH_SCOPE, CLIENT_PACKAGE, CLIENT_SIG

_BEARER_LIFETIME = 3600
_EXPIRY_MARGIN = 120


class AuthError(GoogleVoiceError):
    """Google refused the credentials.

    Only Google's error code is kept. The full response can hold tokens, so it
    must not reach the log or the UI.
    """


def generate_android_id() -> str:
    """Return a random 64-bit device id as 16 hex digits."""
    return format(secrets.randbits(64), "016x")


def normalize_android_id(value: str) -> str | None:
    """Return the id as 16 lower-case hex digits, or None if it is not one."""
    value = value.strip().lower().removeprefix("0x")
    return value.zfill(16) if re.fullmatch(r"[0-9a-f]{1,16}", value) else None


def clean_oauth_token(value: str) -> str:
    """Strip what tends to come along when a cookie is copied from a browser."""
    value = value.strip().removeprefix("oauth_token=").strip(" ;\"'")
    return unquote(value)


def exchange_oauth_token(email: str, oauth_token: str, android_id: str) -> str:
    """Trade the one-time sign-in token for a master token. Blocking."""
    response = _call_google(gpsoauth.exchange_token, email, oauth_token, android_id)
    return _require(response, "Token")


def _call_google(func, *args, **kwargs) -> dict[str, str]:
    try:
        return func(*args, **kwargs)
    except requests.RequestException as err:
        raise GoogleVoiceError(
            f"Could not reach Google sign-in ({type(err).__name__})"
        ) from err


def _require(response: dict[str, str], key: str) -> str:
    if value := response.get(key):
        return value
    raise AuthError(response.get("Error") or "no error code given")


class TokenProvider:
    """Supply a valid bearer token, minting a new one when needed."""

    def __init__(self, hass, *, email: str | None = None,
                 master_token: str | None = None, android_id: str | None = None,
                 static_token: str | None = None) -> None:
        self._hass = hass
        self._email = email
        self._master_token = master_token
        self._android_id = android_id
        self._static_token = static_token
        self._cached: str | None = None
        self._expiry = 0.0

    @property
    def can_refresh(self) -> bool:
        """Whether a rejected bearer can be replaced."""
        return self._static_token is None

    def invalidate(self) -> None:
        """Forget the cached bearer, so the next call mints a new one."""
        self._cached = None

    async def async_get(self) -> str:
        if self._static_token:
            return self._static_token
        if self._cached and time.time() < self._expiry - _EXPIRY_MARGIN:
            return self._cached
        self._cached = await self._hass.async_add_executor_job(self._mint)
        self._expiry = time.time() + _BEARER_LIFETIME
        return self._cached

    def _mint(self) -> str:
        if not (self._email and self._master_token and self._android_id):
            raise AuthError("incomplete saved sign-in")
        response = _call_google(
            gpsoauth.perform_oauth,
            self._email,
            self._master_token,
            self._android_id,
            service=AUTH_SCOPE,
            app=CLIENT_PACKAGE,
            client_sig=CLIENT_SIG,
        )
        return _require(response, "Auth")
