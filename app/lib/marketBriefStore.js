import { normalize,validId,validToken } from "./marketBriefModel.mjs";
// Dedicated HTTPS gateway to the standalone SQLite service. Never use MCX
// or other trading origins/credentials and never forward client PIN tokens.
async function call(path,method="GET",body){
 const raw=process.env.MARKET_BRIEFS_SERVICE_URL,secret=process.env.MARKET_BRIEFS_SERVICE_SECRET;
 if(!raw||!secret||secret.length<32)throw Error("Market Briefs service not configured");
 const url=new URL(raw);
 if(url.protocol!=="https:"||url.username||url.password||url.search||url.hash)throw Error("Invalid Market Briefs service URL");
 const base=raw.replace(/\/+$/,"");
 const response=await fetch(base+path,{method,headers:{Authorization:"Bearer "+secret,"Content-Type":"application/json",Accept:"application/json"},body:body===undefined?undefined:JSON.stringify(body),cache:"no-store",redirect:"error",signal:AbortSignal.timeout(25000)});
 if(!response.ok)throw Error("Market Briefs service unavailable");
 return response.json();
}
export async function getReport(id){if(!validId(id))throw Error("Invalid report id");return (await call("/report?id="+encodeURIComponent(id))).report}
export async function getReports(limit=30){return (await call("/reports?limit="+Math.min(90,Math.max(1,Math.trunc(limit)||30)))).reports}
export async function registerDevice(token){if(!validToken(token))throw Error("Invalid Expo token");return call("/device","POST",{token,action:"enable"})}
export async function unregisterDevice(token){if(!validToken(token))throw Error("Invalid Expo token");return call("/device","POST",{token,action:"disable"})}
export async function getBriefDeviceStatus(token){if(!validToken(token))throw Error("Invalid Expo token");return call("/device","POST",{token,action:"status"})}
export async function health(){return call("/health")}
export async function publish(input){return call("/publish","POST",normalize(input))}

export async function startPublisherPair(pairId,proofHash,epoch){return call("/pair/start","POST",{pairId,proofHash,epoch})}
export async function approvePublisherPair(pairId,epoch){return call("/pair/approve","POST",{pairId,epoch})}
export async function claimPublisherPair(pairId,proofHash,epoch){return call("/pair/claim","POST",{pairId,proofHash,epoch})}
