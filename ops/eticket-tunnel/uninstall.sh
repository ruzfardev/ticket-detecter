#!/bin/bash
# Stop and remove the eticket tunnel agents. Keeps ~/.config/eticket-tunnel/env
# (the proxy password the server uses) unless --purge is given.
set -uo pipefail
for name in tunnel socks; do
  label="uz.chiptachi.eticket-$name"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null && echo "stopped $label"
  rm -f "$HOME/Library/LaunchAgents/$label.plist"
done
rm -rf "$HOME/.local/share/eticket-tunnel"
if [ "${1:-}" = "--purge" ]; then
  rm -rf "$HOME/.config/eticket-tunnel" && echo "removed the config and password"
fi
echo "Done. The server's eticket calls now fail until another proxy is set (ETICKET_PROXY_URL)."
