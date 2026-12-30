#!/usr/bin/env python3
"""Compare current last-trade snapshot with 1405/09/01 archive; no persistence."""
import csv, gzip, io, json, lzma, re, urllib.request
from datetime import datetime, timezone

INDEX = "https://raw.githubusercontent.com/alitamizi/tse-data/main/archive/index.md"
BASE = "https://raw.githubusercontent.com/alitamizi/tse-data/main/archive/"
HIST_DATE = "2026-11-22"  # 1405/09/01
LOW, HIGH = -22.0, -18.0
HEADERS = {"User-Agent": "IEA-exact-date-screen/1.0", "Cache-Control": "no-cache"}

def get(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()

def parse_num(v):
    if v is None: return None
    s = str(v).strip().replace(",", "").replace("٬", "").replace("٫", ".")
    s = s.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    try:
        n = float(s)
        return n if n > 0 else None
    except Exception:
        return None

def read_archive(day, suffix):
    raw = get(BASE + day + ".csv." + suffix)
    data = gzip.decompress(raw) if suffix == "gz" else lzma.decompress(raw)
    f = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="")
    reader = csv.DictReader(f)
    if not reader.fieldnames or "نماد" not in reader.fieldnames:
        raise RuntimeError(f"{day}: missing نماد column; headers={reader.fieldnames}")
    last = {}
    for row in reader:
        symbol = (row.get("نماد") or "").strip()
        if not symbol: continue
        tm = (row.get("زمان دریافت") or "").strip()
        price = parse_num(row.get("آخرین معامله"))
        if price is None:
            price = parse_num(row.get("قیمت پایانی"))
        if price is None: continue
        old = last.get(symbol)
        if old is None or tm >= old["time"]:
            last[symbol] = {"symbol": symbol, "price": price, "time": tm}
    return last

def main():
    index = get(INDEX).decode("utf-8")
    rows = re.findall(r"^\\s*- (20\\d{2}-\\d{2}-\\d{2}): \\[معاملات\\]\\((https://[^)]+)\\)", index, re.M)
    if not rows:
        # The index format may change; parse date and first transaction link on each line.
        for line in index.splitlines():
            m = re.search(r"(20\\d{2}-\\d{2}-\\d{2}).*?\\[معاملات\\]\\((https://[^)]+)\\)", line)
            if m: rows.append((m.group(1), m.group(2)))
    if not rows:
        raise RuntimeError("No trading archives found in index; index prefix=" + index[:500])
    current_day, current_url = rows[0]
    current_suffix = "gz" if current_url.endswith(".gz") else "xz"
    hist_match = next(((d,u) for d,u in rows if d == HIST_DATE), None)
    if hist_match is None:
        raise RuntimeError(f"Historical trading archive missing for {HIST_DATE}; dates={','.join(d for d,u in rows[:10])}")
    hist_suffix = "gz" if hist_match[1].endswith(".gz") else "xz"
    current = read_archive(current_day, current_suffix)
    historical = read_archive(HIST_DATE, hist_suffix)
    matched = []
    for symbol, cur in current.items():
        old = historical.get(symbol)
        if not old: continue
        change = (cur["price"] / old["price"] - 1) * 100
        if LOW <= change <= HIGH:
            matched.append({"symbol": symbol, "historical_date": HIST_DATE,
                            "historical_last_trade": old["price"],
                            "current_date": current_day, "current_last_trade": cur["price"],
                            "change_pct": round(change, 2),
                            "historical_snapshot_time": old["time"],
                            "current_snapshot_time": cur["time"]})
    matched.sort(key=lambda x: x["change_pct"])
    report = {"source": "alitamizi/tse-data TSETMC-derived minute archive (third-party; not direct official feed)",
              "executed_at_utc": datetime.now(timezone.utc).isoformat(),
              "historical_date_gregorian": HIST_DATE, "historical_date_jalali": "1405/09/01",
              "current_archive_date": current_day, "historical_symbols": len(historical),
              "current_symbols": len(current), "matched_symbols": len(matched),
              "target_band_pct": [LOW, HIGH], "matches": matched,
              "limitations": ["Archive snapshots are third-party TSETMC-derived records, not an independently audited official feed.",
                "Latest transaction price is the last recorded per-symbol snapshot in the archive; suspended/no-trade symbols may retain an earlier timestamp.",
                "Current-day archive may be marked in progress; timestamps are included for verification."]}
    print("EXACT_DATE_SCREEN_BEGIN")
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    print("EXACT_DATE_SCREEN_END")

if __name__ == "__main__":
    main()
