import { NextResponse } from "next/server";
import { verifySession,SESSION_COOKIE } from "@/app/lib/auth";
import { sameOrigin,parsePairCookie,proofHash,publisherEpoch,pairCookieName,pairCookieOptions,setPublisherCookie } from "@/app/lib/marketBriefPublisher";
import { claimPublisherPair } from "@/app/lib/marketBriefStore";
export const dynamic="force-dynamic";
export const maxDuration=40;
const json=(body,status=200)=>NextResponse.json(body,{status,headers:{"Cache-Control":"private, no-store"}});
export async function POST(request){
 if(!sameOrigin(request))return json({error:"Invalid origin"},403);
 if(!await verifySession(request.cookies.get(SESSION_COOKIE)?.value))return json({error:"PIN sign-in required"},401);
 const pair=parsePairCookie(request);
 if(!pair)return json({error:"No browser pairing"},400);
 try{
  const result=await claimPublisherPair(pair.pairId,proofHash(pair.proof),publisherEpoch());
  if(result?.status==="pending")return json({status:"pending"});
  const response=result?.status==="claimed"?setPublisherCookie(json({status:"claimed"})):json({error:"Pair expired or invalid"},410);
  response.cookies.set(pairCookieName,"",{...pairCookieOptions,maxAge:0});
  return response;
 }catch{return json({error:"Pairing unavailable"},503)}
}
