from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


ALIASES = {
    "NVIDIA": "NVDA",
    "NVIDIA'S": "NVDA",
    "PALANTIR": "PLTR",
    "BROADCOM": "AVGO",
    "MICROSOFT": "MSFT",
    "GOOGLE": "GOOGL",
    "ALPHABET": "GOOGL",
    "AMAZON": "AMZN",
    "META": "META",
    "TESLA": "TSLA",
    "TAIWAN SEMICONDUCTOR": "TSM",
    "TAIWAN SEMICONDUCTOR MANUFACTURING": "TSM",
    "BITCOIN": "BTC-USD",
    "ETHEREUM": "ETH-USD",
}

STOPWORDS = {
    "AI", "ALL", "ANALYZE", "AND", "ARE", "AFFECTING", "BUY", "COMPARE", "COMPANIES",
    "DID", "EVERY", "FALLING", "FIND", "FOR", "FROM", "IMPORTANT", "IS", "ME", "NEWS",
    "NOW", "OPPORTUNITY", "OPTIONS", "SELL", "SHOULD", "SHOW", "STOCKS", "THE", "TODAY",
    "UNUSUAL", "VS", "WHAT", "WHICH", "WHY", "WITH", "YESTERDAY",
}


@dataclass(frozen=True)
class ResearchIntent:
    kind: str
    symbols: tuple[str, ...]
    question: str
    broad_scan: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "symbols": list(self.symbols),
            "question": self.question,
            "broad_scan": self.broad_scan,
        }


def _known_symbols(universe: dict[str, list[str]], watchlists: dict[str, list[str]]) -> set[str]:
    values: set[str] = set()
    for symbols in universe.values():
        values.update(str(symbol).upper() for symbol in symbols)
    for symbols in watchlists.values():
        values.update(str(symbol).upper() for symbol in symbols)
    return values


def _explicit_symbols(question: str, known: set[str]) -> list[str]:
    upper = question.upper()
    discovered: list[tuple[int, str]] = []
    for alias, symbol in sorted(ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        match = re.search(rf"\b{re.escape(alias)}\b", upper)
        if match:
            discovered.append((match.start(), symbol))
    for match in re.finditer(r"(?<![A-Z0-9])\$?([A-Z][A-Z0-9.\-]{0,9})(?![A-Z0-9])", upper):
        token = match.group(1)
        if token in known or token not in STOPWORDS and (
            token.startswith("^") or "-" in token or len(token) <= 5
        ):
            discovered.append((match.start(), token))
    ordered: list[str] = []
    for _, symbol in sorted(discovered):
        if symbol not in ordered:
            ordered.append(symbol)
    return ordered


def parse_research_query(
    question: str,
    universe: dict[str, list[str]],
    watchlists: dict[str, list[str]],
    *,
    max_symbols: int = 8,
) -> ResearchIntent:
    normalized = " ".join(question.strip().split())
    if not normalized:
        raise ValueError("Enter a research question.")
    known = _known_symbols(universe, watchlists)
    symbols = _explicit_symbols(normalized, known)
    lowered = normalized.lower()
    broad_scan = False
    if "compare" in lowered or " vs " in f" {lowered} ":
        kind = "compare"
    elif "unusual options" in lowered or "options activity" in lowered:
        kind = "options_scan"
        broad_scan = not symbols
        symbols = symbols or list(universe.get("options_symbols", []))
    elif "biggest ai opportunity" in lowered or "ai opportunity" in lowered:
        kind = "opportunity_scan"
        broad_scan = not symbols
        symbols = symbols or list(watchlists.get("AI", universe.get("ai_semiconductors", [])))
    elif "benefit" in lowered and "news" in lowered:
        kind = "beneficiary_scan"
        broad_scan = not symbols
        symbols = symbols or list(watchlists.get("AI", [])) + list(watchlists.get("Energy", []))
    elif "what changed" in lowered or "since yesterday" in lowered:
        kind = "change"
    elif "why" in lowered and any(term in lowered for term in ("fall", "down", "drop", "rising", "up")):
        kind = "explain_move"
    elif "should i buy" in lowered or "should i sell" in lowered:
        kind = "decision"
    elif "every important event" in lowered or "all important event" in lowered:
        kind = "event_history"
    else:
        kind = "analyze"
    symbols = list(dict.fromkeys(str(symbol).upper() for symbol in symbols))[:max_symbols]
    if not symbols:
        raise ValueError("No ticker was identified. Include a ticker, for example: Analyze NVDA.")
    if kind == "compare" and len(symbols) < 2:
        raise ValueError("A comparison requires two tickers.")
    return ResearchIntent(kind=kind, symbols=tuple(symbols), question=normalized, broad_scan=broad_scan)
