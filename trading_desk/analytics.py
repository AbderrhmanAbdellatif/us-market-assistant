from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from .schemas import PriceRecord


def pct_change(values: list[float], sessions: int) -> float | None:
    if len(values) <= sessions or values[-sessions - 1] == 0:
        return None
    return round((values[-1] / values[-sessions - 1] - 1) * 100, 2)


def moving_average(values: list[float], sessions: int) -> float | None:
    if len(values) < sessions:
        return None
    return sum(values[-sessions:]) / sessions


def price_metrics_from_polygon(symbol: str, rows: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    bars = [
        {
            "timestamp": int(row["t"] / 1000),
            "date": datetime.fromtimestamp(row["t"] / 1000, timezone.utc).date().isoformat(),
            "close": float(row["c"]),
            "high": float(row.get("h", row["c"])),
            "low": float(row.get("l", row["c"])),
            "volume": int(row["v"]) if row.get("v") is not None else None,
        }
        for row in rows
        if row.get("c") is not None and row.get("t") is not None
    ]
    if len(bars) < 2:
        raise ValueError(f"Insufficient Polygon bars for {symbol}")
    closes = [bar["close"] for bar in bars]
    volumes = [bar["volume"] for bar in bars if bar["volume"] is not None]
    returns = [closes[index] / closes[index - 1] - 1 for index in range(1, len(closes)) if closes[index - 1]]
    latest = closes[-1]
    ma20 = moving_average(closes, 20)
    ma50 = moving_average(closes, 50)
    ma200 = moving_average(closes, 200)
    average_volume = sum(volumes[-20:]) / min(20, len(volumes)) if volumes else None
    latest_volume = bars[-1]["volume"]
    realized_volatility = (
        statistics.stdev(returns[-20:]) * math.sqrt(252) * 100 if len(returns) >= 20 else None
    )
    record = PriceRecord.model_validate(
        {
            "symbol": symbol,
            "price": latest,
            "currency": "USD",
            "as_of_utc": datetime.fromtimestamp(bars[-1]["timestamp"], timezone.utc),
            "return_1d_pct": pct_change(closes, 1),
            "return_5d_pct": pct_change(closes, 5),
            "return_20d_pct": pct_change(closes, 20),
            "return_60d_pct": pct_change(closes, 60),
            "ma20": round(ma20, 4) if ma20 is not None else None,
            "ma50": round(ma50, 4) if ma50 is not None else None,
            "ma200": round(ma200, 4) if ma200 is not None else None,
            "distance_ma20_pct": round((latest / ma20 - 1) * 100, 2) if ma20 else None,
            "distance_ma50_pct": round((latest / ma50 - 1) * 100, 2) if ma50 else None,
            "distance_ma200_pct": round((latest / ma200 - 1) * 100, 2) if ma200 else None,
            "volume": latest_volume,
            "average_volume_20d": round(average_volume) if average_volume else None,
            "volume_ratio_20d": round(latest_volume / average_volume, 2)
            if latest_volume is not None and average_volume
            else None,
            "realized_volatility_20d_pct": round(realized_volatility, 2)
            if realized_volatility is not None
            else None,
            "drawdown_from_52w_high_pct": round((latest / max(closes[-252:]) - 1) * 100, 2),
            "source": "Polygon/Massive adjusted daily aggregates",
            "provider": "polygon",
            "fetched_at_utc": meta["fetched_at_utc"],
            "cache_status": meta["cache_status"],
            "_bars": bars[-260:],
        }
    )
    return record.model_dump(mode="json")


def polygon_option_summary(symbol: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    parsed: list[dict[str, Any]] = []
    for row in rows:
        details = row.get("details") or {}
        strike = details.get("strike_price")
        contract_type = details.get("contract_type")
        open_interest = row.get("open_interest")
        if strike is None or contract_type not in {"call", "put"} or open_interest is None:
            continue
        parsed.append(
            {
                "expiry": details.get("expiration_date"),
                "strike": float(strike),
                "type": contract_type,
                "open_interest": int(open_interest),
                "volume": int((row.get("day") or {}).get("volume") or 0),
                "implied_volatility": row.get("implied_volatility"),
                "delta": (row.get("greeks") or {}).get("delta"),
                "gamma": (row.get("greeks") or {}).get("gamma"),
            }
        )
    expiries = sorted({row["expiry"] for row in parsed if row["expiry"]})
    if not expiries:
        raise ValueError(f"No usable Polygon option contracts for {symbol}")
    front_expiry = expiries[0]
    front = [row for row in parsed if row["expiry"] == front_expiry]
    calls = [row for row in front if row["type"] == "call"]
    puts = [row for row in front if row["type"] == "put"]
    call_oi = sum(row["open_interest"] for row in calls)
    put_oi = sum(row["open_interest"] for row in puts)
    call_volume = sum(row["volume"] for row in calls)
    put_volume = sum(row["volume"] for row in puts)
    call_wall = max(calls, key=lambda row: row["open_interest"])["strike"] if calls else None
    put_wall = max(puts, key=lambda row: row["open_interest"])["strike"] if puts else None
    pain: dict[float, float] = defaultdict(float)
    strikes = sorted({row["strike"] for row in front})
    for settlement in strikes:
        for row in calls:
            pain[settlement] += max(settlement - row["strike"], 0) * row["open_interest"]
        for row in puts:
            pain[settlement] += max(row["strike"] - settlement, 0) * row["open_interest"]
    weighted_iv = [float(row["implied_volatility"]) for row in front if row["implied_volatility"] is not None]
    return {
        "symbol": symbol,
        "front_expiry": front_expiry,
        "front_expiry_call_open_interest": call_oi,
        "front_expiry_put_open_interest": put_oi,
        "put_call_open_interest_ratio": round(put_oi / call_oi, 3) if call_oi else None,
        "front_expiry_call_volume": call_volume,
        "front_expiry_put_volume": put_volume,
        "put_call_volume_ratio": round(put_volume / call_volume, 3) if call_volume else None,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "max_pain": min(pain, key=pain.get) if pain else None,
        "implied_volatility_mean": round(statistics.mean(weighted_iv), 4) if weighted_iv else None,
        "skew": "Data unavailable.",
        "dealer_gamma": "Data unavailable.",
        "gamma_flip": "Data unavailable.",
        "dealer_positioning": "Data unavailable.",
        "calculation_scope": "Front expiry; walls and max pain derived from reported open interest.",
        "source": "Polygon/Massive option chain snapshot",
    }
