import { NextResponse } from "next/server";
import { registerDevice,unregisterDevice,getBriefDeviceStatus } from "@/app/lib/marketBriefStore";
import { validToken } from "@/app/lib/marketBriefModel.mjs";

export const dynamic="force-dynamic";
export const maxDuration=40;
const actions={enable:registerDevice,disable:unregisterDevice,status:getBriefDeviceStatus};

export async function POST(request){
 try{
  const body=await request.json();
  if(!validToken(body?.token)||!Object.hasOwn(actions,body?.action))return NextResponse.json({error:"Invalid registration"},{status:400});
  const result=await actions[body.action](body.token);
  if(body.action==="status"){
   if(result?.ok!==true||typeof result.enrolled!=="boolean")throw Error("Status unavailable");
   return NextResponse.json({ok:true,enrolled:result.enrolled},{headers:{"Cache-Control":"private, no-store"}});
  }
  return NextResponse.json(result,{headers:{"Cache-Control":"private, no-store"}});
 }catch{return NextResponse.json({error:"Registration unavailable"},{status:503})}
}
