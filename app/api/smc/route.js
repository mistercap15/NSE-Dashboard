import { NextResponse } from "next/server";
import { loadSmcSetups } from "@/app/lib/smcSetups";

// Always run per request. Without this, Next 14 may prerender the route at
// build time (e.g. a build without the token) and serve that frozen answer.
export const dynamic = "force-dynamic";
export const revalidate = 0;

// PIN-gated by middleware.js (no public exception). Returns the latest
// precomputed SMC snapshot. Never throws; an empty list carries a reason.

export async function GET() {
  const payload = await loadSmcSetups();
  return NextResponse.json(payload, {
    headers: { "Cache-Control": "private, max-age=30" },
  });
}
