"""Enrich full-market TSETMC mirror with daily bars and individual/legal flow history.

The script is intentionally fail-closed: it refuses to publish a partially
enriched snapshot when fewer than the configured share of cash instruments
have adequate history.
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

INPUT = Path("data/iran_market_live.json")
MIN_DAILY_BARS = int(os.getenv("IEA_IR_MIN_DAILY_BARS", "64"))
MIN_FLOW_SESSIONS = int(os.getenv("IEA_IR_MIN_FLOW_SESSIONS", "5"))
MIN_ENRICHED_RATIO = float(os.getenv("IEA_IR_MIN_ENRICHED_RATIO", "0.75"))
WORKERS = max(1, min(int(os.getenv("IEA_IR_ENRICH_WORKERS", "12")), 24))
BASE = "https://cdn.tsetmc.com/api"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.tsetmc.com/",
    "Origin": "https://www.tsetmc.com",
}


def get_json(session: requests.Session, path: str) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = session.get(f"{BASE}/{path.lstrip('/')}", timeout=(8, 25))
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("TSETMC response was not a JSON object")
            return payload
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep((attempt + 1) * 1.5)
    raise RuntimeError(f"TSETMC history request failed: {last_error}")


def enrich_one(pair: tuple[str, dict[str, Any]]) -> tuple[str, dict[str, Any], str | None]:
    key, item = pair
    instrument = item.get("instrument") or {}
    code = str(instrument.get("insCode") or "").strip()
    if not code:
        return key, item, "missing_insCode"
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        daily_payload = get_json(session, f"ClosingPrice/GetClosingPriceDailyList/{code}/100")
        flow_payload = get_json(session, f"ClientType/GetClientTypeHistory/{code}")
        daily = daily_payload.get("closingPriceDaily") or []
        flow = flow_payload.get("clientType") or []
        if not isinstance(daily, list) or not isinstance(flow, list):
            return key, item, "unexpected_history_schema"
        item["daily"] = [row for row in daily if isinstance(row, dict)]
        item["client_type_history"] = [row for row in flow if isinstance(row, dict)]
        if len(item["daily"]) < MIN_DAILY_BARS or len(item["client_type_history"]) < MIN_FLOW_SESSIONS:
            return key, item, "insufficient_history"
        return key, item, None
    except Exception as exc:
        return key, item, f"{type(exc).__name__}: {exc}"
    finally:
        session.close()


def main() -> int:
    if not INPUT.exists():
        raise SystemExit(f"Full-market mirror not found: {INPUT}")
    payload = json.loads(INPUT.read_text(encoding="utf-8"))
    symbols = payload.get("symbols")
    if payload.get("universe_mode") != "FULL_MARKET" or not isinstance(symbols, dict) or len(symbols) < 1000:
        raise SystemExit("Refusing to enrich a partial or undersized market universe")

    cash = [
        (key, row) for key, row in symbols.items()
        if isinstance(row, dict) and str((row.get("market") or {}).get("segment") or "").lower() == "cash"
    ]
    if not cash:
        raise SystemExit("No cash-equity instruments found in full-market mirror")

    enriched = 0
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [pool.submit(enrich_one, pair) for pair in cash]
        for future in as_completed(futures):
            key, row, error = future.result()
            symbols[key] = row
            if error is None:
                enriched += 1
            elif len(errors) < 25:
                errors.append(f"{key}: {error}")

    ratio = enriched / len(cash)
    payload["history_enrichment"] = {
        "cash_instruments": len(cash),
        "enriched_instruments": enriched,
        "enriched_ratio": round(ratio, 4),
        "minimum_daily_bars": MIN_DAILY_BARS,
        "minimum_flow_sessions": MIN_FLOW_SESSIONS,
        "errors_sample": errors,
    }
    if ratio < MIN_ENRICHED_RATIO:
        raise SystemExit(
            f"History enrichment coverage too low: {enriched}/{len(cash)} "
            f"({ratio:.1%}); required {MIN_ENRICHED_RATIO:.1%}. Mirror not published."
        )

    INPUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"History enrichment passed: {enriched}/{len(cash)} cash instruments ({ratio:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
