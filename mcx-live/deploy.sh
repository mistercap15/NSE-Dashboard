#!/usr/bin/env bash
# Deploy mcx-live onto the DigitalOcean droplet. Does not start LIVE trading.
# Usage (from a checkout):  ./mcx-live/deploy.sh dalal@DROPLET
set -euo pipefail

TARGET="${1:-}"
if [[ -z "$TARGET" ]]; then
  echo "usage: $0 user@droplet-host" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "$0")" && pwd)"

rsync -a \
  --exclude '.venv' --exclude '__pycache__' --exclude '*.pyc' \
  --exclude '.pytest_cache' --exclude 'data' --exclude 'cache' \
  --exclude '.env' --exclude '*.db' --exclude '*.db-wal' --exclude '*.db-shm' \
  "$ROOT/" "$TARGET:/opt/mcx-live/"

ssh "$TARGET" 'bash -s' <<'EOF'
set -euo pipefail
sudo mkdir -p /var/lib/mcx-live /etc/mcx-live
sudo chown dalal:dalal /var/lib/mcx-live /opt/mcx-live
if [[ ! -x /opt/mcx-live/.venv/bin/python ]]; then
  python3 -m venv /opt/mcx-live/.venv
fi
/opt/mcx-live/.venv/bin/pip install -q -r /opt/mcx-live/requirements.txt
if [[ ! -f /etc/mcx-live/env ]]; then
  echo "Create /etc/mcx-live/env from mcx-live/.env.example (mode 600) before starting." >&2
fi
sudo cp /opt/mcx-live/systemd/mcx-api.service \
        /opt/mcx-live/systemd/mcx-worker.service \
        /opt/mcx-live/systemd/mcx-worker.timer \
        /opt/mcx-live/systemd/mcx-eod.service \
        /opt/mcx-live/systemd/mcx-eod.timer \
        /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mcx-api.service mcx-worker.timer mcx-eod.timer
sudo systemctl restart mcx-api.service
echo "mcx-api is on 127.0.0.1:8091. Merge systemd/Caddyfile.snippet into Caddy for HTTPS."
echo "Default mode is PAPER. Do not set MCX_LIVE_ENABLED=true until the 1-week paper run is done."
EOF
