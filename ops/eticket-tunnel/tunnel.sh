#!/bin/bash
# Keeps eticket's way out open: the prod server's port 127.0.0.1:$REMOTE_PORT
# forwards to the password-protected SOCKS proxy (microsocks) on this Mac, so
# the backend's eticket calls leave from this machine's Uzbek IP.
#
# launchd runs this and restarts it whenever it exits (sleep, Wi-Fi change,
# server reboot). See README.md.
set -u
CONF="${ETICKET_TUNNEL_CONF:-$HOME/.config/eticket-tunnel/env}"
# shellcheck disable=SC1090
. "$CONF"
: "${SSH_HOST:=pravaolamiz}" "${REMOTE_PORT:=18080}" "${SOCKS_PORT:=1080}"

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15 -o LogLevel=ERROR
          -o ServerAliveInterval=15 -o ServerAliveCountMax=3)

log() { echo "$(date '+%F %T') $*"; }

# Each tunnel session runs a placeholder process named $MARK on the server,
# so its sshd can be found again: the server hides sshd's sockets from `ss`.
MARK="eticket-tunnel-hold-$REMOTE_PORT"

# The server does not probe idle SSH clients, so after this Mac drops off the
# network the old session can keep holding the port for a long time, and the
# new forward would be refused. End our own old sessions first (the marked
# process and the sshd that owns it), and nothing else.
log "ending stale tunnel sessions on $SSH_HOST (if any)"
ssh "${SSH_OPTS[@]}" "$SSH_HOST" "
  for c in \$(pgrep -u \"\$USER\" -f '^$MARK( |\$)'); do
    p=\$(ps -o ppid= -p \$c | tr -d ' ')
    kill \$c \$p 2>/dev/null && echo \"ended stale session (sshd \$p)\"
  done
  for i in 1 2 3 4 5; do ss -Hltn 'sport = :$REMOTE_PORT' | grep -q . || break; sleep 1; done
  true" || { log "server unreachable; launchd will retry"; sleep 20; exit 1; }

log "opening tunnel $SSH_HOST:127.0.0.1:$REMOTE_PORT -> 127.0.0.1:$SOCKS_PORT"
exec ssh "${SSH_OPTS[@]}" -T \
  -o ExitOnForwardFailure=yes \
  -R "127.0.0.1:$REMOTE_PORT:127.0.0.1:$SOCKS_PORT" \
  "$SSH_HOST" "exec -a $MARK sleep infinity"
