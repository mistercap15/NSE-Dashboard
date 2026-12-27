#!/usr/bin/env bash
# Run on the droplet as root after copying this directory into a staging path.
# ONLY installs the new isolated service. Does not modify Caddy, start it,
# restart trading services, alter firewall, or access their credentials.
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run with sudo."; exit 1; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV=/etc/bulldesk-briefs/env
UNIT=/etc/systemd/system/bulldesk-briefs.service
if [[ -f "$UNIT" && -f /opt/bulldesk-briefs/service.py ]] &&
   cmp -s "$UNIT" "$ROOT/deploy/bulldesk-briefs.service" &&
   cmp -s /opt/bulldesk-briefs/service.py "$ROOT/service.py"; then
  echo "This exact Briefs service version is already installed. No changes."; exit 0
fi
if systemctl is-active --quiet bulldesk-briefs.service; then
  echo "An existing Briefs service is running. Stop and review a dedicated upgrade separately."; exit 1
fi
if ss -H -ltn '( sport = :8095 )' | grep -q .; then
  echo "Port 8095 is occupied. Do not proceed; choose another dedicated port."; exit 1
fi
if [[ -e "$UNIT" ]] || systemctl cat bulldesk-briefs.service >/dev/null 2>&1; then
  echo "A Briefs service unit already exists. Review it before installing."; exit 1
fi
if [[ -e /opt/bulldesk-briefs || -e /var/lib/bulldesk-briefs ]]; then
  echo "An existing Briefs installation/data directory was found. Do not overwrite."; exit 1
fi
if ! getent passwd bulldesk-briefs >/dev/null; then
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin bulldesk-briefs
fi
id -gn bulldesk-briefs | grep -qx bulldesk-briefs || { echo "Unexpected service account group."; exit 1; }
install -d -m 0700 -o root -g root /etc/bulldesk-briefs
if [[ ! -f "$ENV" ]]; then
  install -m 0600 -o root -g root /dev/null "$ENV"
  echo "Created empty private env file. Fill it with the dedicated key using sudoedit, then rerun."; exit 1
fi
[[ ! -L "$ENV" && "$(stat -c '%U:%G:%a' "$ENV")" == root:root:600 ]] || { echo "Env must be non-symlink root:root mode 600."; exit 1; }
python3 - "$ENV" <<'PY'
import re,sys
from pathlib import Path
text=Path(sys.argv[1]).read_text()
# Generate 32 random bytes as 64 hex chars. Validate existence only; never print.
matches=re.findall(r"^MARKET_BRIEFS_SERVICE_SECRET=([0-9a-fA-F]{64})$", text, re.M)
if len(matches)!=1:
    raise SystemExit("Set one MARKET_BRIEFS_SERVICE_SECRET=64 hex characters before continuing.")
PY
install -d -m 0755 -o root -g root /opt/bulldesk-briefs
install -m 0644 -o root -g root "$ROOT/service.py" /opt/bulldesk-briefs/service.py
install -m 0644 -o root -g root "$ROOT/deploy/bulldesk-briefs.service" "$UNIT"
systemctl daemon-reload
echo "Installed new unit, NOT started. Review then run sudo systemctl enable --now bulldesk-briefs.service."
echo "Only add a dedicated Caddy snippet after validating a candidate configuration. No changes made to Caddy."
