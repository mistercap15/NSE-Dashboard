import { NextResponse } from "next/server";
import { verifyPublisher, renewPublisher } from "@/app/lib/marketBriefPublisher";
import { getReports,getReport,health,publish } from "@/app/lib/marketBriefStore";
import { normalize } from "@/app/lib/marketBriefModel.mjs";
export const dynamic="force-dynamic";
export const maxDuration=40;
const json=(body,status=200)=>NextResponse.json(body,{status,headers:{"Cache-Control":"private, no-store"}});
export async function GET(request){
 if(!verifyPublisher(request))return json({error:"Publisher authentication required"},401);
 try{const p=new URL(request.url).searchParams;return renewPublisher(json(p.get("health")?await health():p.get("id")?{report:await getReport(p.get("id"))}:{reports:await getReports(90)}),request)}catch{return json({error:"Storage unavailable"},503)}
}
export async function POST(request){
 if(!verifyPublisher(request))return json({error:"Publisher authentication required"},401);
 let input;
 try{const raw=await request.text();if(raw.length>35000)throw Error("Report too large");input=normalize(JSON.parse(raw))}catch{return json({error:"Invalid report payload"},400)}
 try{return renewPublisher(json(await publish(input)),request)}catch{return json({error:"Publication could not be confirmed; check report id before retrying"},503)}
}
