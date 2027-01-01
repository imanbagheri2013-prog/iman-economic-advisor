#!/usr/bin/env python3
"""Local, live TSETMC adjusted-return screen. Run on the user's own Iran internet connection.

No third-party historical archive and no persistent database/cache are used.
Requires Python 3.11+ and tehran-stocks >=3.0.2 (capital-increase adjustment fix).
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import tehran_stocks as ts

HIST_DATE = "1405-09-01"  # 1 Azar 1405
END_DATE = "1405-10-09"   # Last trading session on/before requested 10 Dey (10 Dey 1405 is Friday)
LOW_PCT, HIGH_PCT = -22.0, -18.0
MAX_CONCURRENCY = 6
MIN_SUCCESS_RATE = 0.95
AUDIT_SYMBOLS = ("فولاژ", "فتوسا")

EXCLUDED_NAME = re.compile(
    r"صندوق|حق\s*تقدم|اوراق|اختیار|گواهی|اسناد\s*خزانه|ETF",
    re.IGNORECASE,
)
DIGITS = re.compile(r"\d")


def jalali_index_strings(df):
    # The SDK returns JalaliDatetimeIndex when jalali=True.
    return [str(x).replace("/", "-")[:10] for x in df.index]


def is_common_share_candidate(item) -> bool:
    """Conservative first-pass exclusion of obvious non-common instruments."""
    symbol = str(getattr(item, "symbol", "") or "").strip()
    name = str(getattr(item, "name", "") or "").strip()
    isin = str(getattr(item, "isin", "") or "").strip().upper()
    if not symbol or not isin.startswith("IRO1"):
        return False
    if EXCLUDED_NAME.search(name):
        return False
    # Numeric suffixes such as 2/3 are valid TSETMC board/market identifiers;
    # do not exclude a common share merely because its displayed symbol has digits.
    if symbol.endswith(("ح", "ض")):
        return False
    return True


async def fetch_one(client, item, sem):
    async with sem:
        symbol = str(item.symbol).strip()
        bars = await client.prices.history(
            item.ins_code,
            start=HIST_DATE,
            end=END_DATE,
            adjusted=True,
        )
        if not bars:
            return symbol, None, "empty history"
        df = ts.to_dataframe(bars, jalali=True, index_by_date=True)
        if df is None or df.empty or "close" not in df.columns:
            return symbol, None, "empty dataframe"
        dates = jalali_index_strings(df)
        rows = {}
        for idx, date_text in enumerate(dates):
            try:
                close = float(df.iloc[idx]["close"])
            except (TypeError, ValueError, KeyError):
                continue
            if close > 0:
                rows[date_text] = close
        hist = rows.get(HIST_DATE)
        end = rows.get(END_DATE)
        if hist is None:
            return symbol, None, f"missing {HIST_DATE}"
        if end is None:
            return symbol, None, f"missing {END_DATE}"
        pct = (end / hist - 1.0) * 100.0
        return symbol, {
            "symbol": symbol,
            "historical_close_irr_adjusted": round(hist, 2),
            "end_close_irr_adjusted": round(end, 2),
            "historical_close_toman": round(hist / 10, 2),
            "end_close_toman": round(end / 10, 2),
            "return_pct": round(pct, 2),
            "isin": getattr(item, "isin", ""),
            "sector": getattr(item, "sector_name", ""),
        }, None


async def main():
    started = datetime.now(timezone.utc).isoformat()
    async with ts.AsyncClient(max_concurrency=MAX_CONCURRENCY) as client:
        # One bulk TSETMC market-watch call to enumerate active market instruments.
        watch = await client.market.watch()
        universe = [x for x in watch if is_common_share_candidate(x)]
        print(f"Market watch received: {len(watch)}; IRO1 common-share candidates after exclusions: {len(universe)}")
        if len(universe) < 500:
            raise RuntimeError(
                f"Universe too small ({len(universe)}); refusing to screen a partial market."
            )

        sem = asyncio.Semaphore(MAX_CONCURRENCY)
        tasks = [fetch_one(client, item, sem) for item in universe]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    records, errors = [], []
    for item, result in zip(universe, results):
        if isinstance(result, Exception):
            errors.append({"symbol": getattr(item, "symbol", ""), "error": str(result)})
            continue
        symbol, row, err = result
        if row:
            records.append(row)
        elif err:
            errors.append({"symbol": symbol, "error": err})

    success_rate = len(records) / max(len(universe), 1)
    if success_rate < MIN_SUCCESS_RATE:
        print("HISTORY_ERROR_SAMPLE=" + json.dumps(errors[:20], ensure_ascii=False, indent=2))
        raise RuntimeError(
            f"Only {success_rate:.1%} of the screened universe returned both exact dates "
            f"({len(records)}/{len(universe)}). Refusing to publish candidates."
        )

    matches = sorted(
        [r for r in records if LOW_PCT <= r["return_pct"] <= HIGH_PCT],
        key=lambda r: r["return_pct"],
    )
    by_symbol = {r["symbol"]: r for r in records}
    audit = {s: by_symbol.get(s) for s in AUDIT_SYMBOLS}
    report = {
        "status": "complete",
        "source": "TSETMC live API via tehran-stocks SDK on this laptop's internet connection",
        "started_at_utc": started,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "historical_date_jalali": HIST_DATE,
        "requested_end_date_jalali": "1405-10-10",
        "actual_end_trading_date_jalali": END_DATE,
        "price_basis": "backward-adjusted daily close; includes dividend/capital-increase adjustments; end date is last trading session on/before requested date",
        "units": "IRR in raw fields; Toman fields are IRR / 10",
        "universe_count_after_conservative_exclusions": len(universe),
        "success_count": len(records),
        "success_rate_pct": round(success_rate * 100, 2),
        "error_count": len(errors),
        "target_return_pct": [LOW_PCT, HIGH_PCT],
        "match_count": len(matches),
        "matches": matches,
        "validation_symbols": audit,
        "errors_sample": errors[:30],
        "limitations": [
            "The universe is the live TSETMC market-watch response, not a third-party archive.",
            "Only obvious funds, rights, derivatives and contract-like symbols are excluded by metadata/name heuristics; inspect any ambiguous security before trading.",
            "A result is not published unless at least 95% of the screened universe has both exact-date adjusted closes.",
        ],
    }
    out = Path("exact_date_screen_live.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nSaved: {out.resolve()}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print(f"SCREEN_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
