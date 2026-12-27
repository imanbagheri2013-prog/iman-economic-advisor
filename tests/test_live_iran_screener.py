from iea.providers import live_iran_screener as live


def test_marketwatch_item_keeps_tsetmc_ins_code_and_segment():
    key, item = live._item({
        "instrumentName": "فولاد",
        "insCode": "123456",
        "instrumentId": "IRO1FOLD0001",
        "closingPrice": 2500,
        "yesterdayPrice": 2450,
        "tradeVolume": 1000,
    }, "cash")

    assert key == "IRO1FOLD0001"
    assert item["instrument"]["insCode"] == "123456"
    assert item["market"]["segment"] == "cash"
    assert item["daily"] == []


def test_on_demand_run_uses_request_scoped_data_without_persistence(monkeypatch):
    symbols = {
        "IRO1TEST": {
            "instrument": {"lVal18AFC": "TEST", "insCode": "123"},
            "instrument_info": {},
            "market": {"segment": "cash"},
            "daily": [],
            "client_type_history": [],
        },
        **{
            f"OTHER{i}": {
                "instrument": {"lVal18AFC": f"OTHER{i}", "insCode": str(i)},
                "instrument_info": {},
                "market": {"segment": "etf"},
                "daily": [],
                "client_type_history": [],
            }
            for i in range(1000)
        },
    }
    monkeypatch.setattr(live.OnDemandIranMarketScreener, "_fetch_universe", lambda self: symbols)
    monkeypatch.setattr(live, "_enrich_cash", lambda pair: (pair[0], pair[1], None))
    monkeypatch.setattr(live, "screen_market", lambda payload, **kwargs: {
        "status": "NO_TRADE_NO_QUALIFIED_SETUP", "candidates": [],
        "observed_universe": len(payload["symbols"]),
    })

    result = live.OnDemandIranMarketScreener(workers=1).run()

    assert result["acquisition"]["mode"] == "ON_DEMAND_NO_PERSISTENCE"
    assert result["acquisition"]["persistence"] == "none; request-scoped in-memory data only"
    assert result["observed_universe"] == 1001
