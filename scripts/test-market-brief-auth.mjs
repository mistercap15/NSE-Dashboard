
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
const text=readFileSync(new URL("../app/lib/marketBriefPublisher.js",import.meta.url),"utf8");
const {verifyPublisher,makeCookie,validSecret}=await import("data:text/javascript;base64,"+Buffer.from(text).toString("base64"));
process.env.MARKET_BRIEF_PUBLISHER_SECRET="test-publisher-secret-only-abcdefghijklmnopqrstuvwxyz";
const req=(method="GET",header="",cookie="",origin="")=>({method,url:"https://test.invalid/api/market-briefs/publish",headers:new Headers({"x-market-brief-publisher":header,origin}),cookies:{get:()=>({value:cookie})}});
assert(!verifyPublisher(req()));
assert(!verifyPublisher(req("POST","wrong")));
assert(validSecret(process.env.MARKET_BRIEF_PUBLISHER_SECRET));
assert(verifyPublisher(req("POST",process.env.MARKET_BRIEF_PUBLISHER_SECRET)));
const cookie=makeCookie();
assert(verifyPublisher(req("GET","",cookie)));
assert(verifyPublisher(req("POST","",cookie,"https://test.invalid")));
assert(!verifyPublisher(req("POST","",cookie,"https://evil.invalid")));
process.env.MARKET_BRIEF_PUBLISHER_SECRET+="rotated";
assert(!verifyPublisher(req("GET","",cookie)));
console.log("Publisher credential, cookie scope, CSRF and rotation checks passed");
