"""Fail-closed swing screener for the Iran equity market.

Scores are transparent screening heuristics, not return forecasts. A symbol is
never actionable unless price history, flow history and a fresh full-market
snapshot are all present.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _num(row: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = row.get(key)
        if isinstance(value, dict):
            value = value.get("value", value.get("Value"))
        if value in (None, "", "-"):
            continue
        try:
            return float(str(value).replace(",", "").replace("٬", "").replace("٫", "."))
        except (TypeError, ValueError):
            continue
    return None


def _rows(row: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = row.get(key)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _close(item: dict[str, Any]) -> float | None:
    return _num(item, "pClosing", "pDrCotVal", "closingPrice", "close")


def _pct(new: float, old: float | None) -> float | None:
    return round((new / old - 1) * 100, 2) if old and old > 0 else None


def _flow_summary(rows: list[dict[str, Any]], days: int = 5) -> dict[str, Any]:
    recent = rows[:days]
    if len(recent) < days:
        return {"available": False, "reason": "less_than_5_flow_sessions"}
    def total(*keys: str) -> float:
        return sum(_num(item, *keys) or 0.0 for item in recent)
    buy = total("buy_I_Value", "buyIValue")
    sell = total("sell_I_Value", "sellIValue")
    buy_volume = total("buy_I_Volume", "buyIVolume")
    sell_volume = total("sell_I_Volume", "sellIVolume")
    gross = buy + sell
    return {
        "available": True,
        "sessions": len(recent),
        "real_net_value": round(buy - sell, 2),
        "real_net_volume": round(buy_volume - sell_volume, 2),
        "real_buy_sell_value_ratio": round(buy / sell, 3) if sell > 0 else None,
        "positive_net_value": buy > sell,
    }


def _selling_pressure(daily: list[dict[str, Any]]) -> dict[str, Any]:
    if len(daily) < 10:
        return {"available": False, "reason": "less_than_10_daily_bars"}
    def sell_volume(window: list[dict[str, Any]]) -> float:
        total = 0.0
        for item in window:
            close = _close(item)
            previous = _num(item, "priceYesterday", "py", "previousClose")
            volume = _num(item, "qTotTran5J", "volume", "tradeVolume") or 0.0
            if close is not None and previous is not None and close < previous:
                total += volume
        return total
    recent = sell_volume(daily[:5])
    prior = sell_volume(daily[5:10])
    reduced = prior > 0 and recent < prior
    return {
        "available": True,
        "recent_5_session_sell_volume": recent,
        "prior_5_session_sell_volume": prior,
        "reduced": reduced,
        "reduction_pct": round((1 - recent / prior) * 100, 2) if prior > 0 else None,
    }


def analyze_symbol(symbol: str, item: dict[str, Any]) -> dict[str, Any]:
    instrument = item.get("instrument") or {}
    info = item.get("instrument_info") or {}
    daily = _rows(item, "daily")
    flow_rows = _rows(item, "client_type_history")
    latest = daily[0] if daily else info
    # Use the quote fetched from the live market-watch endpoint for the current
    # price; daily history remains the source for multi-session returns.
    price = _num(info, "pClosing", "pDrCotVal") or _close(latest)
    closes = [_close(bar) for bar in daily]
    closes = [value for value in closes if value is not None and value > 0]
    history_ok = len(closes) >= 64
    return_1m = _pct(closes[0], closes[21]) if len(closes) >= 22 else None
    return_3m = _pct(closes[0], closes[63]) if len(closes) >= 64 else None
    high_60 = max(closes[:60]) if len(closes) >= 60 else None
    drawdown_60 = _pct(price, high_60) if price and high_60 else None
    selling = _selling_pressure(daily)
    flow = _flow_summary(flow_rows)
    segment = str((item.get("market") or {}).get("segment") or "").lower()
    quote_status = str(info.get("quoteStatus") or "ACTIVE").upper()

    reasons: list[str] = []
    blockers: list[str] = []
    score = 0.0
    if not price or price <= 0:
        blockers.append("missing_valid_price")
    if segment != "cash":
        blockers.append("not_cash_equity_segment")
    if quote_status != "ACTIVE":
        blockers.append("instrument_not_active")
    if not history_ok:
        blockers.append("need_at_least_64_daily_bars")
    if return_1m is None or return_3m is None or drawdown_60 is None:
        blockers.append("historical_returns_unavailable")
    else:
        if return_3m <= -15:
            score += 15; reasons.append("three_month_return_at_or_below_-15_percent")
        if drawdown_60 <= -20:
            score += 15; reasons.append("at_least_20_percent_below_60_session_high")
        if return_1m <= 5:
            score += 10; reasons.append("one_month_return_not_overheated")
    if selling.get("available"):
        if selling.get("reduced"):
            score += 20; reasons.append("selling_volume_reduced_vs_prior_5_sessions")
        else:
            blockers.append("selling_pressure_not_reduced")
    else:
        blockers.append(selling["reason"])
    if flow.get("available"):
        if flow.get("positive_net_value"):
            score += 15; reasons.append("positive_real_money_net_value_5_sessions")
        else:
            blockers.append("no_positive_real_money_net_value")
    else:
        blockers.append(flow["reason"])

    # Do not let a missing input be silently treated as a neutral score.
    complete = history_ok and selling.get("available", False) and flow.get("available", False) and price is not None
    setup = (
        complete and not blockers
        and return_3m is not None and return_3m <= -15
        and drawdown_60 is not None and drawdown_60 <= -20
        and return_1m is not None and return_1m <= 5
        and selling.get("reduced") is True
        and flow.get("positive_net_value") is True
    )
    highs = [_num(bar, "priceMax", "pMax") for bar in daily[:20]]
    highs = [v for v in highs if v is not None and v > 0]
    resistance = max(highs) if highs else None
    lows = [_num(bar, "priceMin", "pMin") for bar in daily[:10]]
    lows = [v for v in lows if v is not None and v > 0]
    support = min(lows) if lows else None
    return {
        "symbol": str(instrument.get("lVal18AFC") or symbol).strip(),
        "isin": instrument.get("isin"),
        "segment": segment or None,
        "price": price,
        "data_date": latest.get("dEven") or info.get("dEven"),
        "score": round(score, 2),
        "setup_status": "WATCH_FOR_BREAKOUT" if setup else ("INCOMPLETE_DATA" if not complete else "NOT_QUALIFIED"),
        "screen_criteria": {
            "return_1m_pct": return_1m,
            "return_3m_pct": return_3m,
            "drawdown_from_60_session_high_pct": drawdown_60,
            "daily_bars": len(daily),
            "flow_sessions": len(flow_rows),
            "selling_pressure": selling,
            "real_money_flow": flow,
        },
        "technical_levels": {"recent_20_session_resistance": resistance, "recent_10_session_support": support},
        "reasons": reasons,
        "blockers": blockers,
        "fundamental_review_required": True,
        "codal_review_required": True,
        "entry_policy": "No entry until a confirmed breakout and successful retest; this screen does not issue a buy signal.",
        "target_policy": "A 30% target is a scenario to test, not a forecast; calculate reward/risk only after entry and invalidation levels are confirmed.",
    }


def screen_market(payload: dict[str, Any], *, max_age_minutes: int = 30, top_n: int = 20) -> dict[str, Any]:
    generated = payload.get("generated_at")
    age_seconds = None
    try:
        stamp = datetime.fromisoformat(str(generated).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        pass
    symbols = payload.get("symbols")
    valid_universe = payload.get("universe_mode") == "FULL_MARKET" and isinstance(symbols, dict) and len(symbols) >= 1000
    fresh = age_seconds is not None and 0 <= age_seconds <= max_age_minutes * 60
    if not valid_universe or not fresh:
        return {
            "status": "NO_TRADE_DATA_INVALID_OR_STALE",
            "generated_at": generated,
            "snapshot_age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
            "universe_mode": payload.get("universe_mode"),
            "universe_size": len(symbols) if isinstance(symbols, dict) else 0,
            "candidates": [],
            "message": "No screening output is trusted: require a fresh FULL_MARKET snapshot with at least 1,000 instruments.",
        }
    analyses = []
    for key, item in symbols.items():
        if isinstance(item, dict):
            analyses.append(analyze_symbol(str(key), item))
    analyses.sort(key=lambda x: (x["score"], x["symbol"]), reverse=True)
    ready = [row for row in analyses if row["setup_status"] == "WATCH_FOR_BREAKOUT"]
    incomplete = sum(row["setup_status"] == "INCOMPLETE_DATA" for row in analyses)
    return {
        "status": "OK" if ready else ("NO_TRADE_DATA_INCOMPLETE" if incomplete else "NO_TRADE_NO_QUALIFIED_SETUP"),
        "generated_at": generated,
        "snapshot_age_seconds": round(age_seconds, 1),
        "universe_mode": "FULL_MARKET",
        "universe_size": len(symbols),
        "analyzed_symbols": len(analyses),
        "incomplete_symbols": incomplete,
        "candidate_count": len(ready),
        "candidates": ready[:max(1, min(int(top_n), 50))],
        "top_watchlist": [row for row in analyses if row["setup_status"] != "INCOMPLETE_DATA"][:max(1, min(int(top_n), 50))],
        "methodology": {
            "minimum_daily_bars": 64,
            "minimum_flow_sessions": 5,
            "return_3m_max_pct": -15,
            "drawdown_60_session_high_max_pct": -20,
            "return_1m_max_pct": 5,
            "selling_pressure": "sell-volume on down sessions in latest 5 sessions must be below prior 5 sessions",
            "real_money_flow": "latest 5 sessions net individual-investor value must be positive",
            "note": "Transparent first-pass heuristic; requires historical backtesting and fundamental/Codal confirmation. Score is not a probability of 30% return.",
        },
    }
