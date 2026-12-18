#!/bin/bash
# Install (or update) the eticket tunnel on this Mac as two launchd agents:
#   uz.chiptachi.eticket-socks   microsocks on 127.0.0.1:$SOCKS_PORT, password-protected
#   uz.chiptachi.eticket-tunnel  ssh -R server:127.0.0.1:$REMOTE_PORT -> that proxy
# Both start at login and restart on their own. Safe to run again: it keeps
# the existing password and reloads the agents. See README.md.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# Scripts live outside ~/Documents: macOS privacy protection stops launchd
# jobs from reading files there.
DEST="$HOME/.local/share/eticket-tunnel"
CONF_DIR="$HOME/.config/eticket-tunnel"
LOGS="$HOME/Library/Logs/eticket-tunnel"
AGENTS="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"

command -v microsocks >/dev/null || brew install microsocks

mkdir -p "$DEST" "$LOGS" "$AGENTS"
mkdir -p -m 700 "$CONF_DIR"
install -m 755 "$HERE/tunnel.sh" "$HERE/socks.sh" "$DEST/"

if [ ! -f "$CONF_DIR/env" ]; then
  ( umask 077
    cat > "$CONF_DIR/env" <<EOF
# eticket tunnel settings (secret: the proxy password lives here)
SSH_HOST=pravaolamiz
REMOTE_PORT=18080
SOCKS_PORT=1080
SOCKS_USER=eticket
SOCKS_PASS=$(openssl rand -hex 24)
EOF
  )
  echo "created $CONF_DIR/env with a new proxy password"
fi

for name in socks tunnel; do
  label="uz.chiptachi.eticket-$name"
  plist="$AGENTS/$label.plist"
  cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DEST/$name.sh</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOGS/$name.log</string>
  <key>StandardErrorPath</key><string>$LOGS/$name.log</string>
</dict>
</plist>
EOF
  launchctl bootout "$DOMAIN/$label" 2>/dev/null || true
  launchctl bootstrap "$DOMAIN" "$plist"
  echo "loaded $label"
done

# shellcheck disable=SC1091
. "$CONF_DIR/env"
cat <<EOF

Installed. On the server, set in .env (the password is SOCKS_PASS in $CONF_DIR/env):
  ETICKET_PROXY_URL=socks5://$SOCKS_USER:<SOCKS_PASS>@127.0.0.1:$REMOTE_PORT
then restart ticketbot-backend and ticketbot-worker.
Logs: $LOGS
EOF
