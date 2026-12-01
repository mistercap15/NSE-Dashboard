// Unit checks for GET /api/patterns helpers. Run: npm run test:patterns-api
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const { applyFilters, normalizePayload, emptyPayload } = await import(
  join(here, "..", "app", "lib", "patternSetups.js")
);
const { isStale, scrub } = await import(join(here, "..", "app", "lib", "smcSetups.js"));

let pass = 0, fail = 0;
const ok = (name, cond, detail = "") => {
  if (cond) { pass++; console.log(`  ok   ${name}`); }
  else { fail++; console.log(`  FAIL ${name} ${detail}`); }
};

const raw = {
  asof: "2026-12-01",
  session_in_progress: true,
  generated: "2026-11-30T16:53:00+05:30",
  universe: 218,
  n_hits: 2,
  runtime_s: 62.4,
  stale_after_min: 480,
  filters: { lookback: 252 },
  hits: [
    {
      symbol: "HAVELLS", pattern: "W / double bottom", direction: "long", stage: "retest",
      neckline: 1138.7, target: 1270.25, invalidation: 994.34, last_close: 1121,
      rr: 1.18, start: "2026-09-30", end: "2026-10-27", quality: 83.1,
      notes: "bottoms", breakout_date: "2026-11-09", points: { kind: "W" },
    },
    {
      symbol: "SUPREMEIND", pattern: "M / double top", direction: "short", stage: "retest",
      neckline: 3270, target: 2858.05, invalidation: 3724.57, last_close: 3305,
      rr: 1.07, quality: 99,
    },
  ],
  publish_note: "v1 publish filter: no forming flags",
};

const norm = normalizePayload(raw);
ok("normalize keeps HAVELLS neckline and rr", norm.hits[0].neckline === 1138.7 && norm.hits[0].rr === 1.18);
ok("normalize keeps points", norm.hits[0].points.kind === "W");
ok(
  "a morning snapshot is fresh through the afternoon",
  isStale("2026-12-01T09:20:00+05:30", 480, Date.parse("2026-12-01T15:00:00+05:30")) === false,
);
ok(
  "a pre-close snapshot is stale after the close",
  isStale("2026-12-01T10:00:00+05:30", 480, Date.parse("2026-12-01T18:00:00+05:30")) === true,
);

const both = applyFilters(norm, { stage: "Retest", direction: "LONG" });
ok("stage and direction filter is case-insensitive", both.n_hits === 1 && both.hits[0].symbol === "HAVELLS");
ok("filter reports the unfiltered count", both.n_hits_total === 2 && both.query.direction === "long");
ok("unfiltered payload is unchanged", applyFilters(norm, {}).n_hits === 2 && !applyFilters(norm, {}).query);

const none = applyFilters(norm, { stage: "forming" });
ok("unknown stage match returns an empty hit list", none.n_hits === 0 && none.hits.length === 0);

const empty = normalizePayload(null);
ok("null payload has a reason and empty hits", empty.hits.length === 0 && !!empty.reason);
ok("empty helper names the reason", emptyPayload("missing").reason === "missing");

const token = "ghp_abcdefghijklmnopqrstuvwxyz123456";
ok("scrub removes an exact token", !scrub(`boom ${token} error`, token).includes(token));

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
