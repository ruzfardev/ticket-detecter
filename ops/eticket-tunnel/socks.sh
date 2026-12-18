#!/bin/bash
# The SOCKS5 proxy eticket traffic leaves through: loopback only, and only
# with the username/password the server's ETICKET_PROXY_URL carries (other
# users on the shared server can reach the forwarded port, not the proxy).
set -u
CONF="${ETICKET_TUNNEL_CONF:-$HOME/.config/eticket-tunnel/env}"
# shellcheck disable=SC1090
. "$CONF"
: "${SOCKS_PORT:=1080}"
MICROSOCKS="$(command -v microsocks || echo /opt/homebrew/bin/microsocks)"
exec "$MICROSOCKS" -q -i 127.0.0.1 -p "$SOCKS_PORT" -u "$SOCKS_USER" -P "$SOCKS_PASS"
