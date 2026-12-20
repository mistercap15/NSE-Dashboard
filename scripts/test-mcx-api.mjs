// Unit checks for the Next.js MCX proxy contract. Run: node scripts/test-mcx-api.mjs
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, "..", "app", "api", "mcx", "[...path]", "route.js"), "utf8");

let pass = 0, fail = 0;
const ok = (name, cond, detail = "") => {
  if (cond) { pass++; console.log(`  ok   ${name}`); }
  else { fail++; console.log(`  FAIL ${name} ${detail}`); }
};

ok("route is force-dynamic", src.includes('export const dynamic = "force-dynamic"'));
ok("503 payload when URL missing", src.includes('error: "MCX Droplet URL not configured"') && src.includes("configured: false"));
ok("forwards Bearer MCX_API_SECRET", src.includes("MCX_API_SECRET") && src.includes("Bearer"));
ok("forwards to /api/mcx/", src.includes("/api/mcx/"));
ok("exports GET and POST", src.includes("proxy as GET") && src.includes("proxy as POST"));
ok("does not crash on fetch failure", src.includes("MCX droplet unreachable") && src.includes("502"));

if (fail) {
  console.log(`\n${fail} failed, ${pass} passed`);
  process.exit(1);
}
console.log(`\n${pass} passed`);
