#!/bin/sh
# Writes /config.json from API_BASE_URL at container start, so one image works
# in any environment. Empty/unset = same origin.
set -eu
printf '{"apiBaseUrl": "%s"}\n' "${API_BASE_URL:-}" > /usr/share/nginx/html/config.json
