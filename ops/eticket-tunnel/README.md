# eticket tunnel

Since 2026-12-17 eticket.uzrailpass.uz drops every connection from the prod
server's IP. The backend sends its eticket calls (and only those) through a
SOCKS5 proxy instead, set by `ETICKET_PROXY_URL`. This folder runs that proxy
on a Mac on an Uzbek connection:

```
backend / worker ──socks5 (user+password)──▶ server 127.0.0.1:18080
        ══ reverse SSH tunnel ══▶ Mac 127.0.0.1:1080 (microsocks) ──▶ eticket
```

- **microsocks** listens on the Mac's loopback only and needs the password, so
  other users on the shared server can't use the forwarded port.
- **ssh -R** keeps the tunnel open. If the server's port is still held by an
  old session (after sleep or a network drop), `tunnel.sh` frees it first.
- Both run as launchd agents. They start at login and launchd restarts them
  within about 10 s after they exit.

## Install / update

```bash
ops/eticket-tunnel/install.sh
```

The first run creates `~/.config/eticket-tunnel/env` with a random proxy
password. Put that password into the server's `.env`:

```
ETICKET_PROXY_URL=socks5://eticket:<SOCKS_PASS>@127.0.0.1:18080
```

Then restart `ticketbot-backend` and `ticketbot-worker`.

## Check

```bash
launchctl print gui/$(id -u)/uz.chiptachi.eticket-tunnel | grep -E 'state|pid'
tail -f ~/Library/Logs/eticket-tunnel/tunnel.log
ssh pravaolamiz 'ss -ltn | grep :18080'
```

## When the Mac is offline

When the Mac is asleep, offline or switched off, search stops. The worker
notices at once, pauses (one retry every `ETICKET_EGRESS_RETRY_S`, default
30 s) and leaves every route due. After 3 minutes the admins get one Telegram
alert ("The eticket tunnel is down"), then one more when it's back. Nothing
else on the bot is affected.

On mains power the Mac can stay awake with the lid closed only with an
external display attached. Otherwise keep the lid open, or set
"Prevent automatic sleeping when the display is off" (System Settings →
Battery → Options).

## Moving the exit somewhere else

Any SOCKS5 proxy with an Uzbek IP works, for example a small VPS in Uzbekistan
running the same two scripts. Change `ETICKET_PROXY_URL` and restart; no code
change is needed.

## Remove

```bash
ops/eticket-tunnel/uninstall.sh          # keeps the password file
ops/eticket-tunnel/uninstall.sh --purge  # removes it too
```
