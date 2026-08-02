from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .models import ObservedEvent, stable_hash, utc_now


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _crossed(previous: float | None, current: float | None, level: float, direction: str) -> bool:
    if previous is None or current is None:
        return False
    if direction == "above":
        return previous <= level < current
    return previous >= level > current


def _event(
    category: str,
    event_type: str,
    symbol: str,
    reason: str,
    source: str,
    reliability: int,
    confidence: int,
    metrics: dict[str, Any],
    *,
    token: str,
    impact: int | None = None,
    facts: tuple[str, ...] = (),
    contradicting: tuple[str, ...] = (),
) -> ObservedEvent:
    return ObservedEvent(
        category=category,
        event_type=event_type,
        observed_at_utc=str(metrics.get("observed_at_utc") or utc_now()),
        affected_assets=(symbol,),
        reason=reason,
        source=source,
        source_event_id=stable_hash([source, symbol, token])[:24],
        data_reliability=reliability,
        evidence_confidence=confidence,
        facts=facts,
        contradicting_evidence=contradicting,
        metrics=metrics,
        base_impact=impact,
        dedupe_token=token,
    )


def detect_price_events(current: dict[str, Any], previous: dict[str, Any] | None) -> list[ObservedEvent]:
    if not previous:
        return []
    symbol = str(current.get("symbol") or "").upper()
    if not symbol:
        return []
    source = str(current.get("source") or "Data unavailable.")
    reliability = int(current.get("data_reliability") or 0)
    observed = str(current.get("observed_at_utc") or utc_now())
    session = str(current.get("session_date") or observed[:10])
    events: list[ObservedEvent] = []
    price = _number(current.get("price"))
    previous_price = _number(previous.get("price"))
    opening = _number(current.get("open"))
    prior_close = _number(current.get("previous_close"))
    quote_age = _number(current.get("quote_age_seconds"))
    quote_is_fresh = quote_age is not None and quote_age <= 300
    current_session = str(current.get("session_date") or "")
    previous_session = str(previous.get("session_date") or "")
    new_completed_session = bool(current_session and previous_session and current_session != previous_session)
    common = {"price": price, "previous_price": previous_price, "observed_at_utc": observed}

    if quote_is_fresh and opening is not None and prior_close not in (None, 0):
        gap_pct = (opening / prior_close - 1) * 100
        if abs(gap_pct) >= 4:
            direction = "up" if gap_pct > 0 else "down"
            events.append(
                _event(
                    "Large Price Gap",
                    f"gap_{direction}",
                    symbol,
                    f"{symbol} opened {abs(gap_pct):.2f}% {direction} versus the verified previous close.",
                    source,
                    reliability,
                    88,
                    {**common, "open": opening, "previous_close": prior_close, "gap_pct": round(gap_pct, 3)},
                    token=f"gap:{session}:{direction}",
                    impact=min(92, 70 + int(abs(gap_pct) * 2)),
                    facts=(f"Open: {opening}", f"Previous close: {prior_close}"),
                )
            )

    rel_volume = _number(current.get("relative_volume"))
    prior_rel_volume = _number(previous.get("relative_volume"))
    if new_completed_session and rel_volume is not None and prior_rel_volume is not None and prior_rel_volume <= 2 and rel_volume > 2:
        events.append(
            _event(
                "Relative Volume",
                "relative_volume_above_2x",
                symbol,
                f"{symbol} verified relative volume reached {rel_volume:.2f}x, above the 2.0x threshold.",
                source,
                reliability,
                86,
                {**common, "relative_volume": rel_volume},
                token=f"relative-volume:{session}:above-2x",
                impact=min(82, 62 + int((rel_volume - 2) * 8)),
                facts=(f"Relative volume: {rel_volume:.2f}x",),
            )
        )
    elif new_completed_session and rel_volume is not None and prior_rel_volume is not None and prior_rel_volume <= 1.5 and rel_volume >= 1.5:
        events.append(
            _event(
                "Unusual Volume",
                "unusual_volume",
                symbol,
                f"{symbol} verified relative volume reached {rel_volume:.2f}x.",
                source,
                reliability,
                78,
                {**common, "relative_volume": rel_volume},
                token=f"unusual-volume:{session}",
                facts=(f"Relative volume: {rel_volume:.2f}x",),
            )
        )

    realized = _number(current.get("realized_volatility_20d_pct"))
    prior_realized = _number(previous.get("realized_volatility_20d_pct"))
    if new_completed_session and _crossed(prior_realized, realized, 45, "above"):
        events.append(
            _event(
                "High Volatility",
                "realized_volatility_above_45",
                symbol,
                f"{symbol} 20-session annualized realized volatility crossed above 45%." ,
                source,
                reliability,
                76,
                {**common, "realized_volatility_20d_pct": realized, "previous_value": prior_realized},
                token=f"high-vol:{session}:45",
                facts=(f"Current realized volatility: {realized:.2f}%", f"Previous: {prior_realized:.2f}%"),
            )
        )

    high_52w = _number(current.get("prior_52w_high"))
    low_52w = _number(current.get("prior_52w_low"))
    if quote_is_fresh and price is not None and previous_price is not None and high_52w is not None:
        if previous_price <= high_52w < price:
            events.append(
                _event(
                    "52 Week Breakout", "breakout_52w", symbol,
                    f"{symbol} crossed above the verified prior 52-week high of {high_52w:.4f}.",
                    source, reliability, 83,
                    {**common, "prior_52w_high": high_52w}, token=f"52w-high:{session}",
                    facts=(f"Price: {price}", f"Prior 52-week high: {high_52w}"),
                )
            )
    if quote_is_fresh and price is not None and previous_price is not None and low_52w is not None:
        if previous_price >= low_52w > price:
            events.append(
                _event(
                    "52 Week Breakdown", "breakdown_52w", symbol,
                    f"{symbol} crossed below the verified prior 52-week low of {low_52w:.4f}.",
                    source, reliability, 83,
                    {**common, "prior_52w_low": low_52w}, token=f"52w-low:{session}",
                    facts=(f"Price: {price}", f"Prior 52-week low: {low_52w}"),
                )
            )

    ma20 = _number(current.get("ma20"))
    prior_ma20 = _number(previous.get("ma20"))
    if quote_is_fresh and price is not None and previous_price is not None and ma20 is not None and prior_ma20 is not None:
        prior_distance = previous_price - prior_ma20
        distance = price - ma20
        if prior_distance <= 0 < distance or prior_distance >= 0 > distance:
            direction = "bullish" if distance > 0 else "bearish"
            events.append(
                _event(
                    "Trend Reversal", f"price_ma20_{direction}", symbol,
                    f"{symbol} price crossed the 20-session moving average in a {direction} direction.",
                    source, reliability, 68,
                    {**common, "ma20": ma20, "previous_ma20": prior_ma20},
                    token=f"price-ma20:{session}:{direction}",
                    facts=(f"Price: {price}", f"MA20: {ma20}"),
                    contradicting=("A single moving-average cross can reverse without follow-through.",),
                )
            )

    ma50 = _number(current.get("ma50"))
    prior_ma50 = _number(previous.get("ma50"))
    if new_completed_session and None not in (ma20, ma50, prior_ma20, prior_ma50):
        prior_spread = float(prior_ma20) - float(prior_ma50)
        spread = float(ma20) - float(ma50)
        if prior_spread <= 0 < spread or prior_spread >= 0 > spread:
            direction = "bullish" if spread > 0 else "bearish"
            events.append(
                _event(
                    "Moving Average Crossover", f"ma20_ma50_{direction}", symbol,
                    f"{symbol} MA20 crossed MA50 in a {direction} direction.",
                    source, reliability, 72,
                    {**common, "ma20": ma20, "ma50": ma50},
                    token=f"ma20-ma50:{session}:{direction}",
                    facts=(f"MA20: {ma20}", f"MA50: {ma50}"),
                    contradicting=("Moving-average signals are lagging indicators.",),
                )
            )

    rsi = _number(current.get("rsi14"))
    prior_rsi = _number(previous.get("rsi14"))
    for level, direction, label in ((70, "above", "overbought"), (30, "below", "oversold")):
        if new_completed_session and _crossed(prior_rsi, rsi, level, direction):
            events.append(
                _event(
                    "RSI Extreme", f"rsi_{label}", symbol,
                    f"{symbol} RSI14 crossed into the {label} regime at {rsi:.2f}.",
                    source, reliability, 70,
                    {**common, "rsi14": rsi, "previous_rsi14": prior_rsi},
                    token=f"rsi:{session}:{label}",
                    contradicting=("An RSI extreme is not a standalone reversal signal.",),
                )
            )

    macd = _number(current.get("macd"))
    signal = _number(current.get("macd_signal"))
    prior_macd = _number(previous.get("macd"))
    prior_signal = _number(previous.get("macd_signal"))
    if new_completed_session and None not in (macd, signal, prior_macd, prior_signal):
        prior_spread = float(prior_macd) - float(prior_signal)
        spread = float(macd) - float(signal)
        if prior_spread <= 0 < spread or prior_spread >= 0 > spread:
            direction = "bullish" if spread > 0 else "bearish"
            events.append(
                _event(
                    "MACD Crossover", f"macd_{direction}", symbol,
                    f"{symbol} MACD crossed its signal line in a {direction} direction.",
                    source, reliability, 70,
                    {**common, "macd": macd, "macd_signal": signal},
                    token=f"macd:{session}:{direction}",
                    contradicting=("MACD crossovers can lag fast price reversals.",),
                )
            )
    return events


