// Load the precomputed SMC setups snapshot from the private data repo.
// Trade levels are not stored in this public repository.
//
// Auth: SMC_DATA_GITHUB_TOKEN. Never log it, never put it in an error body.

const DEFAULT_REPO = "mistercap15/nse-data-mcp";
const DEFAULT_BRANCH = "smc-data";
const DEFAULT_PATH = "data/smc/smc_setups.json";
const DEFAULT_STALE_MIN = 90;
const CACHE_MS = 60 * 1000;

let CACHE = { key: null, at: 0, payload: null };

function config() {
  return {
    token: process.env.SMC_DATA_GITHUB_TOKEN || "",
    repo: process.env.SMC_DATA_REPO || DEFAULT_REPO,
    branch: process.env.SMC_DATA_BRANCH || DEFAULT_BRANCH,
    path: process.env.SMC_DATA_PATH || DEFAULT_PATH,
  };
}

function emptyPayload(reason, extra = {}) {
  return {
    version: 1,
    asof: null,
    generated: null,
    stale_after_min: DEFAULT_STALE_MIN,
    universe: null,
    counts: { ready: 0, watch: 0, active: 0, closed: 0 },
    setups: [],
    reason,
    ...extra,
  };
}

// NSE hours in IST. The refresh runs every 30 minutes inside this window and
// twice after the close, so "stale" means different things inside and outside it.
const IST_OFFSET_MS = 330 * 60 * 1000;
const SESSION_OPEN_MIN = 9 * 60 + 15;
const SESSION_END_MIN = 15 * 60 + 45; // a little past 15:30 for the post-close run
const CLOSE_MIN = 15 * 60 + 30;

function istParts(ms) {
  const d = new Date(ms + IST_OFFSET_MS);
  return { day: d.getUTCDay(), min: d.getUTCHours() * 60 + d.getUTCMinutes(), d };
}

// Epoch ms of the most recent weekday 15:30 IST at or before `now`.
export function lastCloseBefore(now) {
  const { d } = istParts(now);
  for (let back = 0; back < 8; back++) {
    const day = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - back));
    const dow = day.getUTCDay();
    if (dow === 0 || dow === 6) continue;
    const close = day.getTime() + CLOSE_MIN * 60 * 1000 - IST_OFFSET_MS;
    if (close <= now) return close;
  }
  return now;
}

export function isStale(generated, staleAfterMin = DEFAULT_STALE_MIN, now = Date.now()) {
  if (!generated) return true;
  const t = Date.parse(generated);
  if (!Number.isFinite(t)) return true;
  const { day, min } = istParts(now);
  const inSession = day >= 1 && day <= 5 && min >= SESSION_OPEN_MIN && min < SESSION_END_MIN;
  if (inSession) return now - t > staleAfterMin * 60 * 1000;
  // Evenings, nights and weekends nothing new is expected. The snapshot is only
  // stale if it predates the last close, i.e. the post-close run never landed.
  return t < lastCloseBefore(now);
}

export function scrub(text, token) {
  if (!text) return "";
  let out = String(text);
  if (token) out = out.split(token).join("[REDACTED]");
  return out.replace(/(token |bearer )[A-Za-z0-9_\-.=]{12,}/gi, "$1[REDACTED]");
}

export function normalizePayload(raw) {
  if (!raw || typeof raw !== "object") {
    return emptyPayload("The SMC snapshot was empty or unreadable.");
  }
  const setups = Array.isArray(raw.setups) ? raw.setups : [];
  const counts = raw.counts || {};
  return {
    version: raw.version || 1,
    asof: raw.asof || null,
    generated: raw.generated || null,
    stale_after_min: raw.stale_after_min || DEFAULT_STALE_MIN,
    universe: raw.universe ?? null,
    counts: {
      ready: counts.ready || 0,
      watch: counts.watch || 0,
      active: counts.active || 0,
      closed: counts.closed || 0,
    },
    setups,
    stale: isStale(raw.generated, raw.stale_after_min || DEFAULT_STALE_MIN),
    reason: raw.reason || null,
  };
}

async function fetchFromGithub({ token, repo, branch, path }) {
  const url = `https://api.github.com/repos/${repo}/contents/${path}?ref=${encodeURIComponent(branch)}`;
  const res = await fetch(url, {
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github.raw+json",
      "User-Agent": "nse-dashboard-smc",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    cache: "no-store",
  });
  if (res.status === 404) {
    return emptyPayload("No SMC snapshot has been published yet. Run the Refresh SMC setups workflow once.");
  }
  if (!res.ok) {
    const body = scrub(await res.text(), token).slice(0, 200);
    return emptyPayload(`Could not read the SMC snapshot (${res.status}).`, { detail: body || undefined });
  }
  const text = await res.text();
  try {
    return normalizePayload(JSON.parse(text));
  } catch {
    return emptyPayload("The SMC snapshot was not valid JSON.");
  }
}

export async function loadSmcSetups({ now = Date.now() } = {}) {
  const cfg = config();
  if (!cfg.token) {
    return emptyPayload(
      "SMC_DATA_GITHUB_TOKEN is not set on the server. Add it in Vercel and redeploy. See scripts/smc/README.md.",
    );
  }
  const key = `${cfg.repo}@${cfg.branch}:${cfg.path}`;
  if (CACHE.payload && CACHE.key === key && now - CACHE.at < CACHE_MS) {
    return { ...CACHE.payload, cached: true, stale: isStale(CACHE.payload.generated, CACHE.payload.stale_after_min, now) };
  }
  try {
    const payload = await fetchFromGithub(cfg);
    CACHE = { key, at: now, payload };
    return { ...payload, cached: false };
  } catch (err) {
    return emptyPayload(`Could not read the SMC snapshot. ${scrub(err?.message || "network error", cfg.token)}`);
  }
}

export function _resetSmcCache() {
  CACHE = { key: null, at: 0, payload: null };
}
