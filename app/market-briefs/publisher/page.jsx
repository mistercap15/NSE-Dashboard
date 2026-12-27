"use client";
import { useState } from "react";
export default function Publisher(){
 const [secret,setSecret]=useState(""),[payload,setPayload]=useState(""),[id,setId]=useState(""),[result,setResult]=useState(""),[busy,setBusy]=useState(false);
 async function run(path,options){setBusy(true);try{const r=await fetch(path,{...options,cache:"no-store",headers:{"Content-Type":"application/json"}});setResult(r.status+" "+JSON.stringify(await r.json(),null,2));return r.ok}catch{setResult("Request failed. Look up report id before retrying.");return false}finally{setBusy(false)}}
 return <main style={{maxWidth:800,margin:"32px auto",padding:20,fontFamily:"system-ui"}}>
 <h1>Market Briefs Publisher</h1><p>Private publisher session lasts 30 days. Initial setup requires PIN login and the dedicated publisher secret. Do not put the secret in the report or share it.</p>
 <form onSubmit={async e=>{e.preventDefault();await run("/api/market-briefs/publisher-session",{method:"POST",body:JSON.stringify({secret})});setSecret("")}}>
 <label>Publisher credential <input type="password" autoComplete="current-password" value={secret} onChange={e=>setSecret(e.target.value)}/></label><button disabled={busy||!secret}>Authorize publisher</button></form>
 <button disabled={busy} onClick={()=>run("/api/market-briefs/publish?health=1")}>Health check</button>
 <button disabled={busy} onClick={()=>run("/api/market-briefs/publish")}>Read previous briefs</button>
 <label>Report ID <input value={id} onChange={e=>setId(e.target.value)} placeholder="YYYY-MM-DD:pre-market"/></label><button disabled={busy||!id} onClick={()=>run("/api/market-briefs/publish?id="+encodeURIComponent(id))}>Look up report</button>
 <form onSubmit={e=>{e.preventDefault();void run("/api/market-briefs/publish",{method:"POST",body:payload})}}>
 <label htmlFor="report-json">Report JSON (including sources and context)</label><textarea id="report-json" rows={16} style={{width:"100%"}} value={payload} onChange={e=>setPayload(e.target.value)}/>
 <button disabled={busy||!payload}>Publish report and notify enrolled device</button></form><pre aria-live="polite" style={{whiteSpace:"pre-wrap"}}>{result}</pre></main>
}
