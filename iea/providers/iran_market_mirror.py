from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import requests

from ..market_intelligence import MarketSnapshot

DEFAULT_MIRROR_URL = "https://raw.githubusercontent.com/imanbagheri2013-prog/iman-economic-advisor/market-data/data/iran_market_live.json"
LEGACY_MARKETWATCH_URL = "http://old.tsetmc.com/tsev2/data/MarketWatchPlus.aspx"


class IranMarketMirrorProvider:
    """Read the latest TSETMC-derived snapshot collected by GitHub Actions."""

    def __init__(self, url: str | None = None, timeout: float = 12.0) -> None:
        self.url = (url or os.getenv("IEA_IRAN_MARKET_MIRROR_URL", DEFAULT_MIRROR_URL)).strip()
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "IEA-Economic-Advisor/market-mirror", "Accept": "application/json"})
        self._cached_payload: dict[str, Any] | None = None

    def _payload(self) -> dict[str, Any]:
        if self._cached_payload is not None:
            return self._cached_payload
        response = self.session.get(self.url, timeout=self.timeout)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), dict):
            raise ValueError("Iran market mirror payload is invalid")
        self._cached_payload = payload
        return payload

    def raw_payload(self) -> dict[str, Any]:
        """Return the validated cached full-market payload for downstream screeners."""
        return self._payload()

    def market_universe(self) -> tuple[list[MarketSnapshot], dict[str, Any]]:
        """Return the full mirror universe plus compact market-wide metrics."""
        payload = self._payload()
        market_status = str(payload.get("market_status") or "CLOSED").upper()
        generated_at = payload.get("generated_at")
        snapshots: list[MarketSnapshot] = []
        invalid = suspended = up = down = unchanged = 0
        segments: dict[str, int] = {}
        total_volume = total_value = 0.0
        for row in payload["symbols"].values():
            if not isinstance(row, dict):
                invalid += 1; continue
            instrument = row.get("instrument") or {}; info = row.get("instrument_info") or {}
            daily = [x for x in row.get("daily", []) if isinstance(x, dict)]
            latest = daily[0] if daily else info
            name = str(instrument.get("lVal18AFC") or "").strip()
            if not name or not latest:
                invalid += 1; continue
            segment = str((row.get("market") or {}).get("segment") or "UNKNOWN").upper()
            segments[segment] = segments.get(segment, 0) + 1
            if str(info.get("quoteStatus") or "ACTIVE").upper() != "ACTIVE":
                suspended += 1; continue
            price = _number(latest.get("pClosing", latest.get("pDrCotVal", info.get("pClosing"))))
            previous = _number(latest.get("priceYesterday", info.get("priceYesterday")))
            if price is None or price <= 0 or previous is None or previous <= 0:
                invalid += 1; continue
            volume = _number(latest.get("qTotTran5J", info.get("qTotTran5J"))) or 0.0
            value = _number(latest.get("qTotCap", info.get("qTotCap"))) or 0.0
            change = price - previous
            if change > 0: up += 1
            elif change < 0: down += 1
            else: unchanged += 1
            total_volume += volume; total_value += value
            data_date = _date_string(latest.get("dEven")) or _date_string(info.get("dEven"))
            epoch = _epoch_from_tsetmc(data_date, latest.get("hEven") or info.get("hEven"))
            if epoch is None: epoch = _parse_generated_at(generated_at)
            observed_at = datetime.fromtimestamp(epoch, tz=timezone.utc) if epoch else datetime.now(timezone.utc)
            snapshots.append(MarketSnapshot(symbol=name, observed_at=observed_at, price=price,
                previous_close=previous, volume=volume,
                high=_number(latest.get("priceMax", info.get("priceMax"))),
                low=_number(latest.get("priceMin", info.get("priceMin"))),
                source="tsetmc-github-actions", market_status=market_status, data_date=data_date))
        total = len(payload["symbols"]); eligible = len(snapshots)
        return snapshots, {"universe_mode": "FULL_MARKET", "mirror_symbol_count": total,
            "eligible_symbol_count": eligible, "invalid_symbol_count": invalid,
            "suspended_symbol_count": suspended, "coverage": round(eligible / total, 4) if total else 0.0,
            "advancers": up, "decliners": down, "unchanged": unchanged,
            "breadth_up_pct": round(up / eligible * 100.0, 2) if eligible else None,
            "breadth_down_pct": round(down / eligible * 100.0, 2) if eligible else None,
            "total_volume": total_volume, "total_value": total_value,
            "segments": segments, "generated_at": generated_at, "market_status": market_status}

    def snapshot(self, symbol: str) -> MarketSnapshot:
        payload = self._payload()
        row = payload["symbols"].get(symbol)
        if not isinstance(row, dict):
            # The mirror is keyed primarily by ISIN/instrumentId, while IEA
            # requests configured market symbols such as فولاد/فملی. Resolve
            # those human-readable symbols against the instrument payload.
            target = str(symbol).strip()
            for candidate in payload["symbols"].values():
                if not isinstance(candidate, dict):
                    continue
                instrument_candidate = candidate.get("instrument") or {}
                name = str(instrument_candidate.get("lVal18AFC") or "").strip()
                if name == target:
                    row = candidate
                    break
        if not isinstance(row, dict):
            raise ValueError(f"Iran market mirror has no data for {symbol}")
        instrument = row.get("instrument") or {}
        info = row.get("instrument_info") or {}
        daily = [x for x in row.get("daily", []) if isinstance(x, dict)]
        latest = daily[0] if daily else info
        if not latest:
            raise ValueError(f"Iran market mirror has no quote for {symbol}")
        data_date = _date_string(latest.get("dEven")) or _date_string(info.get("dEven"))
        epoch = _epoch_from_tsetmc(data_date, latest.get("hEven") or info.get("hEven"))
        if epoch is None:
            epoch = _parse_generated_at(payload.get("generated_at"))
        observed_at = datetime.fromtimestamp(epoch, tz=timezone.utc) if epoch else datetime.now(timezone.utc)
        price = _number(latest.get("pClosing", latest.get("pDrCotVal", info.get("pClosing"))))
        if price is None:
            raise ValueError(f"closing price missing for {symbol}")
        previous = _number(latest.get("priceYesterday", info.get("priceYesterday")))
        volume = _number(latest.get("qTotTran5J", info.get("qTotTran5J")))
        quote_status = str(info.get("quoteStatus") or "ACTIVE").upper()
        market_status = str(payload.get("market_status") or "CLOSED").upper()
        if quote_status != "ACTIVE":
            market_status = "SUSPENDED"
        return MarketSnapshot(
            symbol=str(instrument.get("lVal18AFC") or symbol).strip(), observed_at=observed_at,
            price=price, previous_close=previous, volume=volume,
            high=_number(latest.get("priceMax", info.get("priceMax"))),
            low=_number(latest.get("priceMin", info.get("priceMin"))),
            source="tsetmc-github-actions", market_status=market_status, data_date=data_date,
        )


