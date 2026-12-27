export const kinds = ["pre-market","focus-sector","mcx-morning","post-market","mcx-evening","smart-money","weekly","monthly-expiry"];
const datePattern = /^\d{4}-\d{2}-\d{2}$/;
export const validId = id => typeof id === "string" && datePattern.test(id.split(":")[0]) && kinds.includes(id.split(":")[1]) && id.split(":").length === 2;
export function normalize(input) {
  if (!input || !validId(input.id) || input.id.split(":")[1] !== input.kind) throw Error("Invalid report id or kind");
  const {id,kind,title,body,asOf,scheduledFor}=input;
  if (typeof title!=="string" || !title.trim() || title.length>100 || typeof body!=="string" || !body.trim() || body.length>12000 || !body.trim().endsWith("_Analysis, not advice._")) throw Error("Invalid title, report body or disclaimer");
  for (const v of [asOf,scheduledFor]) if(typeof v!=="string"||!Number.isFinite(Date.parse(v))||!/Z$/.test(v)) throw Error("Timestamps must be UTC ISO strings");
  const date=new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date(scheduledFor));
  if(date!==id.split(":")[0])throw Error("Scheduled IST date differs from report id");
  if (!Array.isArray(input.sources) || !input.sources.length || input.sources.length>24) throw Error("Provide 1–24 sources");
  const sources = input.sources.map(s=>{if(!s||typeof s.label!=="string"||s.label.length>100||typeof s.url!=="string"||s.url.length>500||new URL(s.url).protocol!=="https:")throw Error("Invalid source");return {label:s.label,url:s.url}});
  const context=input.context??{};
  if(!context||typeof context!=="object"||Array.isArray(context))throw Error("Invalid report context");
  const shortText=v=>typeof v==="string"&&v.length>0&&v.length<=100;
  if(kind==="pre-market"){
    if(Object.keys(context).some(k=>!["focusSector","avoidSector","focusStocks"].includes(k)))throw Error("Unexpected focus context field");
    for(const k of ["focusSector","avoidSector"])if(context[k]!==undefined&&context[k]!==null&&!shortText(context[k]))throw Error("Invalid sector context");
    if(context.focusStocks!==undefined&&(!Array.isArray(context.focusStocks)||context.focusStocks.length>3||!context.focusStocks.every(shortText)))throw Error("Invalid focus stocks");
  }else if(kind==="mcx-morning"){
    if(Object.keys(context).some(k=>k!=="starredCalls"))throw Error("Unexpected MCX context field");
    const calls=context.starredCalls;
    if(calls!==undefined&&(!Array.isArray(calls)||calls.length>2||calls.some(c=>!c||typeof c!=="object"||Object.keys(c).some(k=>!["commodity","setup"].includes(k))||!["Gold Mini","Silver Mini","Crude Mini","Natgas Mini"].includes(c.commodity)||typeof c.setup!=="string"||c.setup.length>1000||!c.setup.trim())))throw Error("Invalid starred calls");
  }else if(Object.keys(context).length)throw Error("Context is only allowed for morning follow-up reports");
  return {id,kind,title:title.trim(),body:body.trim(),asOf,scheduledFor,sources,context};
}
export const validToken=token=>typeof token==="string" && /^(ExpoPushToken|ExponentPushToken)\[[A-Za-z0-9_-]{8,200}\]$/.test(token);
