import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
const source=readFileSync(new URL("../app/lib/marketBriefPublisher.js",import.meta.url),"utf8");
const auth=await import("data:text/javascript;base64,"+Buffer.from(source).toString("base64"));
process.env.MARKET_BRIEF_PUBLISHER_SECRET="publisher-test-"+"a".repeat(64);
const origin="https://test.invalid";
function req({pin=false,originHeader=origin,header="",pair="",publisher="",body={}}={}){
 return{method:"POST",url:origin+"/api/market-briefs/pair/start",headers:new Headers({origin:originHeader,"x-market-brief-publisher":header}),cookies:{get:key=>({value:key==="app_session"?(pin?"pin":""):key===auth.pairCookieName?pair:key===auth.cookieName?publisher:""})},json:async()=>body};
}
const NextResponse={json:(body,opts={})=>{const cookies=[];return {body,status:opts.status??200,headers:opts.headers,cookies:{set:(...a)=>cookies.push(a)},written:cookies}}};
const calls=[];
let claimResult="pending";
const mocks={NextResponse,verifySession:async value=>value==="pin",SESSION_COOKIE:"app_session",...auth,
 startPublisherPair:async(...a)=>{calls.push(["start",...a]);return {ok:true}},
 approvePublisherPair:async(...a)=>{calls.push(["approve",...a]);return {ok:true,approved:true}},
 claimPublisherPair:async(...a)=>{calls.push(["claim",...a]);return {status:claimResult}},
};
function handler(path){
 const text=readFileSync(new URL("../app/api/market-briefs/pair/"+path+"/route.js",import.meta.url),"utf8").replace(/^import .*;$/gm,"").replace(/export /g,"");
 return new Function(...Object.keys(mocks),text+"\nreturn POST")(...Object.values(mocks));
}
const start=handler("start"),approve=handler("approve"),claim=handler("claim");
assert.equal((await start(req())).status,401);
assert.equal((await start(req({pin:true,originHeader:"https://evil.invalid"}))).status,403);
assert.equal(calls.length,0);
const created=await start(req({pin:true}));
assert.equal(created.status,200);
assert.equal(Object.keys(created.body).sort().join(","),"expiresIn,ok,pairId");
assert.equal(created.written[0][0],auth.pairCookieName);
const cookie=created.written[0][1],opts=created.written[0][2],proof=cookie.split(".")[1];
assert(opts.httpOnly&&opts.secure&&opts.sameSite==="strict"&&opts.maxAge===600);
assert.equal(opts.path,"/api/market-briefs/pair/claim");
assert.equal(calls[0][2],auth.proofHash(proof));
assert(!JSON.stringify(created.body).includes(proof));
const valid=process.env.MARKET_BRIEF_PUBLISHER_SECRET;
assert.equal((await approve(req({pin:true,publisher:auth.makeCookie(),body:{pairId:created.body.pairId}}))).status,401);
assert.equal((await approve(req({header:"wrong",body:{pairId:created.body.pairId}}))).status,401);
assert.equal((await approve(req({header:valid,body:{pairId:"invalid"}}))).status,400);
assert.equal((await approve(req({header:valid,body:{pairId:created.body.pairId}}))).status,200);
assert.equal((await claim(req({pair:cookie}))).status,401);
assert.equal((await claim(req({pin:true,pair:cookie,originHeader:"https://evil.invalid"}))).status,403);
assert.equal((await claim(req({pin:true,pair:"wrong"}))).status,400);
const waiting=await claim(req({pin:true,pair:cookie}));assert.equal(waiting.body.status,"pending");assert.equal(waiting.written.length,0);
claimResult="claimed";
const claimed=await claim(req({pin:true,pair:cookie}));assert.equal(claimed.body.status,"claimed");
assert(claimed.written.some(([name,value,opts])=>name===auth.cookieName&&auth.verifyPublisherCookie(req({publisher:value}))&&opts.httpOnly&&opts.path==="/api/market-briefs/publish"));
assert(claimed.written.some(([name,,opts])=>name===auth.pairCookieName&&opts.maxAge===0));
claimResult="invalid";
const reused=await claim(req({pin:true,pair:cookie}));assert.equal(reused.status,410);
assert(!reused.written.some(([name])=>name===auth.cookieName));
const response=NextResponse.json({});
auth.renewPublisher(response,req({publisher:auth.makeCookie()}));assert.equal(response.written.length,1);
const noCookie=NextResponse.json({});auth.renewPublisher(noCookie,req({header:valid}));assert.equal(noCookie.written.length,0);
const epoch=auth.publisherEpoch();const oldCookie=auth.makeCookie();process.env.MARKET_BRIEF_PUBLISHER_SECRET+="rotated";
assert.notEqual(auth.publisherEpoch(),epoch);assert(!auth.verifyPublisherCookie(req({publisher:oldCookie})));
console.log("Pair route PIN/origin/header/proof cookie, one-time claim, renewal and rotation checks passed");
