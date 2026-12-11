#!/usr/bin/env bash
# Make watchlist2streaming reachable from the internet through Tailscale Funnel.
#
#   deploy/funnel.sh on       publish the page at https://<machine>.<tailnet>.ts.net
#   deploy/funnel.sh off      stop publishing it
#   deploy/funnel.sh status   show what is published
#
# The port is read from /etc/watchlist2streaming.env (Pi) or w2s.env (desktop),
# or set it yourself: W2S_PORT=8600 deploy/funnel.sh on
set -euo pipefail

case "${1:-}" in
  on|off|status) ;;
  *) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac

cd "$(dirname "$0")/.."
ENV_FILE=""
for f in /etc/watchlist2streaming.env w2s.env; do
  if [ -r "$f" ] || sudo -n test -r "$f" 2>/dev/null; then ENV_FILE="$f"; break; fi
done

read_var() {  # read_var NAME -> value from the env file, if any
  [ -n "$ENV_FILE" ] || return 0
  { cat "$ENV_FILE" 2>/dev/null || sudo cat "$ENV_FILE"; } | sed -n "s/^$1=//p" | tail -1
}

PORT="${W2S_PORT:-$(read_var W2S_PORT)}"
PORT="${PORT:-8080}"
case "$PORT" in *[!0-9]*|"") echo "Invalid port: $PORT" >&2; exit 1 ;; esac

if ! command -v tailscale >/dev/null; then
  echo "Tailscale is not installed. See https://tailscale.com/download" >&2
  exit 1
fi
TS=(tailscale)
[ "$(id -u)" -eq 0 ] || TS=(sudo tailscale)

case "${1:-}" in
  on)
    if [ -z "${W2S_PASSWORD:-$(read_var W2S_PASSWORD)}" ]; then
      echo "WARNING: no site password (W2S_PASSWORD) is set."
      echo "Anyone with the link sees the profile list and can create profiles."
      echo "Every profile has its own password, but a site password is strongly recommended."
      read -r -p "Continue anyway? [y/N] " answer
      case "$answer" in y|Y|yes) ;; *) exit 1 ;; esac
    fi
    "${TS[@]}" funnel --bg "$PORT"
    echo
    echo "Published. The public address is the https://... line above."
    ;;
  off)
    "${TS[@]}" funnel reset
    echo "No longer published."
    ;;
  status)
    "${TS[@]}" funnel status
    ;;
esac
