// Load the precomputed chart-pattern snapshot from the private data repo.
// Trade levels are not stored in this public repository.
//
// Auth: SMC_DATA_GITHUB_TOKEN (same token as /api/smc). Never log it.

import { isStale, scrub } from "./smcSetups.js";

const DEFAULT_REPO = "mistercap15/nse-data-mcp";
const DEFAULT_BRANCH = "smc-data";
const DEFAULT_PATH = "data/patterns/patterns.json";
// Daily bars. A snapshot from this morning stays usable through the session.
// After the close, isStale() requires a post-close generated time.
const DEFAULT_STALE_MIN = 480;
const CACHE_MS = 60 * 1000;

let CACHE = { key: null, at: 0, payload: null };

function config() {
  return {
    token: process.env.SMC_DATA_GITHUB_TOKEN || "",
    repo: process.env.SMC_DATA_REPO || DEFAULT_REPO,
    branch: process.env.SMC_DATA_BRANCH || DEFAULT_BRANCH,
    path: process.env.PATTERNS_DATA_PATH || DEFAULT_PATH,
  };
}

export function emptyPayload(reason, extra = {}) {
  return {
    asof: null,
    session_in_progress: null,
    generated: null,
    universe: null,
    n_hits: 0,
    runtime_s: null,
    stale_after_min: DEFAULT_STALE_MIN,
    filters: null,
    hits: [],
    sources: null,
    rejected_n: null,
    publish_note: null,
    stale: true,
    reason,
    ...extra,
  };
}

export function normalizePayload(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.hits)) {
    return emptyPayload("The patterns snapshot was empty or unreadable.");
  }
  const hits = raw.hits;
  const staleAfter = raw.stale_after_min || DEFAULT_STALE_MIN;
  return {
    asof: raw.asof || null,
    session_in_progress: raw.session_in_progress ?? null,
    generated: raw.generated || null,
    universe: raw.universe ?? null,
    n_hits: Number.isFinite(raw.n_hits) ? raw.n_hits : hits.length,
    runtime_s: raw.runtime_s ?? null,
    stale_after_min: staleAfter,
    filters: raw.filters || null,
    hits,
    sources: raw.sources || null,
    rejected_n: raw.rejected_n ?? null,
    publish_note: raw.publish_note || null,
    stale: isStale(raw.generated, staleAfter),
    reason: raw.reason || null,
  };
}

// stage and direction are exact, case-insensitive. Blank means no filter.
export function applyFilters(payload, { stage = "", direction = "" } = {}) {
  const stageQ = String(stage || "").trim().toLowerCase();
  const directionQ = String(direction || "").trim().toLowerCase();
  if (!stageQ && !directionQ) return payload;
  const hits = (payload.hits || []).filter((h) => {
    if (stageQ && String(h.stage || "").toLowerCase() !== stageQ) return false;
    if (directionQ && String(h.direction || "").toLowerCase() !== directionQ) return false;
    return true;
  });
  return {
    ...payload,
    hits,
    n_hits: hits.length,
    n_hits_total: payload.n_hits,
    query: { stage: stageQ || null, direction: directionQ || null },
  };
}

async function fetchFromGithub({ token, repo, branch, path }) {
  const url = `https://api.github.com/repos/${repo}/contents/${path}?ref=${encodeURIComponent(branch)}`;
  const res = await fetch(url, {
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github.raw+json",
      "User-Agent": "nse-dashboard-patterns",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    cache: "no-store",
  });
  if (res.status === 404) {
    return emptyPayload(
      "No patterns snapshot has been published yet. Run the Refresh SMC setups workflow once.",
    );
  }
  if (!res.ok) {
    const body = scrub(await res.text(), token).slice(0, 200);
    return emptyPayload(`Could not read the patterns snapshot (${res.status}).`, { detail: body || undefined });
  }
  const text = await res.text();
  try {
    return normalizePayload(JSON.parse(text));
  } catch {
    return emptyPayload("The patterns snapshot was not valid JSON.");
  }
}

async function loadRaw(now) {
  const cfg = config();
  if (!cfg.token) {
    return emptyPayload(
      "SMC_DATA_GITHUB_TOKEN is not set on the server. Add it in Vercel and redeploy. See scripts/patterns/README.md.",
    );
  }
  const key = `${cfg.repo}@${cfg.branch}:${cfg.path}`;
  if (CACHE.payload && CACHE.key === key && now - CACHE.at < CACHE_MS) {
    const staleAfter = CACHE.payload.stale_after_min || DEFAULT_STALE_MIN;
    return {
      ...CACHE.payload,
      cached: true,
      stale: isStale(CACHE.payload.generated, staleAfter, now),
    };
  }
  try {
    const payload = await fetchFromGithub(cfg);
    CACHE = { key, at: now, payload };
    return { ...payload, cached: false };
  } catch (err) {
    return emptyPayload(`Could not read the patterns snapshot. ${scrub(err?.message || "network error", cfg.token)}`);
  }
}

export async function loadPatterns({ stage = "", direction = "", now = Date.now() } = {}) {
  const payload = await loadRaw(now);
  return applyFilters(payload, { stage, direction });
}

export function _resetPatternCache() {
  CACHE = { key: null, at: 0, payload: null };
}
