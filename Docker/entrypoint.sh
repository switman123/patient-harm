#!/bin/sh
# Picks the per-application config and points the config loader at it.
# APPLICATION_NAME selects /app/configs/config.<APPLICATION_NAME>.json (mounted or baked in);
# without it, /app/configs/config.json is used.
set -e

if [ -n "$APPLICATION_NAME" ] && [ -f "/app/configs/config.$APPLICATION_NAME.json" ]; then
    ln -sf "/app/configs/config.$APPLICATION_NAME.json" /app/config.json
elif [ -f /app/configs/config.json ]; then
    ln -sf /app/configs/config.json /app/config.json
else
    echo "No config found: mount configs/config.json or set APPLICATION_NAME" >&2
    exit 1
fi

# CONFIG_DIR is the only setting read from the environment; logs go to LogDirectory
# in config, resolved relative to /app.
export CONFIG_DIR=/app

exec python /app/main_harm_review_cli.py "$@"
