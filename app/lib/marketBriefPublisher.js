import { createHmac, timingSafeEqual } from "node:crypto";
const secret=()=>process.env.MARKET_BRIEF_PUBLISHER_SECRET||"";
export const cookieName="market_brief_publisher";
function same(a,b){const A=Buffer.from(a),B=Buffer.from(b);return A.length===B.length&&timingSafeEqual(A,B)}
export function validSecret(v){const s=secret();return s.length>=32&&typeof v==="string"&&same(v,s)}
function sign(t){return createHmac("sha256",secret()).update("market-briefs:"+t).digest("hex")}
export function makeCookie(){const t=Math.floor(Date.now()/1000)+30*86400;return t+"."+sign(t)}
export function verifyPublisher(request){
 if(validSecret(request.headers.get("x-market-brief-publisher")))return true;
 const s=secret();if(s.length<32)return false;
 const v=request.cookies.get(cookieName)?.value||"",[t,mac]=v.split(".");
 if(!t||!mac||!/^\d+$/.test(t)||Number(t)<=Date.now()/1000||!same(mac,sign(t)))return false;
 return request.method==="GET"||request.headers.get("origin")===new URL(request.url).origin;
}
