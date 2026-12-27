import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
// In-memory Redis and Expo mock; deliberately no network or live credentials.
const model=new URL("../app/lib/marketBriefModel.mjs",import.meta.url).href;
const text=readFileSync(new URL("../app/lib/marketBriefStore.js",import.meta.url),"utf8").replace('"./marketBriefModel.mjs"',JSON.stringify(model));
const {publish,getReports,registerDevice,unregisterDevice,health}=await import("data:text/javascript;base64,"+Buffer.from(text).toString("base64"));
process.env.UPSTASH_REDIS_REST_URL="https://redis.test";process.env.UPSTASH_REDIS_REST_TOKEN="fake";
const kv=new Map(),z=new Map();let pushes=0;
global.fetch=async(url,init)=>{
 if(String(url).includes("exp.host")){pushes++;const data=JSON.parse(init.body);assert.equal(data.data.screen,"/market-briefs");assert.equal(data.channelId,"market-briefs");return{ok:true,json:async()=>({data:{status:"ok",id:"mock-ticket"}})}}
 const [cmd,...a]=JSON.parse(init.body);let result;
 if(cmd==="GET")result=kv.get(a[0])||null;
 else if(cmd==="MGET")result=a.map(k=>kv.get(k)||null);
 else if(cmd==="SET"){kv.set(a[0],a[1]);result="OK"}
 else if(cmd==="ZREVRANGE")result=[...z.entries()].sort((a,b)=>b[1]-a[1]).map(x=>x[0]);
 else if(cmd==="PING")result="PONG";
 else if(cmd==="EVAL"){
  if(a[1]===3){const [key,index,dk,report,score,id,ds]=a.slice(2);if(kv.has(key))result=0;else{kv.set(key,report);kv.set(dk,ds);z.set(id,score);result=1}}
  else{if(kv.get(a[2])===a[3])kv.delete(a[2]);result=1}
 }else throw Error(cmd);
 return{ok:true,json:async()=>({result})};
};
const payload={id:"2026-12-28:pre-market",kind:"pre-market",title:"Brief",body:"No clean setup.\n_Analysis, not advice._",asOf:"2026-12-28T03:00:00Z",scheduledFor:"2026-12-28T03:00:00Z",sources:[{label:"NSE",url:"https://nseindia.com"}],context:{focusSector:null,avoidSector:null,focusStocks:[]}};
assert(!(await health()).deviceRegistered);
await registerDevice("ExpoPushToken[abcdefghijk]");
assert((await health()).deviceRegistered);
assert.equal((await publish(payload)).delivery.status,"accepted-by-expo");
assert((await publish(payload)).duplicate);
assert.equal(pushes,1);
assert.equal((await getReports())[0].context.focusSector,null);
await unregisterDevice("ExpoPushToken[otherabcdef]");
assert((await health()).deviceRegistered);
await unregisterDevice("ExpoPushToken[abcdefghijk]");
assert(!(await health()).deviceRegistered);
assert.equal((await publish({...payload,id:"2026-12-28:focus-sector",kind:"focus-sector",context:{}})).delivery.status,"no-device");
assert.equal(pushes,1);
console.log("Mocked persistent publication, idempotency, device disable and retrieval passed");
