import { NextResponse } from "next/server";
import { validSecret,validPairId,publisherEpoch } from "@/app/lib/marketBriefPublisher";
import { approvePublisherPair } from "@/app/lib/marketBriefStore";
export const dynamic="force-dynamic";
export const maxDuration=40;
const json=(body,status=200)=>NextResponse.json(body,{status,headers:{"Cache-Control":"private, no-store"}});
// No cookie or PIN substitutes for the dedicated Mac-side publisher header.
export async function POST(request){
 if(!validSecret(request.headers.get("x-market-brief-publisher")))return json({error:"Publisher authentication required"},401);
 try{
  const body=await request.json();
  if(!validPairId(body?.pairId))return json({error:"Invalid pair"},400);
  const result=await approvePublisherPair(body.pairId,publisherEpoch());
  return result?.approved===true?json({ok:true,approved:true}):json({error:"Pair unavailable"},404);
 }catch{return json({error:"Pair approval unavailable"},503)}
}
