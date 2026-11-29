import { NextResponse } from "next/server";
import { loadSmcSetups } from "@/app/lib/smcSetups";

// PIN-gated by middleware.js (no public exception). Returns the latest
// precomputed SMC snapshot. Never throws; an empty list carries a reason.

export async function GET() {
  const payload = await loadSmcSetups();
  return NextResponse.json(payload, {
    headers: { "Cache-Control": "private, max-age=30" },
  });
}
