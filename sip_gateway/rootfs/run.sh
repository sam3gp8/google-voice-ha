#!/bin/sh
# Write Asterisk's configuration from the add-on options, then run Asterisk.
set -e

if ! python3 /usr/local/bin/render_config.py /data/options.json /etc/asterisk; then
    echo "Fix the option above in the add-on's Configuration tab, then start it again."
    exit 1
fi

chown -R asterisk:asterisk /etc/asterisk /var/lib/asterisk /var/spool/asterisk \
    /var/log/asterisk /var/run/asterisk 2>/dev/null || true

exec asterisk -f -U asterisk -G asterisk -vv
