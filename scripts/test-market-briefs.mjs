import assert from "node:assert/strict";
import { normalize,validToken } from "../app/lib/marketBriefModel.mjs";
const report={id:"2026-12-28:pre-market",kind:"pre-market",title:"Brief",body:"No clean setup.\n_Analysis, not advice._",asOf:"2026-12-28T03:00:00Z",scheduledFor:"2026-12-28T03:00:00Z",sources:[{label:"NSE",url:"https://nseindia.com"}],context:{focus:"none"}};
assert.deepEqual(normalize(report),report);
for(const input of [{...report,id:"wrong"},{...report,body:"no disclaimer"},{...report,scheduledFor:"2026-12-27T03:00:00Z"},{...report,sources:[{label:"bad",url:"http://bad.test"}]}])assert.throws(()=>normalize(input));
assert(validToken("ExponentPushToken[abcdefghijkl]"));assert(!validToken("not-a-token"));
console.log("Market Briefs model checks passed");
