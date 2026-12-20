import { NextResponse } from "next/server";

// PIN-gated by middleware.js. Forwards to the droplet MCX control plane.
export const dynamic = "force-dynamic";
export const revalidate = 0;

function dropletBase() {
  return (process.env.MCX_DROPLET_URL || "").replace(/\/+$/, "");
}

function notConfigured() {
  return NextResponse.json(
    { configured: false, error: "MCX Droplet URL not configured" },
    { status: 503 },
  );
}

async function proxy(request, { params }) {
  const base = dropletBase();
  if (!base) return notConfigured();

  const secret = process.env.MCX_API_SECRET || "";
  const segments = Array.isArray(params?.path) ? params.path : [];
  const suffix = segments.map(encodeURIComponent).join("/");
  const url = new URL(request.url);
  const target = `${base}/api/mcx/${suffix}${url.search}`;

  const headers = { Accept: "application/json" };
  if (secret) headers.Authorization = `Bearer ${secret}`;
  const contentType = request.headers.get("content-type");
  if (contentType) headers["Content-Type"] = contentType;

  const init = { method: request.method, headers, cache: "no-store" };
  if (request.method !== "GET" && request.method !== "HEAD") {
    init.body = await request.text();
  }

  try {
    const upstream = await fetch(target, init);
    const text = await upstream.text();
    const outHeaders = { "Cache-Control": "private, no-store" };
    const ct = upstream.headers.get("content-type");
    if (ct) outHeaders["Content-Type"] = ct;
    return new NextResponse(text, { status: upstream.status, headers: outHeaders });
  } catch (err) {
    return NextResponse.json(
      { configured: true, error: "MCX droplet unreachable", detail: String(err?.message || err) },
      { status: 502 },
    );
  }
}

export { proxy as GET, proxy as POST };
