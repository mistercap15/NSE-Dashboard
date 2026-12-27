import { NextResponse } from "next/server";
import { getReports, getReport } from "@/app/lib/marketBriefStore";
export const dynamic="force-dynamic";
export const maxDuration=40;
export async function GET(request) {
 try{
  const {searchParams:p}=new URL(request.url);
  const id=p.get("id");
  const result=id?await getReport(id):await getReports(Number(p.get("limit")||30)||30);
  return NextResponse.json(id?{report:result}:{reports:result},{status:id&&!result?404:200,headers:{"Cache-Control":"private, no-store"}});
 }catch{return NextResponse.json({error:"Market Briefs unavailable"},{status:503})}
}
