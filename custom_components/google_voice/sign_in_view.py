"""Receives the sign-in token from the browser extension."""
from __future__ import annotations

from http import HTTPStatus

from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import UnknownFlow

from .const import CONF_OAUTH_TOKEN, DOMAIN

_PATH = "/api/google_voice/sign_in/"
_REGISTERED = f"{DOMAIN}_sign_in_view"


def callback_path(flow_id: str) -> str:
    return _PATH + flow_id


@callback
def async_register_view(hass: HomeAssistant) -> None:
    """Add the view once. It is needed before the integration has an entry."""
    if not hass.data.get(_REGISTERED):
        hass.data[_REGISTERED] = True
        hass.http.register_view(SignInView)


class SignInView(HomeAssistantView):
    """Pass a token on to the setup dialog that is waiting for it.

    The browser posts here without a Home Assistant login. The random flow id
    in the address, known only to that dialog, is what authorizes the request.
    """

    requires_auth = False
    url = _PATH + "{flow_id}"
    name = "api:google_voice:sign_in"

    async def post(self, request: web.Request, flow_id: str) -> web.Response:
        manager = request.app[KEY_HASS].config_entries.flow
        try:
            flow = manager.async_get(flow_id)
        except UnknownFlow:
            flow = None
        if not flow or flow["handler"] != DOMAIN or flow.get("step_id") != "google":
            return _page("This setup is no longer waiting for a sign-in. "
                         "Start again in Home Assistant.", HTTPStatus.NOT_FOUND)
        token = (await request.post()).get(CONF_OAUTH_TOKEN)
        if not isinstance(token, str) or not token:
            return _page("The sign-in token is missing.", HTTPStatus.BAD_REQUEST)
        await manager.async_configure(flow_id, {CONF_OAUTH_TOKEN: token})
        return _page("Google sign-in received. Close this tab and go back to "
                     "Home Assistant.", HTTPStatus.OK)


def _page(text: str, status: HTTPStatus) -> web.Response:
    return web.Response(
        text=f"<!doctype html><title>Google Voice</title><p>{text}</p>",
        content_type="text/html", status=status)
