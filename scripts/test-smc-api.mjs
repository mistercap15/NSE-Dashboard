// Unit checks for GET /api/smc helpers. Run: npm run test:smc-api
import { cpSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const tmp = join(here, ".smc-api.tmp.mjs");
cpSync(join(here, "..", "app", "lib", "smcSetups.js"), tmp);
process.on("exit", () => { try { rmSync(tmp); } catch {} });

const { isStale, lastCloseBefore, scrub, normalizePayload } = await import(tmp);

let pass = 0, fail = 0;
const ok = (name, cond, detail = "") => {
  if (cond) { pass++; console.log(`  ok   ${name}`); }
  else { fail++; console.log(`  FAIL ${name} ${detail}`); }
};

// Mon 30 Nov 2026 is a weekday; Sat 28 / Sun 29 Nov are the weekend.
ok("fresh in session is not stale", isStale("2026-11-30T11:00:00+05:30", 90, Date.parse("2026-11-30T11:30:00+05:30")) === false);
ok("91 minutes in session is stale", isStale("2026-11-30T10:52:19+05:30", 90, Date.parse("2026-11-30T12:24:00+05:30")) === true);
ok("10:52 snapshot at 4:46 PM is stale (post-close run missing)", isStale("2026-11-30T10:52:19+05:30", 90, Date.parse("2026-11-30T16:46:00+05:30")) === true);
ok("post-close snapshot is fresh all evening", isStale("2026-11-30T16:53:00+05:30", 90, Date.parse("2026-11-30T23:30:00+05:30")) === false);
ok("post-close snapshot is fresh before next open", isStale("2026-11-30T16:53:00+05:30", 90, Date.parse("2026-12-01T09:10:00+05:30")) === false);
ok("Friday EOD snapshot is fresh on Sunday", isStale("2026-11-27T16:53:00+05:30", 90, Date.parse("2026-11-29T17:31:00+05:30")) === false);
ok("Thursday snapshot is stale on Sunday", isStale("2026-11-26T16:53:00+05:30", 90, Date.parse("2026-11-29T17:31:00+05:30")) === true);
ok("last close before Sunday is Friday 15:30 IST", lastCloseBefore(Date.parse("2026-11-29T17:31:00+05:30")) === Date.parse("2026-11-27T15:30:00+05:30"));
ok("missing generated is stale", isStale(null) === true);

ok("scrub removes an exact token", scrub("boom ghp_abcdefghijklmnopqrstuvwxyz123456 error", "ghp_abcdefghijklmnopqrstuvwxyz123456").includes("[REDACTED]"));
ok("scrub does not leave the token", !scrub("boom ghp_abcdefghijklmnopqrstuvwxyz123456 error", "ghp_abcdefghijklmnopqrstuvwxyz123456").includes("ghp_abcdefghijklmnopqrstuvwxyz123456"));

const norm = normalizePayload({
  version: 1,
  asof: "2026-11-27",
  generated: "2026-11-29T14:11:18+05:30",
  stale_after_min: 90,
  universe: 218,
  counts: { ready: 0, watch: 2 },
  setups: [{ symbol: "GODREJCP", status: "watch", in_zone: false }],
});
ok("normalize keeps bool in_zone", norm.setups[0].in_zone === false);
ok("normalize fills missing count keys", norm.counts.active === 0 && norm.counts.closed === 0);
ok("normalize flags stale for an old stamp", norm.stale === true);

const empty = normalizePayload(null);
ok("null payload has a reason and empty setups", empty.setups.length === 0 && !!empty.reason);

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
