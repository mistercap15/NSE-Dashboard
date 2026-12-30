#!/usr/bin/env python3
"""Read-only Upstox cash history audit. Credentials remain in memory only."""
import csv,gzip,json,math,time,os,urllib.request,urllib.error,urllib.parse,calendar
from pathlib import Path
from datetime import date,datetime,timedelta
from collections import defaultdict,Counter
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'data/exports/nse_cash_coverage_20260927';RAW=OUT/'raw'
SYMS=['RELIANCE','HDFCBANK','INFY','ITC','TATASTEEL'];END=date(2026,9,26)
TOKEN=os.environ.get('UPSTOX_ANALYTICS_TOKEN','').strip()
if not TOKEN:
 for line in (ROOT/'.env.local').read_text().splitlines():
  k,sep,v=line.partition('=')
  if sep and k.strip()=='UPSTOX_ANALYTICS_TOKEN':TOKEN=v.strip().strip('\"').strip("'")
if not TOKEN:raise SystemExit('Missing analytics token')
RAW.mkdir(parents=True,exist_ok=True)
LOG=[]
def get(path,label):
 f=RAW/(label+'.json')
 if f.exists():return json.loads(f.read_text())
 url='https://api.upstox.com/'+path
 for attempt in range(5):
  req=urllib.request.Request(url,headers={'Authorization':'Bearer '+TOKEN,'Accept':'application/json','User-Agent':'Mozilla/5.0'},method='GET')
  try:
   with urllib.request.urlopen(req,timeout=40) as r: data=json.load(r)
   # Save market data payload only, never headers or credentials.
   f.write_text(json.dumps(data)+'\n');time.sleep(.45);return data
  except urllib.error.HTTPError as e:
   try:j=json.loads(e.read())
   except Exception:j={}
   codes=[x.get('errorCode') for x in j.get('errors',[])]
   if e.code in (401,403):raise SystemExit('Authentication/access rejected: HTTP '+str(e.code)+' codes '+str(codes))
   if e.code==429 or e.code>=500:time.sleep(2**attempt);continue
   data={'status':'request_error','http':e.code,'codes':codes};f.write_text(json.dumps(data));return data
  except (urllib.error.URLError,TimeoutError):time.sleep(2**attempt)
 raise SystemExit('Network retries exhausted for '+label)
def candles(data):return data.get('data',{}).get('candles',[]) if isinstance(data.get('data',{}),dict) else []
def write(name,rows,fields=None):
 with (OUT/name).open('w',newline='') as f:
  w=csv.DictWriter(f,fieldnames=fields or list(rows[0]));w.writeheader();w.writerows(rows)
def main():
 masterfile=RAW/'selected_instruments.json'
 if masterfile.exists():selected=json.loads(masterfile.read_text())
 else:
  req=urllib.request.Request('https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz',headers={'User-Agent':'Mozilla/5.0'})
  with urllib.request.urlopen(req,timeout=60) as r:master=json.loads(gzip.decompress(r.read()))
  selected={s:[{k:r.get(k) for k in ['instrument_key','trading_symbol','name','isin','segment','instrument_type']} for r in master if r.get('segment')=='NSE_EQ' and r.get('trading_symbol')==s] for s in SYMS}
  masterfile.write_text(json.dumps(selected,indent=2))
 summaries=[];sessions=[];sample=[];volume=[];requests=[]
 for sym in SYMS:
  matches=selected[sym]
  if len(matches)!=1:raise SystemExit('Ambiguous instrument match '+sym)
  key=matches[0]['instrument_key'];enc=urllib.parse.quote(key,safe='');allbars=[];daily={}
  for y in range(2021,2027):
   end=min(END,date(y,12,31))
   ds=get(f'v3/historical-candle/{enc}/days/1/{end}/{y}-01-01',f'{sym}_daily_{y}')
   for c in candles(ds):daily[c[0][:10]]=c
   for m in range(1,13):
    start=date(y,m,1)
    if start>END:break
    end=min(END,date(y,m,calendar.monthrange(y,m)[1]))
    data=get(f'v3/historical-candle/{enc}/minutes/5/{end}/{start}',f'{sym}_5m_{y}_{m:02}')
    cs=candles(data);allbars.extend(cs)
    requests.append({'symbol':sym,'from':str(start),'to':str(end),'rows':len(cs),'status':data.get('status'),'http':data.get('http','200'),'codes':str(data.get('codes',[]))})
   print(sym,y,'five_minute_rows_so_far',len(allbars),flush=True)
  by=defaultdict(list);bad=0;zero=0;negative=0;fractional=0;seen=Counter()
  for c in allbars:
   t=datetime.fromisoformat(c[0]);by[str(t.date())].append(c);seen[c[0]]+=1
   o,h,l,cl,v=map(float,c[1:6]);zero+=v==0;negative+=v<0;fractional+=not v.is_integer()
   bad+=not all(math.isfinite(x) for x in [o,h,l,cl,v]) or min(o,h,l,cl)<=0 or h<max(o,l,cl) or l>min(o,h,cl)
  absent=sorted(set(daily)-set(by));grid=set(range(555,930,5));missing=extra=0
  for day,cs in sorted(by.items()):
   stamps=[datetime.fromisoformat(c[0]) for c in cs];got={t.hour*60+t.minute for t in stamps};ms=sorted(grid-got);xs=sorted(got-grid);missing+=len(ms);extra+=len(xs)
   sessions.append({'symbol':sym,'date':day,'rows':len(cs),'missing_regular_slots':len(ms),'missing_times':';'.join(f'{x//60:02}:{x%60:02}' for x in ms),'extra_times':';'.join(f'{x//60:02}:{x%60:02}' for x in xs)})
   if day in daily:
    total=sum(float(c[5]) for c in cs);dv=float(daily[day][5]);volume.append({'symbol':sym,'date':day,'intraday_volume':total,'daily_volume':dv,'difference':total-dv})
  ordered=sorted(allbars,key=lambda c:c[0]);dates=sorted(by)
  chosen=set(dates[:1]+dates[-1:])
  for c in ordered:
   if c[0][:10] in chosen:sample.append(dict(zip(['symbol','instrument_key','timestamp','open','high','low','close','volume'],[sym,key,*c[:6]])))
  summaries.append({'symbol':sym,'instrument_key':key,'rows':len(allbars),'earliest':ordered[0][0] if ordered else None,'latest':ordered[-1][0] if ordered else None,'observed_sessions':len(by),'duplicate_rows':sum(v-1 for v in seen.values()),'invalid_ohlc':bad,'zero_volume_bars':zero,'negative_volume_bars':negative,'fractional_volume_bars':fractional,'missing_regular_slots_observed_days':missing,'extra_regular_grid_slots':extra,'daily_sessions_without_5m':absent,'pre_2022_rows':sum(c[0][:4]<'2022' for c in allbars)})
  (OUT/'coverage_measured.json').write_text(json.dumps({'status':'in_progress','stocks':summaries},indent=2)+'\n')
 write('sample_5minute.csv',sample);write('session_validation.csv',sessions);write('daily_volume_comparison.csv',volume);write('request_coverage.csv',requests)
 (OUT/'coverage_measured.json').write_text(json.dumps({'status':'completed','stocks':summaries,'scope':'current instrument keys, complete monthly requests 2021-01 through 2026-09-26','calendar_limit':'daily API observed sessions are the comparison baseline, not an independent exchange calendar'},indent=2)+'\n')
 print('COMPLETE',flush=True)
if __name__=='__main__':main()