class LegacyTsetmcMarketProvider:
    """Use the legacy MarketWatchPlus feed as a Railway-compatible fallback."""

    def __init__(self, url: str = LEGACY_MARKETWATCH_URL, timeout: float = 10.0) -> None:
        self.url = url
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "text/plain,text/*,*/*"})
        self._cached_rows: dict[str, list[str]] | None = None

    def _rows(self) -> dict[str, list[str]]:
        if self._cached_rows is not None:
            return self._cached_rows
        response = self.session.get(self.url, timeout=self.timeout)
        response.raise_for_status()
        text = response.content.decode("utf-8", errors="ignore")
        parts = text.split("@")
        if len(parts) < 3:
            raise ValueError("legacy MarketWatchPlus response has no price section")
        rows: dict[str, list[str]] = {}
        for raw in parts[2].split(";"):
            fields = raw.split(",")
            if len(fields) >= 23 and fields[2].strip():
                rows[fields[2].strip()] = fields
        if not rows:
            raise ValueError("legacy MarketWatchPlus returned no instrument rows")
        self._cached_rows = rows
        return rows

    def snapshot(self, symbol: str) -> MarketSnapshot:
        fields = self._rows().get(symbol)
        if fields is None:
            raise ValueError(f"legacy MarketWatchPlus has no row for {symbol}")
        observed_at = datetime.now(timezone.utc)
        data_date = observed_at.astimezone().strftime("%Y%m%d")
        price = _number(fields[6])
        previous = _number(fields[13])
        if price is None:
            raise ValueError(f"legacy closing price missing for {symbol}")
        return MarketSnapshot(
            symbol=symbol, observed_at=observed_at, price=price,
            previous_close=previous, volume=_number(fields[9]),
            high=_number(fields[12]), low=_number(fields[11]),
            source="tsetmc-legacy-marketwatch", market_status="OPEN", data_date=data_date,
        )


def _number(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _date_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) == 8 and text.isdigit() else None


def _parse_generated_at(value: Any) -> float | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _epoch_from_tsetmc(data_date: str | None, h_even: Any) -> float | None:
    if not data_date:
        return None
    try:
        raw = int(h_even or 0)
        hour, minute, second = raw // 10000, (raw // 100) % 100, raw % 100
        from zoneinfo import ZoneInfo
        from datetime import time
        tehran = ZoneInfo("Asia/Tehran")
        parsed = datetime.strptime(data_date, "%Y%m%d").date()
        return datetime.combine(parsed, time(hour, minute, second), tzinfo=tehran).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


class FallbackIranMarketProvider:
    """Prefer the GitHub mirror, then legacy MarketWatch; never weaken fail-closed."""

    def __init__(self) -> None:
        self.mirror = IranMarketMirrorProvider()
        self.legacy = LegacyTsetmcMarketProvider()

    def snapshot(self, symbol: str) -> MarketSnapshot:
        failures: list[str] = []
        for name, provider in (("mirror", self.mirror), ("legacy", self.legacy)):
            try:
                return provider.snapshot(symbol)
            except Exception as exc:
                failures.append(f"{name}={type(exc).__name__}: {exc}")
        raise RuntimeError("Iran market unavailable via mirror and legacy TSETMC; " + " | ".join(failures))
