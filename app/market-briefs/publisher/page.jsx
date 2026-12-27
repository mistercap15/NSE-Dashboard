"use client";
import { useCallback, useEffect, useState } from "react";

const PUBLISH = "/api/market-briefs/publish";

export default function Publisher() {
 const [secret,setSecret] = useState("");
 const [payload,setPayload] = useState("");
 const [id,setId] = useState("");
 const [result,setResult] = useState("");
 const [busy,setBusy] = useState(true);
 const [authorized,setAuthorized] = useState(false);

 const verify = useCallback(async () => {
  try {
   const response = await fetch(PUBLISH + "?health=1", { cache: "no-store" });
   const data = response.ok ? await response.json() : null;
   const valid = response.ok && data?.ok === true;
   setAuthorized(valid);
   if (valid) {
    setResult(data.deviceRegistered ? "Publisher authorized. Target device enrolled." : "Publisher authorized. No device enrolled.");
   } else {
    setPayload("");
    setId("");
    setResult(response.status === 401 ? "Publisher authorization required." : "Publisher health unavailable. Retry.");
   }
   return valid;
  } catch {
   setAuthorized(false);
   setPayload("");
   setId("");
   setResult("Publisher health unavailable. Retry.");
   return false;
  }
 }, []);

 const check = useCallback(async () => {
  setBusy(true);
  try { await verify(); } finally { setBusy(false); }
 }, [verify]);

 // A valid scoped cookie may exist after reload. The report editor remains
 // absent until the server confirms it; the credential never enters report JSON.
 useEffect(() => { void check(); }, [check]);

 async function authorize(event) {
  event.preventDefault();
  const credential = secret;
  setSecret("");
  setBusy(true);
  try {
   const response = await fetch("/api/market-briefs/publisher-session", {
    method: "POST", cache: "no-store", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ secret: credential }),
   });
   if (response.ok) await verify();
   else {
    setAuthorized(false);
    setResult("Authorization failed. Sign in to the dashboard and use the publisher credential.");
   }
  } catch {
   setAuthorized(false);
   setResult("Authorization request failed. Retry.");
  } finally { setBusy(false); }
 }

 async function run(path, options) {
  if (!authorized) return;
  setBusy(true);
  try {
   const response = await fetch(path, { ...options, cache: "no-store", headers: { "Content-Type": "application/json" } });
   if (response.status === 401) {
    setAuthorized(false);
    setPayload("");
    setId("");
    setResult("Publisher session expired. Authorize again.");
    return;
   }
   setResult(response.status + " " + JSON.stringify(await response.json(), null, 2));
  } catch { setResult("Request failed. Look up report ID before retrying."); }
  finally { setBusy(false); }
 }

 return (
  <main style={{ maxWidth: 800, margin: "32px auto", padding: 20, fontFamily: "system-ui", display: "grid", gap: 16 }}>
   <h1>Market Briefs Publisher</h1>
   {!authorized ? (
    <>
     <p>Sign in to the dashboard first. Paste the dedicated publisher credential only in the password field below.</p>
     <form onSubmit={authorize} style={{ display: "grid", gap: 8 }}>
      <label htmlFor="publisher-secret">Publisher credential</label>
      <input id="publisher-secret" type="password" autoComplete="current-password" value={secret} onChange={e => setSecret(e.target.value)} />
      <button disabled={busy || !secret}>Authorize publisher</button>
     </form>
    </>
   ) : (
    <>
     <p>Publisher authorized. Keep credentials out of report JSON. This private publisher session lasts 30 days.</p>
     <button disabled={busy} onClick={() => run(PUBLISH)}>Read previous briefs</button>
     <label htmlFor="report-id">Report ID</label>
     <input id="report-id" value={id} onChange={e => setId(e.target.value)} placeholder="YYYY-MM-DD:pre-market" />
     <button disabled={busy || !id} onClick={() => run(PUBLISH + "?id=" + encodeURIComponent(id))}>Look up report</button>
     <form onSubmit={e => { e.preventDefault(); void run(PUBLISH, { method: "POST", body: payload }); }} style={{ display: "grid", gap: 8 }}>
      <label htmlFor="report-json">Report JSON (including sources and context)</label>
      <textarea id="report-json" rows={16} style={{ width: "100%" }} value={payload} onChange={e => setPayload(e.target.value)} placeholder="Market report object only. Never paste credentials." />
      <button disabled={busy || !payload}>Publish report and notify enrolled device</button>
     </form>
    </>
   )}
   <button disabled={busy} onClick={check}>Health check</button>
   <pre aria-live="polite" style={{ whiteSpace: "pre-wrap" }}>{result}</pre>
  </main>
 );
}
