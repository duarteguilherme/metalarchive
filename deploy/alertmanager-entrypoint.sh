#!/bin/sh
# Render /etc/alertmanager/alertmanager.yml.tmpl with values from the environment, then start Alertmanager.
set -eu

: "${ALERT_TELEGRAM_BOT_TOKEN:?}" "${ALERT_TELEGRAM_CHAT_ID:?}" "${ALERT_HEARTBEAT_URL:?}"
API_URL="${ALERT_TELEGRAM_API_URL:-https://api.telegram.org}"

# fail early on shapes that would produce a broken or misleading config
case "$ALERT_TELEGRAM_CHAT_ID" in
  ''|*[!0-9-]*|*-*-*) echo "ALERT_TELEGRAM_CHAT_ID must be an integer (negative for groups), got: $ALERT_TELEGRAM_CHAT_ID" >&2; exit 1 ;;
esac
case "$ALERT_HEARTBEAT_URL" in http://*|https://*) ;; *) echo "ALERT_HEARTBEAT_URL must be an http(s) URL" >&2; exit 1 ;; esac

# escape characters that are special in a sed replacement (and our | delimiter)
esc() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'; }

sed -e "s|__TELEGRAM_API_URL__|$(esc "$API_URL")|" \
    -e "s|__TELEGRAM_BOT_TOKEN__|$(esc "$ALERT_TELEGRAM_BOT_TOKEN")|" \
    -e "s|__TELEGRAM_CHAT_ID__|$ALERT_TELEGRAM_CHAT_ID|" \
    -e "s|__HEARTBEAT_URL__|$(esc "$ALERT_HEARTBEAT_URL")|" \
    /etc/alertmanager/alertmanager.yml.tmpl > /tmp/alertmanager.yml

/bin/amtool check-config /tmp/alertmanager.yml

exec /bin/alertmanager --config.file=/tmp/alertmanager.yml --storage.path=/alertmanager "$@"
