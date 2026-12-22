ARG BUILD_FROM
FROM ${BUILD_FROM}

# Asterisk from Alpine. asterisk-srtp gives the encrypted audio Google requires.
RUN apk add --no-cache asterisk asterisk-srtp asterisk-sounds-en python3

COPY rootfs /
RUN chmod a+x /run.sh /usr/local/bin/render_config.py

CMD [ "/run.sh" ]
