import { NextResponse } from "next/server";
import { cookieName,makeCookie,validSecret } from "@/app/lib/marketBriefPublisher";
export const dynamic="force-dynamic";
// Default middleware requires valid PIN session, and the credential is distinct.
export async function POST(request){
 if(request.headers.get("origin")!==new URL(request.url).origin)return NextResponse.json({error:"Invalid origin"},{status:403});
 let body;
 try{body=await request.json()}catch{return NextResponse.json({error:"Invalid request"},{status:400})}
 if(!validSecret(body.secret))return NextResponse.json({error:"Unauthorized"},401);
 const out=NextResponse.json({ok:true},{headers:{"Cache-Control":"no-store"}});
 out.cookies.set(cookieName,makeCookie(),{httpOnly:true,secure:true,sameSite:"strict",path:"/api/market-briefs/publish",maxAge:30*86400});
 return out;
}
