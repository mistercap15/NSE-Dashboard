import { NextResponse } from "next/server";
import { verifySession,SESSION_COOKIE } from "@/app/lib/auth";
import { sameOrigin,newPair,proofHash,publisherEpoch,pairCookieName,pairCookieOptions } from "@/app/lib/marketBriefPublisher";
import { startPublisherPair } from "@/app/lib/marketBriefStore";
export const dynamic="force-dynamic";
export const maxDuration=40;
const json=(body,status=200)=>NextResponse.json(body,{status,headers:{"Cache-Control":"private, no-store"}});
export async function POST(request){
 if(!sameOrigin(request))return json({error:"Invalid origin"},403);
 if(!await verifySession(request.cookies.get(SESSION_COOKIE)?.value))return json({error:"PIN sign-in required"},401);
 try{
  const pair=newPair();
  const result=await startPublisherPair(pair.pairId,proofHash(pair.proof),publisherEpoch());
  if(!result?.ok)return json({error:"Pairing unavailable. Retry after existing codes expire."},429);
  const response=json({ok:true,pairId:pair.pairId,expiresIn:600});
  response.cookies.set(pairCookieName,pair.pairId+"."+pair.proof,pairCookieOptions);
  return response;
 }catch{return json({error:"Pairing unavailable"},503)}
}