def detect_options_events(current: dict[str, Any], previous: dict[str, Any] | None) -> list[ObservedEvent]:
    if not previous:
        return []
    symbol = str(current.get("symbol") or "").upper()
    source = str(current.get("source") or "Data unavailable.")
    reliability = int(current.get("data_reliability") or 0)
    observed = str(current.get("observed_at_utc") or utc_now())
    events: list[ObservedEvent] = []
    fields = (
        ("call_wall", "Call Wall Change", "call_wall_change", 58),
        ("put_wall", "Put Wall Change", "put_wall_change", 58),
        ("max_pain", "Max Pain Change", "max_pain_change", 45),
        ("gamma_flip", "Gamma Flip Change", "gamma_flip_change", 76),
    )
    for field, category, event_type, impact in fields:
        old = _number(previous.get(field))
        new = _number(current.get(field))
        if old is None or new is None or old == new:
            continue
        events.append(
            _event(
                category, event_type, symbol,
                f"{symbol} {field.replace('_', ' ')} changed from {old:g} to {new:g} in verified snapshots.",
                source, reliability, 82,
                {"previous": old, "current": new, "observed_at_utc": observed},
                token=f"{field}:{old:g}:{new:g}:{observed[:13]}", impact=impact,
                facts=(f"Previous: {old:g}", f"Current: {new:g}"),
            )
        )
    for field, category, event_type in (
        ("total_options_volume", "Options Volume Spike", "options_volume_spike"),
        ("total_open_interest", "Open Interest Spike", "open_interest_spike"),
    ):
        old = _number(previous.get(field))
        new = _number(current.get(field))
        if old in (None, 0) or new is None:
            continue
        ratio = new / old
        if ratio >= 1.75:
            events.append(
                _event(
                    category, event_type, symbol,
                    f"{symbol} {field.replace('_', ' ')} increased to {ratio:.2f}x the previous verified snapshot.",
                    source, reliability, 80,
                    {"previous": old, "current": new, "ratio": round(ratio, 3), "observed_at_utc": observed},
                    token=f"{field}:{observed[:13]}",
                    facts=(f"Current: {new:g}", f"Previous: {old:g}"),
                )
            )
    return events


