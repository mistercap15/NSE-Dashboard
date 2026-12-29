"use client";
import { useCallback, useEffect, useState } from "react";

const PUBLISH = "/api/market-briefs/publish";

export default function Publisher() {
 const [pairId,setPairId] = useState("");
 const [payload,setPayload] = useState("");
 const [id,setId] = useState("");
 const [mcxDate,setMcxDate] = useState("");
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
    setResult(data.deviceRegistered ? `Publisher authorized. ${data.deviceCount ?? 1} enrolled device(s).` : "Publisher authorized. No device enrolled.");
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
 // absent until the server confirms it; no credential entry is needed.
 useEffect(() => { void check(); }, [check]);

 async function startPair() {
  setBusy(true);
  try {
   const response = await fetch("/api/market-briefs/pair/start", { method: "POST", cache: "no-store" });
   const data = response.ok ? await response.json() : null;
   if (response.ok && data?.ok === true && typeof data.pairId === "string") {
    setPairId(data.pairId);
    setResult("Pairing requested. Approve this code once, then check approval.");
   } else {
    setPairId("");
    setResult(response.status === 401 ? "Sign in to the dashboard first, then pair this browser." : "Pairing unavailable. Retry.");
   }
  } catch { setResult("Pairing request failed. Retry."); }
  finally { setBusy(false); }
 }

 async function claimPair() {
  setBusy(true);
  try {
   const response = await fetch("/api/market-briefs/pair/claim", { method: "POST", cache: "no-store" });
   const data = response.ok ? await response.json() : null;
   if (response.ok && data?.status === "claimed") {
    setPairId("");
    await verify();
   } else if (response.ok && data?.status === "pending") {
    setResult("Waiting for approval.");
   } else {
    setPairId("");
    setResult(response.status === 401 ? "Sign in to the dashboard to finish pairing." : "Pairing code expired or unavailable. Start a new pairing.");
   }
  } catch { setResult("Could not check pairing. Retry."); }
  finally { setBusy(false); }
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
     <p>Pair this signed-in browser once. No credential needs to be pasted.</p>
     {!pairId ? <button disabled={busy} onClick={startPair}>Pair this browser</button> : (
      <div>
       <p>Pairing code (expires in 10 minutes)</p>
       <code id="pair-id" style={{overflowWrap:"anywhere"}}>{pairId}</code>
      </div>
     )}
     <button disabled={busy} onClick={claimPair}>Check approval</button>
    </>
   ) : (
    <>
     <p>Publisher authorized. Keep credentials out of report JSON. This private publisher session renews during normal use.</p>
     <button disabled={busy} onClick={() => run(PUBLISH)}>Read previous briefs</button>
     <label htmlFor="mcx-trade-date">MCX trade date (IST session)</label>
     <input id="mcx-trade-date" type="date" value={mcxDate} onChange={e => setMcxDate(e.target.value)} />
     <button disabled={busy || !mcxDate} onClick={() => run(PUBLISH + "?mcxTradeDate=" + encodeURIComponent(mcxDate))}>Read MCX trade results</button>
     <label htmlFor="report-id">Report ID</label>
     <input id="report-id" value={id} onChange={e => setId(e.target.value)} placeholder="YYYY-MM-DD:pre-market" />
     <button disabled={busy || !id} onClick={() => run(PUBLISH + "?id=" + encodeURIComponent(id))}>Look up report</button>
     <form onSubmit={e => { e.preventDefault(); void run(PUBLISH, { method: "POST", body: payload }); }} style={{ display: "grid", gap: 8 }}>
      <label htmlFor="report-json">Report JSON (including sources and context)</label>
      <textarea id="report-json" rows={16} style={{ width: "100%" }} value={payload} onChange={e => setPayload(e.target.value)} placeholder="Market report object only. Never paste credentials." />
      <button disabled={busy || !payload}>Publish report and notify enrolled devices</button>
     </form>
    </>
   )}
   <button disabled={busy} onClick={check}>Health check</button>
   <pre aria-live="polite" style={{ whiteSpace: "pre-wrap" }}>{result}</pre>
  </main>
 );
}
