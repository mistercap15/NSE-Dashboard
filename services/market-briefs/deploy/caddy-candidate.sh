#!/usr/bin/env bash
# Render a staged Caddy candidate, preserving existing config. No apply/reload.
# Run as sudo on the droplet: bash caddy-candidate.sh briefs.EXISTING_HOST
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run with sudo."; exit 1; }
HOST="${1:-}"
[[ "$HOST" =~ ^[A-Za-z0-9.-]+$ && "$HOST" == briefs.* && "$HOST" == *.*.* && "$HOST" != *..* ]] || { echo "Provide a verified sibling HTTPS hostname."; exit 1; }
getent ahostsv4 "$HOST" >/dev/null || { echo "Hostname does not resolve; check DNS first."; exit 1; }
ROOT="$(cd "$(dirname "$0")" && pwd)"
[[ -f /etc/caddy/Caddyfile && ! -L /etc/caddy/Caddyfile ]] || { echo "Unrecognized live Caddyfile; review manually."; exit 1; }
if grep -Fq "$HOST" /etc/caddy/Caddyfile; then
  echo "Hostname exists in live config; review manually."; exit 1
fi
STAMP="$(date +%Y%m%d%H%M%S)"
CANDIDATE="/etc/caddy/Caddyfile.bulldesk-candidate-$STAMP"
umask 077
cp --no-clobber /etc/caddy/Caddyfile "$CANDIDATE"
printf '\n' >> "$CANDIDATE"
sed "s/briefs.YOUR_EXISTING_DROPLET_HOST/$HOST/" "$ROOT/Caddyfile.snippet" >> "$CANDIDATE"
caddy validate --config "$CANDIDATE" --adapter caddyfile
echo "Validated candidate: $CANDIDATE"
echo "Inspect diff with live file, confirm DNS and approve graceful reload separately. No live change."