def _vix_regime(value: float) -> str:
    if value < 15:
        return "Low"
    if value < 20:
        return "Normal"
    if value < 30:
        return "Elevated"
    return "Crisis"


def detect_macro_events(current: dict[str, Any], previous: dict[str, Any] | None) -> list[ObservedEvent]:
    if not previous:
        return []
    events: list[ObservedEvent] = []
    observed = str(current.get("observed_at_utc") or utc_now())
    source = str(current.get("source") or "Data unavailable.")
    reliability = int(current.get("data_reliability") or 0)
    vix = _number(current.get("vix"))
    old_vix = _number(previous.get("vix"))
    if vix is not None and old_vix is not None and _vix_regime(vix) != _vix_regime(old_vix):
        old_regime, new_regime = _vix_regime(old_vix), _vix_regime(vix)
        events.append(
            _event(
                "VIX Regime Change", "vix_regime_change", "^VIX",
                f"VIX moved from the {old_regime} regime ({old_vix:.2f}) to {new_regime} ({vix:.2f}).",
                source, reliability, 88,
                {"previous": old_vix, "current": vix, "previous_regime": old_regime, "current_regime": new_regime, "observed_at_utc": observed},
                token=f"vix:{old_regime}:{new_regime}:{observed[:13]}",
                impact=86 if new_regime == "Crisis" else 72,
                facts=(f"Current VIX: {vix:.2f}", f"Previous VIX: {old_vix:.2f}"),
            )
        )
    yield_10y = _number(current.get("us10y"))
    old_yield = _number(previous.get("us10y"))
    if yield_10y is not None and old_yield is not None:
        basis_points = (yield_10y - old_yield) * 100
        if abs(basis_points) >= 10:
            direction = "rose" if basis_points > 0 else "fell"
            events.append(
                _event(
                    "Treasury Yield Change", "us10y_move_10bp", "US10Y",
                    f"US 10-year Treasury yield {direction} {abs(basis_points):.1f} basis points between verified snapshots.",
                    source, reliability, 87,
                    {"previous": old_yield, "current": yield_10y, "basis_points": round(basis_points, 2), "observed_at_utc": observed},
                    token=f"us10y:{observed[:13]}:{'up' if basis_points > 0 else 'down'}",
                    impact=min(90, 68 + int(abs(basis_points) / 2)),
                    facts=(f"Current yield: {yield_10y:.3f}%", f"Previous yield: {old_yield:.3f}%"),
                )
            )
    dxy = _number(current.get("dxy"))
    old_dxy = _number(previous.get("dxy"))
    upper = _number(current.get("dxy_prior_20d_high"))
    lower = _number(current.get("dxy_prior_20d_low"))
    if None not in (dxy, old_dxy, upper) and float(old_dxy) <= float(upper) < float(dxy):
        events.append(
            _event(
                "Dollar Index Breakout", "dxy_breakout", "DXY",
                f"DXY crossed above its verified prior 20-session high of {upper:.3f}.",
                source, reliability, 82,
                {"previous": old_dxy, "current": dxy, "prior_20d_high": upper, "observed_at_utc": observed},
                token=f"dxy-high:{observed[:10]}",
                facts=(f"DXY: {dxy:.3f}", f"Prior 20-day high: {upper:.3f}"),
            )
        )
    if None not in (dxy, old_dxy, lower) and float(old_dxy) >= float(lower) > float(dxy):
        events.append(
            _event(
                "Dollar Index Breakout", "dxy_breakdown", "DXY",
                f"DXY crossed below its verified prior 20-session low of {lower:.3f}.",
                source, reliability, 82,
                {"previous": old_dxy, "current": dxy, "prior_20d_low": lower, "observed_at_utc": observed},
                token=f"dxy-low:{observed[:10]}",
                facts=(f"DXY: {dxy:.3f}", f"Prior 20-day low: {lower:.3f}"),
            )
        )
    return events
