ARG BUILD_FROM
FROM ${BUILD_FROM}

# Ubuntu's Asterisk, because it includes the Opus translator
# (codec_opus_open_source) that Google Voice's Opus-only calls need. Alpine's
# package has none. This is also the build the add-on's tests run against.
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        asterisk asterisk-modules ca-certificates jq python3 python3-aiohttp \
    && rm -rf /var/lib/apt/lists/*

COPY rootfs /
RUN chmod a+x /run.sh /usr/local/bin/render_config.py /usr/local/bin/gv_ws_relay.py \
        /usr/local/bin/gv_call_api.py

CMD [ "/run.sh" ]
