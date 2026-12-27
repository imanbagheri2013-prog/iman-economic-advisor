"""Fetch and screen the Iran market on demand; never read or write a market snapshot."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests

from ..swing_screener import screen_market

WEBGW = "https://webgw.tse.ir/InstrumentProvider/api/v1/MarketWatch"
CDN = "https://cdn.tsetmc.com/api"
SEGMENTS = {
    "cash": "MarketWatchCash",
    "etf": "MarketWatchEtf",
    "future": "MarketWatchFuture",
    "option": "MarketWatchOption",
    "debt": "MarketWatchDebt",
}
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.tsetmc.com/",
    "Origin": "https://www.tsetmc.com",
}


def _value(row: dict[str, Any], *names: str) -> Any:
    lowered = {str(key).lower(): key for key in row}
    for name in names:
        key = lowered.get(name.lower())
        if key is not None:
            value = row[key]
            if isinstance(value, dict):
                value = value.get("value", value.get("Value"))
            if value not in (None, "", "-"):
                return value
    return None


def _number(value: Any) -> float | None:
    try:
        if value in (None, "", "-"):
            return None
        return float(str(value).replace(",", "").replace("٬", "").replace("٫", "."))
    except (TypeError, ValueError):
        return None


def _item(row: dict[str, Any], segment: str) -> tuple[str, dict[str, Any]] | None:
    symbol = str(_value(row, "instrumentName", "instrument_Name", "lVal18AFC", "lVal18AfC", "symbol", "name") or "").strip()
    if not symbol:
        return None
    ins_code = _value(row, "insCode", "inscode")
    isin = _value(row, "instrumentId", "instrumentid", "cIsin", "isin", "ISIN")
    key = str(isin or ins_code or symbol)
    closing = _number(_value(row, "closingPrice", "pClosing", "closing", "closePrice"))
    last = _number(_value(row, "lastPrice", "pDrCotVal", "last", "tradePrice"))
    previous = _number(_value(row, "yesterdayPrice", "priceYesterday", "py", "previousPrice"))
    volume = _number(_value(row, "tradeVolume", "qTotTran5J", "volume", "totalVolume"))
    item = {
        "instrument": {"lVal18AFC": symbol, "insCode": str(ins_code or "").strip() or None, "isin": str(isin or "").strip() or None},
        "instrument_info": {
            "pClosing": closing, "pDrCotVal": last, "priceYesterday": previous,
            "priceMax": _number(_value(row, "maxValue", "priceMax", "pMax")),
            "priceMin": _number(_value(row, "minValue", "priceMin", "pMin")),
            "qTotTran5J": volume, "hEven": _value(row, "hEven", "heven") or "",
            "quoteStatus": "ACTIVE" if volume not in (None, 0) else "SUSPENDED_OR_NO_TRADE",
        },
        "market": {"segment": segment},
        "daily": [], "client_type_history": [],
    }
    return key, item


def _get_json(session: requests.Session, url: str, timeout: tuple[int, int] = (8, 25)) -> dict[str, Any]:
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("TSETMC returned a non-object JSON payload")
    return payload


def _enrich_cash(pair: tuple[str, dict[str, Any]]) -> tuple[str, dict[str, Any], str | None]:
    key, item = pair
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        instrument = item["instrument"]
        code = str(instrument.get("insCode") or "").strip()
        if not code:
            query = quote(str(instrument["lVal18AFC"]))
            matches = _get_json(session, f"{CDN}/Instrument/GetInstrumentSearch/{query}").get("instrumentSearch") or []
            exact = [row for row in matches if str(row.get("lVal18AFC", "")).strip() == instrument["lVal18AFC"]]
            match = exact[0] if exact else (matches[0] if matches else None)
            code = str((match or {}).get("insCode") or "").strip()
            if not code:
                return key, item, "insCode_not_resolved"
            instrument.update(match)
            instrument["insCode"] = code
        daily_payload = _get_json(session, f"{CDN}/ClosingPrice/GetClosingPriceDailyList/{code}/100")
        flow_payload = _get_json(session, f"{CDN}/ClientType/GetClientTypeHistory/{code}")
        daily = daily_payload.get("closingPriceDaily") or []
        flow = flow_payload.get("clientType") or []
        if not isinstance(daily, list) or not isinstance(flow, list):
            return key, item, "history_schema_invalid"
        item["daily"] = [row for row in daily if isinstance(row, dict)]
        item["client_type_history"] = [row for row in flow if isinstance(row, dict)]
        if len(item["daily"]) < 64 or len(item["client_type_history"]) < 5:
            return key, item, "history_or_flow_incomplete"
        return key, item, None
    except Exception as exc:
        return key, item, f"{type(exc).__name__}: {exc}"
    finally:
        session.close()


class OnDemandIranMarketScreener:
    """One-request fetch: no disk cache, database, repository branch, or snapshot reuse."""

    def __init__(self, timeout: tuple[int, int] = (8, 30), workers: int = 12) -> None:
        self.timeout = timeout
        self.workers = max(1, min(int(workers), 20))
        self.universe_source = "webgw.tse.ir"

    def _fetch_universe(self) -> dict[str, dict[str, Any]]:
        session = requests.Session()
        session.headers.update(HEADERS)
        symbols: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        try:
            for segment, endpoint in SEGMENTS.items():
                try:
                    payload = _get_json(session, f"{WEBGW}/{endpoint}/fa", self.timeout)
                    rows = payload.get("Items") or []
                    if not isinstance(rows, list):
                        raise ValueError("Items is not a list")
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        built = _item(row, segment)
                        if built:
                            symbols[built[0]] = built[1]
                except Exception as exc:
                    errors.append(f"{segment}: {type(exc).__name__}: {exc}")
        finally:
            session.close()
        # The TSE gateway can be unreachable from some hosting regions. Fall back
        # to TSETMC's own full market-watch feed, not to a stored snapshot.
        if len(symbols) < 1000:
            try:
                cdn_session = requests.Session()
                cdn_session.headers.update(HEADERS)
                try:
                    query = "market=0&industrialGroup=&showTraded=false&withBestLimits=true&hEven=0&RefID=0"
                    feed = _get_json(
                        cdn_session,
                        f"{CDN}/ClosingPrice/GetMarketWatch?{query}",
                        self.timeout,
                    ).get("marketwatch") or []
                finally:
                    cdn_session.close()
                if not isinstance(feed, list):
                    raise ValueError("marketwatch is not a list")
                cdn_symbols: dict[str, dict[str, Any]] = {}
                for row in feed:
                    if not isinstance(row, dict):
                        continue
                    isin = str(_value(row, "cIsin", "isin", "ISIN") or "").strip().upper()
                    # Keep listed ordinary-share instruments for price/flow history enrichment.
                    if not isin.startswith(("IRO1", "IRO3", "IRO5", "IRO7")):
                        continue
                    built = _item(row, "cash")
                    if built:
                        cdn_symbols[built[0]] = built[1]
                if len(cdn_symbols) < 400:
                    raise RuntimeError(
                        f"CDN equity universe incomplete ({len(cdn_symbols)} instruments)"
                    )
                symbols = cdn_symbols
                self.universe_source = "cdn.tsetmc.com/ClosingPrice/GetMarketWatch"
            except Exception as exc:
                errors.append(f"cdn_marketwatch: {type(exc).__name__}: {exc}")
                raise RuntimeError(
                    f"Live TSETMC universe incomplete ({len(symbols)} gateway instruments); "
                    f"CDN fallback also failed; refusing to screen from a partial universe. "
                    f"Source errors: {errors}"
                ) from exc
        return symbols

    def run(self, top_n: int = 20) -> dict[str, Any]:
        symbols = self._fetch_universe()
        cash = [(key, item) for key, item in symbols.items()
                if str((item.get("market") or {}).get("segment") or "").lower() == "cash"]
        enriched = 0
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = [pool.submit(_enrich_cash, pair) for pair in cash]
            for future in as_completed(futures):
                key, item, error = future.result()
                symbols[key] = item
                if error is None:
                    enriched += 1
                elif len(errors) < 20:
                    errors.append(f"{key}: {error}")
        ratio = enriched / len(cash) if cash else 0.0
        if ratio < 0.75:
            raise RuntimeError(
                f"Live history coverage insufficient ({enriched}/{len(cash)} cash symbols, {ratio:.1%}); "
                "no stored or stale data will be substituted."
            )
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "live-tsetmc-on-demand",
            "universe_mode": "FULL_MARKET",
            "universe_count": len(symbols),
            "symbols": symbols,
        }
        result = screen_market(payload, max_age_minutes=30, top_n=top_n)
        result["acquisition"] = {
            "mode": "ON_DEMAND_NO_PERSISTENCE",
            "source": self.universe_source,
            "fetched_at": payload["generated_at"],
            "universe_count": len(symbols),
            "cash_instruments": len(cash),
            "cash_history_enriched": enriched,
            "history_coverage_pct": round(ratio * 100, 2),
            "errors_sample": errors,
            "persistence": "none; request-scoped in-memory data only",
        }
        # Pull the full issuer research bundle live for shortlisted candidates only.
        # This includes Codal filings/statements, shareholder data and share changes.
        from .iran_market import IranMarketProvider

        research_provider = IranMarketProvider()
        candidate_map = {row["symbol"]: row for row in result.get("candidates", [])}
        try:
            for item in symbols.values():
                symbol = str((item.get("instrument") or {}).get("lVal18AFC") or "").strip()
                if symbol not in candidate_map:
                    continue
                try:
                    research = research_provider.research_data(symbol, days=100)
                    candidate_map[symbol]["live_research"] = research
                    candidate_map[symbol]["codal_status"] = (
                        "FETCHED_LIVE" if research.get("codal_filings") and research.get("statement_content")
                        else "PARTIAL_LIVE_DATA"
                    )
                except Exception as exc:
                    candidate_map[symbol]["codal_status"] = f"FETCH_FAILED: {type(exc).__name__}: {exc}"
        finally:
            research_provider.session.close()
        return result
