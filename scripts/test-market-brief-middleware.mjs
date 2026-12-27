import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
// Test middleware's actual control flow, replacing only Next and auth imports.
const source=readFileSync(new URL("../middleware.js",import.meta.url),"utf8").replace(/^import .*;$/gm,"").replace(/export /g,"");
const NextResponse={next:()=>({status:200}),json:(_,o)=>({status:o.status}),redirect:()=>({status:302})};
const middleware=new Function("NextResponse","verifySession","sessionToken","isRetiredTradingPath",source+"\nreturn middleware")(NextResponse,async token=>token==="valid",r=>r.headers.get("Authorization"),()=>false);
const req=(path,method="GET",token="")=>({nextUrl:{pathname:path,search:"",clone:()=>new URL("https://test.invalid"+path)},url:"https://test.invalid"+path,method,headers:new Headers({Authorization:token})});
assert.equal((await middleware(req("/login"))).status,200);
assert.equal((await middleware(req("/api/auth/login","POST"))).status,200);
assert.equal((await middleware(req("/api/upstox/callback"))).status,200);
assert.equal((await middleware(req("/api/market-briefs/publish","POST"))).status,200); // route itself must verify publisher cookie/header
assert.equal((await middleware(req("/market-briefs/publisher"))).status,200);
assert.equal((await middleware(req("/api/market-briefs/pair/approve","POST"))).status,200); // header-only handler separately verifies
assert.equal((await middleware(req("/api/market-briefs/pair/approve","GET"))).status,401);
for(const path of ["/api/market-briefs/pair/start","/api/market-briefs/pair/claim"])assert.equal((await middleware(req(path,"POST"))).status,401);
for(const path of ["/api/market-briefs","/api/market-briefs/device","/api/market-briefs/publisher-session","/api/mcx/mode"]){
 assert.equal((await middleware(req(path))).status,401);
 assert.equal((await middleware(req(path,"GET","valid"))).status,200);
}
const watcher=readFileSync(new URL("../app/components/AuthWatcher.js",import.meta.url),"utf8");
assert.match(watcher,/if \(pathname === "\/login" \|\| pathname === "\/market-briefs\/publisher"\) return;/);
console.log("PIN gate public paths and narrow publisher bypass passed");
