import { NextResponse } from "next/server";
import { loadPatterns } from "@/app/lib/patternSetups";

// Always run per request. Without this, Next 14 may prerender the route at
// build time (e.g. a build without the token) and serve that frozen answer.
export const dynamic = "force-dynamic";
export const revalidate = 0;

// PIN-gated by middleware.js (no public exception). Returns the latest
// precomputed chart-pattern snapshot. Never throws; an empty list carries a reason.
//
// Optional filters (exact, case-insensitive): ?stage=retest&direction=long
// Stages: forming | breakout | retest. Directions: long | short.

export async function GET(request) {
  const { searchParams } = new URL(request.url);
  const payload = await loadPatterns({
    stage: searchParams.get("stage") || "",
    direction: searchParams.get("direction") || "",
  });
  return NextResponse.json(payload, {
    headers: { "Cache-Control": "private, max-age=30" },
  });
}
