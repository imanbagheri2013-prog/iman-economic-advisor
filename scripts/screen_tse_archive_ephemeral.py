#!/usr/bin/env python3
"""Ephemeral full-market TSE archive prescreener; no disk/database writes."""
from __future__ import annotations
import csv, io, lzma, re, json, urllib.request, sys
from datetime import datetime, timezone
from collections import defaultdict

INDEX_URL = "https://raw.githubusercontent.com/alitamizi/tse-data/main/archive/index.md"
BASE = "https://raw.githubusercontent.com/alitamizi/tse-data/main/archive/"
UA = {"User-Agent": "IEA-ephemeral-screen/1.0", "Cache-Control": "no-cache"}
MIN_BARS = 60

def get(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def num(v):
    if v is None: return None
    s = str(v).strip().replace(",", "").replace("٬", "").replace("٫", ".")
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    s = s.translate(trans)
    try: return float(s)
    except: return None

def pick(row, *names):
    for n in names:
        v = row.get(n)
        if v not in (None, "", "-"): return v
    return None

def latest_per_symbol(raw, day):
    text = io.TextIOWrapper(io.BytesIO(lzma.decompress(raw)), encoding="utf-8-sig", newline="")
    reader = csv.DictReader(text)
    if not reader.fieldnames or "نماد" not in reader.fieldnames:
        raise ValueError(f"{day}: symbol column missing")
    last = {}
    for row in reader:
        sym = (row.get("نماد") or "").strip()
        if not sym: continue
        tm = (row.get("زمان دریافت") or "").strip()
        if sym not in last or tm >= last[sym].get("_tm", ""):
            close = num(pick(row, "قیمت پایانی", "آخرین معامله"))
            prev = num(pick(row, "قیمت دیروز"))
            if not close or close <= 0: continue
            last[sym] = {
                "_tm": tm, "date": day, "close": close, "last": num(pick(row, "آخرین معامله")),
                "prev": prev, "high": num(pick(row, "بیشترین")),
                "low": num(pick(row, "کمترین")), "volume": num(pick(row, "حجم معاملات")) or 0,
                "buy_real": num(pick(row, "حجم خرید حقیقی")) or 0,
                "sell_real": num(pick(row, "حجم فروش حقیقی")) or 0,
                "buy_real_n": num(pick(row, "تعداد خرید حقیقی")) or 0,
                "sell_real_n": num(pick(row, "تعداد فروش حقیقی")) or 0,
            }
    return last

def pct(a,b):
    return round((a/b-1)*100,2) if a is not None and b else None

def main():
    idx = get(INDEX_URL).decode("utf-8")
    days = sorted(set(re.findall(r"archive/(20\d{2}-\d{2}-\d{2})\.csv\.xz", idx)), reverse=True)
    days = days[:MIN_BARS]
    if len(days) < MIN_BARS:
        raise RuntimeError(f"Only {len(days)} daily trading archives listed; need {MIN_BARS}")
    hist = defaultdict(list)
    valid_days = []
    failed = []
    for day in reversed(days):
        try:
            raw = get(BASE + day + ".csv.xz")
            daily = latest_per_symbol(raw, day)
            if not daily: raise ValueError("empty daily snapshot")
            valid_days.append(day)
            for sym, bar in daily.items():
                hist[sym].append(bar)
        except Exception as e:
            failed.append({"day":day,"error":str(e)[:180]})
    if len(valid_days) < MIN_BARS:
        raise RuntimeError(f"Only {len(valid_days)} valid daily files; need {MIN_BARS}. Failed={failed[:3]}")
    scored=[]
    coverage=0
    for sym, bars in hist.items():
        # Bars are chronological; each archive contributes the final changed snapshot.
        if len(bars) < MIN_BARS: continue
        coverage += 1
        closes=[b["close"] for b in bars]
        latest=bars[-1]
        r1=pct(closes[-1],closes[-22])
        r3=pct(closes[-1],closes[-60])
        high60=max((b["high"] or b["close"]) for b in bars[-60:])
        dd60=pct(latest["close"],high60)
        recent=bars[-5:]; prior=bars[-10:-5]
        red_recent=sum(b["volume"] for b in recent if b["prev"] and b["close"]<b["prev"])
        red_prior=sum(b["volume"] for b in prior if b["prev"] and b["close"]<b["prev"])
        sell_reduced=red_prior>0 and red_recent<red_prior
        net5=sum(b["buy_real"]-b["sell_real"] for b in recent)
        buy5=sum(b["buy_real"] for b in recent); sell5=sum(b["sell_real"] for b in recent)
        real_ratio=(buy5/sell5) if sell5>0 else None
        vol20=sum(b["volume"] for b in bars[-20:])/20
        vol5=sum(b["volume"] for b in recent)/5
        prior5closes=closes[-6:-1]
        breakout=latest["close"]>max(prior5closes) if prior5closes else False
        # A first-pass candidate must have a deep 3m correction, a muted latest month,
        # weakening sell pressure, and positive 5-session real-person flow.
        core=(r3 is not None and r3<=-15 and dd60 is not None and dd60<=-20
              and r1 is not None and r1<=5 and sell_reduced and net5>0)
        if not core: continue
        score=0
        score += 20 if sell_reduced else 0
        score += 20 if net5>0 else 0
        score += 15 if real_ratio and real_ratio>=1.15 else 0
        score += 15 if vol5>=vol20 else 0
        score += 15 if breakout else 0
        score += 15 if r1>=-3 else 0
        scored.append({
          "symbol":sym,"close":latest["close"],"date":latest["date"],
          "return_1m_pct":r1,"return_3m_pct":r3,"below_60d_high_pct":dd60,
          "real_net_volume_5d":round(net5,0),"real_buy_sell_volume_ratio":round(real_ratio,3) if real_ratio else None,
          "red_day_volume_5d":round(red_recent,0),"red_day_volume_prev5d":round(red_prior,0),
          "volume_5d_avg":round(vol5,0),"volume_20d_avg":round(vol20,0),
          "breakout_above_previous_5_closes":bool(breakout),"score":score,
          "reversal_confirmed":bool(breakout and vol5>=vol20*1.2 and r1>=-3)
        })
    scored.sort(key=lambda x:(x["reversal_confirmed"],x["score"],x["real_net_volume_5d"]),reverse=True)
    report={
      "source":"alitamizi/tse-data daily archive (third-party TSETMC-derived; not official direct TSETMC)",
      "executed_at_utc":datetime.now(timezone.utc).isoformat(),
      "archive_days_requested":MIN_BARS,"archive_days_valid":len(valid_days),
      "first_day":valid_days[0],"last_day":valid_days[-1],
      "symbols_with_60_bars":coverage,"failed_days":failed,
      "technical_candidates":len(scored),"confirmed_reversal_count":sum(x["reversal_confirmed"] for x in scored),
      "top_candidates":scored[:30],
      "limitations":["Archive is third-party and not independently audited against official TSETMC.",
       "Rows are change-only intraday snapshots; daily bars use the final observed row per symbol and observed intraday extrema.",
       "No Codal fundamental validation is included in this technical prescreen.",
       "The 60-session return is an approximation to three trading months (not a full 63-session quarter). A 30-40% upside is not forecast or guaranteed; this screen does not estimate such a return."]
    }
    print("IEA_TSE_ARCHIVE_SCREEN_BEGIN")
    print(json.dumps(report,ensure_ascii=False,separators=(",",":")))
    print("IEA_TSE_ARCHIVE_SCREEN_END")
    if len(valid_days)<MIN_BARS: sys.exit(2)

if __name__=="__main__": main()
