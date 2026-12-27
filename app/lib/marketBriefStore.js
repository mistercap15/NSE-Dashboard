import { normalize, validId, validToken } from "./marketBriefModel.mjs";
const prefix="bulldesk:brief:v1:";
const key=id=>prefix+"item:"+id;
const index=prefix+"index";
const device=prefix+"device";
const delivery=id=>prefix+"delivery:"+id;
export async function redis(...cmd) {
 const url=process.env.UPSTASH_REDIS_REST_URL, token=process.env.UPSTASH_REDIS_REST_TOKEN;
 if(!url||!token)throw Error("Market Briefs storage not configured");
 const u=new URL(url);if(u.protocol!=="https:")throw Error("Invalid storage URL");
 const res=await fetch(u,{method:"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(cmd),cache:"no-store",signal:AbortSignal.timeout(8000)});
 if(!res.ok)throw Error("Storage unavailable");
 const data=await res.json();if(data.error)throw Error("Storage command failed");return data.result;
}
const parse=v=>v?JSON.parse(v):null;
async function read(id){const r=parse(await redis("GET",key(id)));if(!r)return null;return {...r,delivery:parse(await redis("GET",delivery(id)))??{status:"unknown"}}}
export async function getReport(id){if(!validId(id))throw Error("Invalid report id");return read(id)}
export async function getReports(limit=30){const ids=await redis("ZREVRANGE",index,0,Math.min(90,Math.max(1,Math.trunc(limit)||30))-1);if(!ids.length)return [];const [reports,states]=await Promise.all([redis("MGET",...ids.map(key)),redis("MGET",...ids.map(delivery))]);return reports.map((value,i)=>{const report=parse(value);return report?{...report,delivery:parse(states[i])??{status:"unknown"}}:null}).filter(Boolean)}
export async function registerDevice(token){if(!validToken(token))throw Error("Invalid Expo token");await redis("SET",device,token);return{ok:true}}
export async function unregisterDevice(token){if(!validToken(token))throw Error("Invalid Expo token");await redis("EVAL","if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0",1,device,token);return{ok:true}}
export async function health(){await redis("PING");return{ok:true,deviceRegistered:Boolean(await redis("GET",device))}}
export async function publish(input){
 const r=normalize(input), now=new Date().toISOString();
 // A single transaction records the report and claims notification delivery.
 // A duplicate never retries an ambiguous send, which avoids repeat alerts.
 const claimed=await redis("EVAL","if redis.call('EXISTS',KEYS[1])==1 then return 0 end redis.call('SET',KEYS[1],ARGV[1]);redis.call('ZADD',KEYS[2],ARGV[2],ARGV[3]);redis.call('SET',KEYS[3],ARGV[4]);return 1",3,key(r.id),index,delivery(r.id),JSON.stringify({...r,createdAt:now}),Date.parse(r.scheduledFor),r.id,JSON.stringify({status:"pending",at:now}));
 if(!claimed){const prior=await read(r.id);return{ok:true,id:r.id,duplicate:true,delivery:prior.delivery}}
 let status={status:"unknown",at:now};
 try{
  const token=await redis("GET",device);
  if(!token)status={status:"no-device",at:now};
  else {
   const headers={"Content-Type":"application/json","Accept":"application/json"};
   if(process.env.EXPO_PUSH_ACCESS_TOKEN)headers.Authorization="Bearer "+process.env.EXPO_PUSH_ACCESS_TOKEN;
   const res=await fetch("https://exp.host/--/api/v2/push/send",{method:"POST",headers,body:JSON.stringify({to:token,title:"Market Briefs · "+r.title,body:"Your new briefing is ready. Tap to read.",sound:"default",channelId:"market-briefs",data:{screen:"/market-briefs",reportId:r.id}}),signal:AbortSignal.timeout(8000)});
   if(!res.ok)status={status:"rejected",at:now};
   else{const ticket=(await res.json()).data;status=ticket?.status==="ok"?{status:"accepted-by-expo",at:now,ticketId:ticket.id}:{status:"rejected",at:now};if(ticket?.details?.error==="DeviceNotRegistered")await unregisterDevice(token)}
  }
 }catch{status={status:"unknown",at:now}}
 await redis("SET",delivery(r.id),JSON.stringify(status));
 return{ok:true,id:r.id,duplicate:false,delivery:status}
}
