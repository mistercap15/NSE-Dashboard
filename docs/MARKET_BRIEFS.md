# Market Briefs rollout (review branch; existing DigitalOcean Droplet)
A standalone read/publish surface on NSE-Dashboard. Nothing in the MCX API, live trading workers, registries, credentials or state changes. No paid database or new server is needed. The existing DigitalOcean Droplet already uses Caddy TLS virtual hosts (LiveBoard 8088 and MCX 8091). The new Python standard-library service uses dedicated loopback port 8095, a separate system account, a private SQLite WAL database under /var/lib/bulldesk-briefs, and an independent TLS sibling hostname. Check the port is vacant; do not expose it publicly.
 
## 1. Review and test without production credentials
From the feature branch checkout (not master):
```sh
node scripts/test-market-briefs.mjs
node scripts/test-market-brief-store.mjs
node scripts/test-market-brief-middleware.mjs
node scripts/test-market-brief-auth.mjs
cd services/market-briefs
python3 -m unittest -v test_service
```
The Python tests use a temporary SQLite DB, loopback HTTP, and mocked Expo sender. The gateway tests mock HTTPS. No external notifications, trading controls or live market data are used.

## 2. Stage the isolated service from your Mac
Use your existing SSH private key locally; do not paste or transfer it. Substitute the existing droplet SSH host:
```sh
TARGET='root@YOUR_EXISTING_DROPLET_HOST'
KEY="$HOME/.ssh/nserank_droplet"
ssh -i "$KEY" "$TARGET" 'mkdir -p -m 700 "$HOME/bulldesk-briefs-stage"'
rsync -av -e "ssh -i $KEY" --exclude '__pycache__' --exclude '*.pyc' --exclude '*.sqlite3*' --exclude '.env' services/market-briefs/ "$TARGET:bulldesk-briefs-stage/"
ssh -i "$KEY" "$TARGET"
cd "$HOME/bulldesk-briefs-stage"
sudo bash deploy/install.sh
```
The first run prepares the dedicated system account and empty /etc/bulldesk-briefs/env (root:root 0600), then exits. It checks the port and existing data/unit, refuses overwrites, and never starts a service or changes Caddy. Generate a dedicated service credential on your Mac, for example `openssl rand -hex 32 | pbcopy`; use the clipboard to set it in the root-only env editor (no command arguments or terminal output). On the droplet:
```sh
sudoedit /etc/bulldesk-briefs/env
```
Set MARKET_BRIEFS_SERVICE_SECRET to the 64-character hex secret. If the existing Expo project requires enhanced push security set EXPO_PUSH_ACCESS_TOKEN here too, not in code or Vercel. Leave existing MCX and other env files untouched. The key is shared only by this service and the Vercel gateway; it is not the browser publisher credential.
```sh
sudo bash deploy/install.sh
sudo systemctl enable --now bulldesk-briefs.service
sudo systemctl is-active bulldesk-briefs.service
sudo python3 deploy/check_health.py
```
The installer is safe to rerun for the exact same installed source and unit; a changed existing installation is a separate reviewed upgrade. The health command reads the protected key locally without printing it. No registered device or push is needed for health. If any preflight fails, stop and inspect; never stop an existing unrelated process to free 8095.

## 3. Stage new TLS virtual host, validate, then explicitly approve shared-proxy reload
Choose a sibling of the existing sslip.io/DNS hostname (e.g. briefs.YOUR_EXISTING_DROPLET_HOST); confirm its DNS A record resolves to the same droplet. No DNS purchase is needed for a working sslip.io sibling. If the sibling does not resolve, stop; separately review an isolated path on an existing host. Never expose plain HTTP service to the internet. The new Caddy host snippet leaves existing host blocks untouched.
```sh
sudo bash deploy/caddy-candidate.sh 'briefs.YOUR_EXISTING_DROPLET_HOST'
```
This writes a timestamped candidate under /etc/caddy, checks name resolution and duplicate hostname, and runs caddy validate without altering the live file. Review the exact candidate diff (`sudo diff -u /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bulldesk-candidate-TIMESTAMP`) and ensure the only addition is the dedicated host. If and only if approved, preserve original config and ownership by copying a private rollback backup and writing candidate bytes into the existing file; then validate again and gracefully reload Caddy (not restart any trading service):
```sh
CANDIDATE=/etc/caddy/Caddyfile.bulldesk-candidate-TIMESTAMP
BACKUP="/etc/caddy/Caddyfile.pre-briefs-$(date +%Y%m%d%H%M%S)"
sudo cp -p /etc/caddy/Caddyfile "$BACKUP"
sudo sh -c 'cat "$1" > /etc/caddy/Caddyfile' sh "$CANDIDATE"
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo systemctl reload caddy
```
If validation/reload fails, immediately restore the saved bytes and validate/reload the old configuration. Verify the new HTTPS host has a valid certificate and rejects an unauthenticated health request with HTTP 401, and existing service health remains unchanged (use only their read-only health checks). Do not print or send credentials in curl arguments, logs, command history or chat.
Rollback the shared proxy with `sudo sh -c 'cat "$1" > /etc/caddy/Caddyfile' sh "$BACKUP"`, validate, then gracefully reload. Stop/disable only bulldesk-briefs.service if needed; leave the protected SQLite state intact (back up using SQLite online backup API or after stopping only the Briefs service, not by copying a live WAL database).

