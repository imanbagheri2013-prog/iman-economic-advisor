from datetime import datetime, timedelta, timezone

from iea.market_intelligence import MarketSnapshot
from iea.scheduler import _live_market_intelligence


def test_live_market_intelligence_fails_closed_when_mirror_unavailable(monkeypatch):
    class BrokenMirror:
        def market_universe(self):
            raise RuntimeError("live market source unavailable")

    monkeypatch.setattr("iea.scheduler.IranMarketMirrorProvider", BrokenMirror)
    report = _live_market_intelligence("OPEN")

    assert report["status"] == "NO_DATA"
    assert report["actionable_count"] == 0
    assert report["signals"] == []
    assert report["errors"][0]["error"] == "live market source unavailable"


def test_live_market_intelligence_analyzes_full_mirror_universe(monkeypatch):
    snapshots = [
        MarketSnapshot(
            symbol="GOOD",
            observed_at=datetime.now(timezone.utc),
            price=110.0,
            previous_close=100.0,
            volume=1000,
            average_volume=500,
            high=111.0,
            low=100.0,
            source="test-live-mirror",
        ),
        MarketSnapshot(
            symbol="NEUTRAL",
            observed_at=datetime.now(timezone.utc),
            price=100.2,
            previous_close=100.0,
            source="test-live-mirror",
        ),
    ]

    class FakeMirror:
        def market_universe(self):
            return snapshots, {"mirror_symbol_count": 2, "eligible_symbol_count": 2, "coverage": 1.0}

    monkeypatch.setattr("iea.scheduler.IranMarketMirrorProvider", FakeMirror)
    report = _live_market_intelligence("OPEN")

    assert report["status"] == "OK"
    assert report["universe"]["mirror_symbol_count"] == 2
    assert report["actionable_count"] == 1
    assert report["signals"][0]["symbol"] == "GOOD"
    assert report["signals"][0]["action"] == "BUY"


def test_live_market_intelligence_stale_snapshot_is_not_actionable(monkeypatch):
    class FakeMirror:
        def market_universe(self):
            return [
                MarketSnapshot(
                    symbol="STALE",
                    observed_at=datetime.now(timezone.utc) - timedelta(hours=2),
                    price=110.0,
                    previous_close=100.0,
                    source="test-live-mirror",
                )
            ], {"mirror_symbol_count": 1, "eligible_symbol_count": 1, "coverage": 1.0}

    monkeypatch.setattr("iea.scheduler.IranMarketMirrorProvider", FakeMirror)
    report = _live_market_intelligence("OPEN")

    assert report["status"] == "OK"
    assert report["actionable_count"] == 0
    assert report["signals"] == []
    assert report["signals_returned"] == 0
    assert report["actionable_shortlist"] == []
