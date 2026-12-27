import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";
const secret=()=>process.env.MARKET_BRIEF_PUBLISHER_SECRET||"";
export const cookieName="market_brief_publisher";
export const pairCookieName="market_brief_pair";
const same=(a,b)=>{const A=Buffer.from(a),B=Buffer.from(b);return A.length===B.length&&timingSafeEqual(A,B)};
export function validSecret(v){const s=secret();return s.length>=32&&typeof v==="string"&&same(v,s)}
const sign=t=>createHmac("sha256",secret()).update("market-briefs:"+t).digest("hex");
export function makeCookie(){const t=Math.floor(Date.now()/1000)+30*86400;return t+"."+sign(t)}
export const publisherCookieOptions={httpOnly:true,secure:true,sameSite:"strict",path:"/api/market-briefs/publish",maxAge:30*86400};
export const pairCookieOptions={httpOnly:true,secure:true,sameSite:"strict",path:"/api/market-briefs/pair/claim",maxAge:600};
export function setPublisherCookie(response){response.cookies.set(cookieName,makeCookie(),publisherCookieOptions);return response}
export function sameOrigin(request){return request.headers.get("origin")===new URL(request.url).origin}
export function verifyPublisherCookie(request){
 const s=secret();if(s.length<32)return false;
 const parts=(request.cookies.get(cookieName)?.value||"").split(".");
 if(parts.length!==2)return false;
 const [t,mac]=parts;
 if(!t||!mac||!/^\d+$/.test(t)||Number(t)<=Date.now()/1000||!same(mac,sign(t)))return false;
 return request.method==="GET"||sameOrigin(request);
}
export function verifyPublisher(request){return validSecret(request.headers.get("x-market-brief-publisher"))||verifyPublisherCookie(request)}
// Only a valid scoped browser cookie renews on successful publisher activity.
export function renewPublisher(response,request){return verifyPublisherCookie(request)?setPublisherCookie(response):response}
export const validPairId=v=>typeof v==="string"&&/^[A-Za-z0-9_-]{43}$/.test(v);
export const proofHash=v=>createHash("sha256").update(v).digest("hex");
export function publisherEpoch(){if(secret().length<32)throw Error("Publisher not configured");return createHmac("sha256",secret()).update("market-brief-pair-epoch-v1").digest("hex")}
export function newPair(){return {pairId:randomBytes(32).toString("base64url"),proof:randomBytes(32).toString("base64url")}}
export function parsePairCookie(request){
 const parts=(request.cookies.get(pairCookieName)?.value||"").split(".");
 if(parts.length!==2||!parts.every(validPairId))return null;
 return {pairId:parts[0],proof:parts[1]};
}