## 4. Existing Vercel dashboard
Set these server-only environment variables in the linked existing project via Vercel dashboard or interactive `vercel env add` prompts (paste, never commit):
- MARKET_BRIEFS_SERVICE_URL=https://briefs.YOUR_EXISTING_DROPLET_HOST
- MARKET_BRIEFS_SERVICE_SECRET=the same dedicated service key from step 2
- MARKET_BRIEF_PUBLISHER_SECRET=a DIFFERENT random >=32-character secret for the publisher browser
The gateway sends only the dedicated service bearer over validated HTTPS, rejects redirects, uses no trading credentials, and keeps the DB private. Review and deploy the backend PR after the service is healthy. Visit /login normally, then /market-briefs/publisher in the automation browser. Choose Pair this browser while the PIN session is signed in. A short-lived, browser-bound request displays a high-entropy pairing ID. From the Mac, approve that exact ID via POST /api/market-briefs/pair/approve using the separate existing publisher credential header (read from its private local file, never expose value). In the same browser choose Check approval; the one-use pairing claims a scoped HttpOnly/SameSite Strict publisher cookie. Successful publisher-cookie activity renews its 30-day lifetime, and rotating the publisher secret invalidates all old publisher sessions and pending approvals. The cookie cannot authorize regular app/trading routes. Health check before each scheduling run. If unauthorized or storage unavailable, do not publish; after 30 days of inactivity or secret rotation pair the browser again. No scheduled task prompt contains plaintext credentials.

## 5. Mobile preview and safe end-to-end test
Update BullDesk preview (current runtime 1.1.0 already has native notification support), unlock PIN. Briefs enrolls automatically if existing notification permission is granted; the newspaper icon opens the per-phone alerts switch. Each PIN-authenticated phone automatically enrolls for Market Briefs when existing Android notification permission is granted unless its own switch was explicitly turned off. Each phone’s switch controls only that phone. All opted-in phone tokens receive the report once. Existing MCX registration remains untouched. No new native APK is required for this JS-only feature.
Check publisher health reports deviceRegistered true. Publish only a genuine report after explicit rollout approval; deliveries target independently opted-in phones in the separate Briefs registry, never the MCX registry. No test broadcast. Expo acceptance is not proof of OS delivery. Tap the notification after PIN lock and verify correct report/source. If notification status is unknown/pending, look up deterministic report ID; repeated POST does not send another notification. No automatic resend. The archive persists even when the device is not registered.
 
## API contract (unchanged)
GET /api/market-briefs?limit=30 or ?id=... is PIN-gated. POST /api/market-briefs/publish accepts scoped browser cookie (same origin only) or x-market-brief-publisher; GET same endpoint ?health=1, ?id=... or list. Browser console provides these operations. A report id is YYYY-MM-DD:kind (IST); kind one of pre-market, focus-sector, mcx-morning, post-market, mcx-evening, smart-money, weekly, monthly-expiry. JSON fields: id, kind, title, body, UTC ISO asOf, UTC ISO scheduledFor, sources [{label,url}], context (optional, pre-market: {focusSector: string or null, avoidSector: string or null, focusStocks: string[]}; MCX morning: {starredCalls: [{commodity,setup}]}, maximum two; all other reports omit context or use {}). Body must end with _Analysis, not advice._. Store only verified public market evidence, not credentials or personal trades. The narrowly scoped context permits 9:45 focus check and evening MCX follow-up. Smart Money is flow analysis only, no trade records, P&L scoring, or positions. Duplicate report IDs return prior status, not a replacement. Dedicated SQLite claim commits before push; an interrupted/ambiguous send remains pending or unknown and will not be automatically retried.


## Isolated service upgrade for device status
The status action uses the existing PIN-gated device POST and returns only an exact-token enrollment boolean. It never registers or unregisters a token. To upgrade an existing installation, stage reviewed service.py and test_service.py from the approved commit, run the complete local suite, verify the existing isolated unit and current source hash, then back up /opt/bulldesk-briefs/service.py privately. Stop only bulldesk-briefs.service, install reviewed service.py with root:root 0644, and start the same unit. Verify loopback health and HTTPS fail-closed/read-only health; test status via a synthetic token only (no push, no registration). On failure, stop only bulldesk-briefs, restore backed-up source, and start/check it. Preserve the existing SQLite directory, env credentials, Caddy configuration, and all other services. No reinstall of dependencies or Caddy reload is needed.

## Multi-phone service upgrade
The service migrates the existing single opted-in phone into a new independent Briefs registry exactly once, preserving reports. Per-token delivery records use token hashes only and aggregate counts; duplicate publication never retries an ambiguous send. The phone switch stores explicit OFF on that device, so relaunch/foreground cannot re-enable it. Automatic enrollment uses existing permission and never prompts. Each eligible phone independently enrolls after PIN unlock/foreground; disabled or stale tokens are removed individually, never from existing MCX alerts. Use the same isolated service upgrade/rollback procedure above; no Caddy or trading-service changes. Back up old source and, if necessary, use SQLite backup API for database backup. Rolling back old service code can only serve the legacy target, not all new phones; leave new registry state intact for the reviewed upgrade and do not publish during rollback.
