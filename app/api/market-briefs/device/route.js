import { NextResponse } from "next/server";
import { registerDevice,unregisterDevice } from "@/app/lib/marketBriefStore";
import { validToken } from "@/app/lib/marketBriefModel.mjs";
export const dynamic="force-dynamic";
export const maxDuration=40;
export async function POST(request){
 try{const body=await request.json();if(!validToken(body.token)||!["enable","disable"].includes(body.action))return NextResponse.json({error:"Invalid registration"},{status:400});return NextResponse.json(await (body.action==="enable"?registerDevice:unregisterDevice)(body.token))}catch{return NextResponse.json({error:"Registration unavailable"},{status:503})}
}
