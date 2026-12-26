"""Constants for the Google Voice integration (reverse-engineered)."""
from __future__ import annotations

DOMAIN = "google_voice"

# --- Endpoint (recovered from APK: APIARY_PREFIX + "voice/v1/" + method) ---
API_BASE = "https://www.googleapis.com/voice/v1/"

# First-party API key embedded in the APK (classes.dex). Required on every call
# via the X-Goog-Api-Key header. Rotates occasionally between app versions.
GOOG_API_KEY = "AIzaSyDH-bq161IwyWNjKcVHX2RcnzRkzv2M4SQ"

# OAuth2 auth-token "type" string the app hands to GoogleAuthUtil.getToken().
# For a headless client you must mint a bearer token for THIS scope set.
AUTH_SCOPE = (
    "oauth2:https://www.googleapis.com/auth/googlevoice "
    "https://www.googleapis.com/auth/peopleapi.readonly"
)

# Package identity the token must be minted against (gpsoauth app/client id).
CLIENT_PACKAGE = "com.google.android.apps.googlevoice"
# APK signing cert SHA1 (lower-hex, no colons) -> gpsoauth `client_sig`.
# Computed from META-INF/CERT.RSA of the analysed APK. This is Google's shared
# first-party app-signing cert, so it's stable across Voice builds.
CLIENT_SIG = "24bb24c05e47e0aefa68a58a766179d9b613a600"

# RPC method paths (full catalog recovered from eta.java / exh.java).
RPC = {
    "thread_list":        "voiceclient/api2thread/list",
    "thread_get":         "voiceclient/api2thread/get",
    "thread_search":      "voiceclient/api2thread/search",
    "send_sms":           "voiceclient/api2thread/sendsms",
    "mark_all_read":      "voiceclient/thread/markallread",
    "messaging_info":     "voiceclient/messaginginfo/get",
    "thread_delete":      "voiceclient/thread/delete",
    "thread_batchdelete": "voiceclient/thread/batchdelete",
    "item_batchdelete":   "voiceclient/threaditem/batchdelete",
    "recordings_get":     "voiceclient/recordings/get",
    "attachments_get":    "voiceclient/attachments/get",
    "account_get":        "voiceclient/account/get",
    # Calling sign-in for the Voice apps (name from the web client).
    "sip_register_info":  "voiceclient/sipregisterinfo/get",
}

# One-time sign-in page that yields the `oauth_token` (oauth2_4/...) cookie the
# integration exchanges for a master token. User visits it once in any browser.
EMBEDDED_SETUP_URL = "https://accounts.google.com/EmbeddedSetup"
# Tells the browser extension where to send the cookie. browser_extension/
# background.js reads the same name.
EXTENSION_FRAGMENT = "google_voice_ha"
EXTENSION_HELP_URL = "https://github.com/sam3gp8/google-voice-ha#browser-extension"

CONF_EMAIL = "email"                  # google account email
CONF_OAUTH_TOKEN = "oauth_token"      # one-time oauth2_4/... token from sign-in
CONF_AUTH_TOKEN = "auth_token"        # a ready bearer token (short-lived, testing)
CONF_MASTER_TOKEN = "master_token"    # gpsoauth aas_et master token (long-lived)
CONF_ANDROID_ID = "android_id"        # device id used to mint the master token

# Fired once for each new incoming text. The latest message sensor names it in an
# attribute, so that listeners can tell whether this version fires it.
EVENT_MESSAGE_RECEIVED = "google_voice_message_received"

# Fired once for each new call to the Google Voice number, as it starts to ring.
# The incoming call sensor names it in an attribute, for the same reason.
EVENT_INCOMING_CALL = "google_voice_incoming_call"
CONF_CALLER_NAMES = "caller_names"    # option: "Mom: +15551234567", one per person

DEFAULT_SCAN_INTERVAL = 60  # seconds; polling (no headless FCM push, see README)
