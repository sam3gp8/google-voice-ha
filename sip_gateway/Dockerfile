ARG BUILD_FROM
FROM ${BUILD_FROM}

# Asterisk from Alpine. asterisk-srtp gives the encrypted audio Google requires.
# py3-aiohttp is for the WebSocket relay to Google Voice.
RUN apk add --no-cache asterisk asterisk-srtp asterisk-sounds-en python3 py3-aiohttp jq

COPY rootfs /
RUN chmod a+x /run.sh /usr/local/bin/render_config.py /usr/local/bin/gv_ws_relay.py

CMD [ "/run.sh" ]
