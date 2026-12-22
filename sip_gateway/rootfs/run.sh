#!/bin/sh
# Write Asterisk's configuration from the add-on options, start the WebSocket
# relay when Google Voice is reached the web app's way, run Asterisk, and
# rewrite the configuration whenever the integration renews the sign-in.
set -e

OPTIONS=/data/options.json
SIGN_IN=/homeassistant/.storage/google_voice.sip_sign_in
RENDER=/usr/local/bin/render_config.py
CALL_KEY=/homeassistant/.storage/google_voice.call_gateway

render() {
    python3 "$RENDER" "$OPTIONS" /etc/asterisk "$SIGN_IN"
}

if ! render; then
    echo "Fix the option above in the add-on's Configuration tab, then start it again."
    exit 1
fi

# /data/asterisk holds Asterisk's database (astdbdir), so phone registrations
# survive a restart or an update of the add-on. Everything else is discarded.
mkdir -p /var/run/asterisk /var/lib/asterisk /var/spool/asterisk /var/log/asterisk \
    /var/cache/asterisk /data/asterisk
chown -R asterisk:asterisk /etc/asterisk /var/lib/asterisk /var/spool/asterisk \
    /var/log/asterisk /var/run/asterisk /var/cache/asterisk /data/asterisk 2>/dev/null || true

if [ "$(jq -r '.google_voice_mode // "off"' "$OPTIONS")" = "web" ]; then
    RELAY_PORT="$(jq -r '.relay_port // 5090' "$OPTIONS")"
    python3 /usr/local/bin/gv_ws_relay.py --listen "127.0.0.1:${RELAY_PORT}" \
        --sign-in "$SIGN_IN" &
fi

asterisk -f -U asterisk -G asterisk &
ASTERISK_PID=$!

# Places the calls Home Assistant asks for. The ports are in render_config.py.
python3 /usr/local/bin/gv_call_api.py --port 5091 --manager-port 5092 \
    --options "$OPTIONS" --key "$CALL_KEY" \
    --manager-secret /etc/asterisk/manager_secret --audio-dir /var/spool/asterisk/gv-calls &

# Let Asterisk finish by itself, with the relay still up so it can sign out of
# Google, before stopping the rest.
stop() {
    trap '' TERM INT
    kill "$ASTERISK_PID" 2>/dev/null || true
    wait "$ASTERISK_PID" || true
    kill 0
    exit 0
}
trap stop TERM INT

stamp() { stat -c %Y "$SIGN_IN" 2>/dev/null || echo none; }
# Asterisk's own state of the Google Voice sign-in: Registered, Rejected, ...
registration() {
    asterisk -rx "pjsip show registration google-voice" 2>/dev/null \
        | awk '/^ *google-voice\//{print $3; exit}'
}
LAST="$(stamp)"
STATE=""
while kill -0 "$ASTERISK_PID" 2>/dev/null; do
    # In the background, because the shell only handles a stop between commands.
    sleep 60 &
    wait $! || true
    NOW_STATE="$(registration)"
    if [ -n "$NOW_STATE" ] && [ "$NOW_STATE" != "$STATE" ]; then
        STATE="$NOW_STATE"
        echo "Google Voice sign-in: ${STATE}"
    fi
    NOW="$(stamp)"
    if [ "$NOW" != "$LAST" ]; then
        LAST="$NOW"
        echo "The Google Voice sign-in for calls changed, reloading."
        render && asterisk -rx "module reload res_pjsip.so" >/dev/null \
            && asterisk -rx "dialplan reload" >/dev/null || true
    fi
done
wait "$ASTERISK_PID"
