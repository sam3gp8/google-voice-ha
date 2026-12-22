"""Self-contained auth for the Google Voice voiceclient API.

The whole gpsoauth chain runs inside the integration. The only thing a user ever
supplies is a one-time sign-in token; everything below is automatic and persisted.

Flow
----
1. exchange_oauth_token(email, oauth_token)  [one time, in the config flow]
       oauth_token (oauth2_4/... grabbed from the EmbeddedSetup sign-in page)
       --gpsoauth.exchange_token-->  master_token (aas_et/...)
   The master token is long-lived and stored in the config entry.

2. TokenProvider.async_get()  [every refresh, background]
       master_token --gpsoauth.perform_oauth(scope=googlevoice)--> bearer (~1h)
   Bearers are cached in memory and re-minted before expiry.

The android_id is generated once and persisted with the entry so refreshes are
stable. CLIENT_SIG is baked in (const), so no manual key handling.

Risk note (unchanged): the googlevoice scope is first-party; a brand-new account
+ android_id may hit a security challenge on first mint, and heavy non-GMS use of
a first-party scope can get the account locked. Use a dedicated account.
"""
from __future__ import annotations

import logging
import secrets
import time

from .const import AUTH_SCOPE, CLIENT_PACKAGE, CLIENT_SIG

_LOGGER = logging.getLogger(__name__)


class AuthError(Exception):
    """Raised when a token cannot be obtained."""


def generate_android_id() -> str:
    """A random 64-bit device id (hex). gpsoauth accepts this; persist it."""
    return format(secrets.randbits(64), "016x")


def exchange_oauth_token(email: str, oauth_token: str, android_id: str) -> str:
    """One-time: turn the sign-in oauth_token into a long-lived master token.

    Blocking (uses requests via gpsoauth) — call from an executor.
    Returns the master token (aas_et/...).
    """
    try:
        import gpsoauth
    except ImportError as err:  # pragma: no cover
        raise AuthError("gpsoauth not installed") from err
    res = gpsoauth.exchange_token(email, oauth_token, android_id)
    master = res.get("Token")
    if not master:
        # Surface Google's actual reason. Common values:
        #   BadAuthentication  -> token already used (single-use!) or malformed
        #   NeedsBrowser       -> interactive approval required; res["Url"] is the
        #                         link to open, then retry with a NEW token
        #   Error / ErrorDetail-> other server-side rejection
        err = res.get("Error", "Unknown")
        detail = res.get("ErrorDetail") or res.get("Url") or ""
        _LOGGER.error("gpsoauth exchange_token failed: %s", res)
        raise AuthError(f"{err} {detail}".strip())
    return master


class TokenProvider:
    """Yields a valid googlevoice-scoped bearer, refreshing from the master token."""

    def __init__(self, hass, *, email: str | None = None,
                 master_token: str | None = None, android_id: str | None = None,
                 static_token: str | None = None):
        self._hass = hass
        self._email = email
        self._master_token = master_token
        self._android_id = android_id
        self._static = static_token
        self._cached: str | None = static_token
        self._expiry: float = time.time() + 3600 if static_token else 0.0

    async def async_get(self) -> str:
        if self._cached and time.time() < self._expiry - 120:
            return self._cached
        if self._static:
            if time.time() >= self._expiry:
                raise AuthError("Pasted bearer token expired; reconfigure.")
            return self._static
        token = await self._hass.async_add_executor_job(self._mint)
        self._cached = token
        self._expiry = time.time() + 3600
        return token

    def _mint(self) -> str:
        """Blocking master-token -> scoped bearer exchange. Runs in executor."""
        try:
            import gpsoauth
        except ImportError as err:  # pragma: no cover
            raise AuthError("gpsoauth not installed") from err
        if not (self._master_token and self._android_id):
            raise AuthError("master_token + android_id required")
        res = gpsoauth.perform_oauth(
            email=self._email or "",
            master_token=self._master_token,
            android_id=self._android_id,
            service=AUTH_SCOPE,
            app=CLIENT_PACKAGE,
            client_sig=CLIENT_SIG,
        )
        token = res.get("Auth")
        if not token:
            raise AuthError(f"gpsoauth returned no Auth token: {res}")
        return token
