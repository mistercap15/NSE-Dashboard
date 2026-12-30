#!/usr/bin/env python3
"""Offline, allowlisted audit/package of existing NIFTY futures research data."""
import csv,json,hashlib,math,shutil,zipfile
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,date,timedelta
ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT/'data/exports'; OUT=SRC/'nifty_futures_research_20260927'
SPOT=Path('/Users/khilanpatel/Downloads/archive/NIFTY 50_15minute.csv')
def write(name,rows):
 if rows:
  with (OUT/name).open('w',newline='') as f:
   w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
def load(path):
 with path.open() as f:return list(csv.DictReader(f))
def main():
 OUT.mkdir(exist_ok=True)
 records=[json.loads(l) for l in (SRC/'.nifty_fut_oi.partial.jsonl').read_text().splitlines() if l.strip()]
 meta={r['contract']:r for r in records}
 # Exact allowlist: no environment, account, auth or credential files.
 shutil.copyfile(SRC/'.nifty_fut_oi.partial.jsonl',OUT/'contract_candle_checkpoint.jsonl')
 summaries={};sessions=[];contracts=[];enriched=[];rolls=[]
 for name,minutes in [('nifty_fut_15m_oi.csv',15),('nifty_fut_1h_oi.csv',60)]:
  shutil.copyfile(SRC/name,OUT/name);rows=load(SRC/name)
  times=[datetime.fromisoformat(r['timestamp']) for r in rows];group=defaultdict(list);bycontract=defaultdict(list)
  invalid=[];outside=[];zero=[];prev=None
  for i,(r,t) in enumerate(zip(rows,times)):
   group[t.date()].append(r);bycontract[r['contract']].append(r)
   o,h,l,c,v,oi=[float(r[k]) for k in ['open','high','low','close','volume','open_interest']]
   if not all(math.isfinite(x) for x in [o,h,l,c,v,oi]) or min(o,h,l,c)<=0 or h<max(o,c,l) or l>min(o,c,h) or min(v,oi)<0:invalid.append(r['timestamp'])
   minute=t.hour*60+t.minute
   if not 555<=minute<930:outside.append(r['timestamp'])
   if oi==0:zero.append(r['timestamp'])
   if minutes==15:
    m=meta.get(r['contract'],{})
    enriched.append({**r,'instrument_key':m.get('key',''),'expiry':m.get('expiry',''),'lot_size':'','lot_size_status':'not_retained_in_legacy_data','pre_2025_06_15_warning':t.date()<date(2025,6,15),'outside_regular_session':not 555<=minute<930})
    if prev and prev['contract']!=r['contract']:rolls.append({'last_timestamp':prev['timestamp'],'old_contract':prev['contract'],'first_timestamp':r['timestamp'],'new_contract':r['contract']})
    prev=r
  missing=0;full=0;allzero=[];grid=set(range(555,930,minutes))
  for d,rs in sorted(group.items()):
   got={datetime.fromisoformat(r['timestamp']).hour*60+datetime.fromisoformat(r['timestamp']).minute for r in rs}
   absent=sorted(grid-got);extra=sorted(got-grid);missing+=len(absent);full+=not absent
   if all(float(r['open_interest'])==0 for r in rs):allzero.append(str(d))
   sessions.append({'file':name,'date':str(d),'rows':len(rs),'missing_regular_bars':len(absent),'missing_times':';'.join(f'{x//60:02}:{x%60:02}' for x in absent),'extra_times':';'.join(f'{x//60:02}:{x%60:02}' for x in extra),'all_oi_zero':str(d) in allzero})
  summaries[name]={'rows':len(rows),'earliest':str(min(times)),'latest':str(max(times)),'observed_dates':len(group),'contracts':len(bycontract),'duplicate_timestamps':len(times)-len(set(times)),'out_of_order':sum(a>b for a,b in zip(times,times[1:])),'invalid_ohlcv_oi':invalid,'outside_regular_session':outside,'zero_oi_rows':len(zero),'all_zero_oi_dates':allzero,'missing_regular_slots_on_observed_dates':missing,'dates_with_full_regular_grid':full,'rows_before_2025_06_15':sum(t.date()<date(2025,6,15) for t in times)}
  if minutes==15:
   for sym,m in meta.items():
    rs=bycontract.get(sym,[])
    contracts.append({'contract':sym,'instrument_key':m['key'],'expiry':m['expiry'],'requested_from':m['win_from'],'requested_to':m['win_to'],'checkpoint_rows':len(m['candles']),'export_rows':len(rs),'first':min((r['timestamp'] for r in rs),default=''),'last':max((r['timestamp'] for r in rs),default=''),'lot_size':'','lot_size_status':'unknown'})
 write('contracts.csv',contracts);write('session_grid_validation.csv',sessions);write('rolls.csv',rolls);write('nifty_fut_15m_identified.csv',enriched)
 spot=load(SPOT) if SPOT.exists() else [];spotmap={r['date']:r for r in spot};comparisons=[]
 for r in enriched:
  if r['timestamp'] in spotmap:
   s=spotmap[r['timestamp']];basis=float(r['close'])-float(s['close'])
   comparisons.append({'timestamp':r['timestamp'],'contract':r['contract'],'futures_close':r['close'],'spot_close':s['close'],'basis_points':basis,'basis_percent':100*basis/float(s['close'])})
 write('futures_spot_comparison.csv',comparisons)
 fdates={r['date'] for r in enriched};sdates={r['date'][:10] for r in spot};lo=min(fdates);hi=max(fdates)
 confirmed=sorted(d for d in sdates-fdates if lo<=d<=hi)
 days=[];d=date.fromisoformat(lo)
 while d<=date.fromisoformat(hi):
  if d.weekday()<5 and str(d) not in fdates:days.append({'date':str(d),'status':'missing_vs_observed_spot' if str(d) in confirmed else 'weekday_absence_calendar_unverified'})
  d+=timedelta(days=1)
 write('absent_session_candidates.csv',days)
 raw_shift=[]
 for r in records:
  cs=r['candles'];bucket=Counter()
  for c in cs:
   t=datetime.fromisoformat(c[0]);bucket[(t.date(),t.hour,t.minute//15)]+=1
  raw_shift.append({'contract':r['contract'],'raw_rows':len(cs),'duplicate_15m_buckets':sum(v-1 for v in bucket.values() if v>1)})
 write('checkpoint_bucket_collisions.csv',raw_shift)
 other=load(SRC/'fut_oi.csv');nifty=[r for r in other if r['symbol'].upper() in ('NIFTY','NIFTY 50')]
 report={'probe':{'exit_code':1,'error':'No Upstox token found by existing downloader resolver; no API request made','plus_entitlement':'unverified','expired_download_stopped':True},'exports':summaries,'checkpoint_contracts':len(records),'empty_checkpoint_contracts':[{k:r[k] for k in ['contract','key','expiry','win_from','win_to']} for r in records if not r['candles']],'missing_sessions_vs_spot':confirmed,'absent_weekday_candidates':len(days),'spot_comparison':{'matched_bars':len(comparisons),'spot_source_sha256':hashlib.sha256(SPOT.read_bytes()).hexdigest() if spot else None,'min_basis':min((r['basis_points'] for r in comparisons),default=None),'max_basis':max((r['basis_points'] for r in comparisons),default=None)},'other_fut_oi':{'rows':len(other),'first':min(r['date'] for r in other),'last':max(r['date'] for r in other),'nifty_rows':len(nifty),'contract_identified':False},'lot_sizes':'not retained; cannot verify changes','calendar_limit':'Regular-grid diagnostics do not establish holiday/special-session schedules. Spot observed sessions provide partial independent evidence only.','five_minute_futures':'not available; no resampling from coarse bars','pre_2025_06_15':'User-reported vendor warning: quarantine older data pending independent verification; later data is not automatically certified.'}
 (OUT/'validation.json').write_text(json.dumps(report,indent=2)+'\n')
 print(json.dumps({k:v for k,v in report.items() if k!='exports'},indent=2))
 for name,s in summaries.items():print(name,json.dumps({k:v for k,v in s.items() if k not in ['outside_regular_session','invalid_ohlcv_oi']},indent=2),'outside',len(s['outside_regular_session']))
if __name__=='__main__':main()
