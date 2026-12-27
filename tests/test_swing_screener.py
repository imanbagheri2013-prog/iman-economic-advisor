from datetime import datetime, timedelta, timezone

from iea.swing_screener import analyze_symbol, screen_market


def _bar(close, previous, volume=100, high=None, low=None, day="20261201"):
    return {"pClosing": close, "priceYesterday": previous, "qTotTran5J": volume,
            "priceMax": high or max(close, previous), "priceMin": low or min(close, previous), "dEven": day}


def _qualified_item():
    # 64 newest-first bars; a large 3m decline and a flat/near-zero last month.
    prices = [100.0] * 22 + [130.0] * 42
    daily = []
    for i, close in enumerate(prices):
        previous = close * (0.99 if i < 5 else 1.01)
        daily.append(_bar(close, previous, volume=50 if i < 5 else 150))
    flow = [{"buy_I_Value": 200, "sell_I_Value": 100, "buy_I_Volume": 20, "sell_I_Volume": 10} for _ in range(5)]
    return {"instrument": {"lVal18AFC": "TEST", "isin": "IR000TEST"},
            "instrument_info": {"quoteStatus": "ACTIVE"},
            "market": {"segment": "cash"}, "daily": daily, "client_type_history": flow}


def test_analyze_symbol_requires_history_and_flow():
    result = analyze_symbol("TEST", {"instrument": {"lVal18AFC": "TEST"},
                                     "instrument_info": {"pClosing": 100}, "daily": []})
    assert result["setup_status"] == "INCOMPLETE_DATA"
    assert "need_at_least_64_daily_bars" in result["blockers"]


def test_screen_market_rejects_stale_or_partial_universe():
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "universe_mode": "PARTIAL", "symbols": {"A": {}}}
    assert screen_market(payload)["status"] == "NO_TRADE_DATA_INVALID_OR_STALE"


def test_qualified_setup_requires_reduced_selling_and_positive_flow():
    item = _qualified_item()
    result = analyze_symbol("TEST", item)
    assert result["screen_criteria"]["selling_pressure"]["reduced"] is True
    assert result["screen_criteria"]["real_money_flow"]["positive_net_value"] is True
    assert result["setup_status"] == "WATCH_FOR_BREAKOUT"


def test_missing_flow_never_becomes_a_candidate():
    item = _qualified_item()
    item["client_type_history"] = []
    result = analyze_symbol("TEST", item)
    assert result["setup_status"] == "INCOMPLETE_DATA"
