from __future__ import annotations

import asyncio
import argparse
import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from openai import AsyncOpenAI


ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def compact_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        message = payload.get("message") or payload.get("error") or payload.get("errors")
        if message:
            return str(message)[:240]
    except (ValueError, AttributeError):
        pass
    return response.text.replace("\n", " ")[:240]


async def probe_http(
    client: httpx.AsyncClient,
    name: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    count_path: tuple[str, ...] = (),
    required: bool = True,
) -> dict[str, Any]:
    try:
        response = await client.get(url, params=params, headers=headers)
        result: dict[str, Any] = {
            "provider": name,
            "http_status": response.status_code,
            "required": required,
        }
        if response.is_success:
            try:
                payload: Any = response.json()
            except ValueError:
                result["status"] = "non_json_response"
                result["content_type"] = response.headers.get("content-type")
                result["detail"] = response.text.replace("\n", " ")[:160]
                return result
            if isinstance(payload, dict):
                result["top_level_keys"] = sorted(str(key) for key in payload)[:20]
                logical_error = next(
                    (
                        payload.get(key)
                        for key in ("Error Message", "Note", "Information", "error", "message")
                        if payload.get(key)
                    ),
                    None,
                )
                if logical_error:
                    result["status"] = "logical_error"
                    result["detail"] = str(logical_error)[:240]
                    return result
            for key in count_path:
                payload = payload.get(key, []) if isinstance(payload, dict) else []
            result["records"] = len(payload) if isinstance(payload, list) else int(bool(payload))
            result["status"] = "ok"
        else:
            result["status"] = "unavailable_or_not_entitled"
            result["detail"] = compact_error(response)
        return result
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": name,
            "status": "error",
            "required": required,
            "detail": f"{type(exc).__name__}: {exc}"[:240],
        }


async def probe_openai() -> dict[str, Any]:
    try:
        client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"], timeout=60.0, max_retries=1)
        response = await client.responses.create(
            model="gpt-5.6-sol",
            input="Return a JSON object whose ok field is true.",
            reasoning={"effort": "medium"},
            text={
                "verbosity": "low",
                "format": {
                    "type": "json_schema",
                    "name": "provider_smoke",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["ok"],
                        "properties": {"ok": {"type": "boolean"}},
                    },
                },
            },
        )
        parsed = json.loads(response.output_text)
        return {
            "provider": "openai_responses",
            "status": "ok" if parsed == {"ok": True} else "invalid_response",
            "model": response.model,
            "response_id_present": bool(response.id),
            "usage_present": response.usage is not None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": "openai_responses",
            "status": "error",
            "detail": f"{type(exc).__name__}: {exc}"[:500],
        }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-openai", action="store_true")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    required = {
        "polygon": "POLYGON_API_KEY",
        "benzinga": "BENZINGA_API_KEY",
        "newsapi": "NEWSAPI_API_KEY",
        "fred": "FRED_API_KEY",
        "finnhub": "FINNHUB_API_KEY",
        "alpha_vantage": "ALPHA_VANTAGE_API_KEY",
        "fmp": "FMP_API_KEY",
        "openai": "OPENAI_API_KEY",
    }
    missing = [name for name, variable in required.items() if not os.getenv(variable)]
    if missing:
        print(json.dumps({"success": False, "missing_credentials": missing}, indent=2))
        return 1

    today = date.today()
    recent_start = today - timedelta(days=14)
    benzinga_auth = {"token": os.environ["BENZINGA_API_KEY"]}
    benzinga_headers = {"Accept": "application/json"}
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
        tasks = [
            probe_http(
                client,
                "polygon_equity_bars",
                f"https://api.polygon.io/v2/aggs/ticker/SPY/range/1/day/{recent_start}/{today}",
                params={"adjusted": "true", "sort": "asc", "apiKey": os.environ["POLYGON_API_KEY"]},
                count_path=("results",),
            ),
            probe_http(
                client,
                "polygon_option_chain",
                "https://api.polygon.io/v3/snapshot/options/SPY",
                params={"limit": 10, "apiKey": os.environ["POLYGON_API_KEY"]},
                count_path=("results",),
                required=False,
            ),
            probe_http(
                client,
                "benzinga_news",
                "https://api.benzinga.com/api/v2/news",
                params={**benzinga_auth, "tickers": "SPY", "pageSize": 2},
                headers=benzinga_headers,
            ),
            probe_http(
                client,
                "benzinga_earnings",
                "https://api.benzinga.com/api/v2.1/calendar/earnings",
                params={**benzinga_auth, "parameters[date_from]": today.isoformat(), "parameters[date_to]": (today + timedelta(days=7)).isoformat(), "pagesize": 2},
                headers=benzinga_headers,
                count_path=("earnings",),
            ),
            probe_http(
                client,
                "benzinga_ratings",
                "https://api.benzinga.com/api/v2.1/calendar/ratings",
                params={**benzinga_auth, "parameters[date_from]": recent_start.isoformat(), "parameters[date_to]": today.isoformat(), "pagesize": 2},
                headers=benzinga_headers,
                count_path=("ratings",),
            ),
            probe_http(
                client,
                "benzinga_option_activity",
                "https://api.benzinga.com/api/v1/signal/option_activity",
                params={**benzinga_auth, "parameters[date_from]": recent_start.isoformat(), "parameters[date_to]": today.isoformat(), "pageSize": 2},
                headers=benzinga_headers,
                count_path=("option_activity",),
            ),
            probe_http(
                client,
                "newsapi_everything",
                "https://newsapi.org/v2/everything",
                params={"q": "US stocks", "pageSize": 2, "sortBy": "publishedAt"},
                headers={"X-Api-Key": os.environ["NEWSAPI_API_KEY"]},
                count_path=("articles",),
            ),
            probe_http(
                client,
                "fred_observations",
                "https://api.stlouisfed.org/fred/series/observations",
                params={
                    "series_id": "DGS10",
                    "api_key": os.environ["FRED_API_KEY"],
                    "file_type": "json",
                    "sort_order": "desc",
                    "limit": 2,
                },
                count_path=("observations",),
            ),
            probe_http(
                client,
                "finnhub_quote",
                "https://finnhub.io/api/v1/quote",
                params={"symbol": "SPY", "token": os.environ["FINNHUB_API_KEY"]},
            ),
            probe_http(
                client,
                "finnhub_earnings_calendar",
                "https://finnhub.io/api/v1/calendar/earnings",
                params={
                    "from": today.isoformat(),
                    "to": (today + timedelta(days=3)).isoformat(),
                    "token": os.environ["FINNHUB_API_KEY"],
                },
                count_path=("earningsCalendar",),
                required=False,
            ),
            probe_http(
                client,
                "finnhub_insider_transactions",
                "https://finnhub.io/api/v1/stock/insider-transactions",
                params={"symbol": "NVDA", "token": os.environ["FINNHUB_API_KEY"]},
                count_path=("data",),
                required=False,
            ),
            probe_http(
                client,
                "finnhub_recommendation_trends",
                "https://finnhub.io/api/v1/stock/recommendation",
                params={"symbol": "NVDA", "token": os.environ["FINNHUB_API_KEY"]},
                required=False,
            ),
            probe_http(
                client,
                "finnhub_institutional_ownership",
                "https://finnhub.io/api/v1/stock/institutional-ownership",
                params={"symbol": "NVDA", "token": os.environ["FINNHUB_API_KEY"]},
                count_path=("ownership",),
                required=False,
            ),
            probe_http(
                client,
                "fmp_quote",
                "https://financialmodelingprep.com/stable/quote",
                params={"symbol": "SPY", "apikey": os.environ["FMP_API_KEY"]},
            ),
            probe_http(
                client,
                "fmp_earnings_calendar",
                "https://financialmodelingprep.com/stable/earnings-calendar",
                params={
                    "from": today.isoformat(),
                    "to": (today + timedelta(days=3)).isoformat(),
                    "apikey": os.environ["FMP_API_KEY"],
                },
                required=False,
            ),
            probe_http(
                client,
                "fmp_economic_calendar",
                "https://financialmodelingprep.com/stable/economic-calendar",
                params={
                    "from": today.isoformat(),
                    "to": (today + timedelta(days=3)).isoformat(),
                    "apikey": os.environ["FMP_API_KEY"],
                },
                required=False,
            ),
            probe_http(
                client,
                "fmp_insider_transactions",
                "https://financialmodelingprep.com/stable/insider-trading/search",
                params={"symbol": "NVDA", "page": 0, "limit": 5, "apikey": os.environ["FMP_API_KEY"]},
                required=False,
            ),
            probe_http(
                client,
                "fmp_income_statement",
                "https://financialmodelingprep.com/stable/income-statement",
                params={"symbol": "NVDA", "limit": 4, "apikey": os.environ["FMP_API_KEY"]},
                required=False,
            ),
            probe_http(
                client,
                "fmp_analyst_estimates",
                "https://financialmodelingprep.com/stable/analyst-estimates",
                params={"symbol": "NVDA", "period": "annual", "page": 0, "limit": 4, "apikey": os.environ["FMP_API_KEY"]},
                required=False,
            ),
        ]
        results = await asyncio.gather(*tasks)
        await asyncio.sleep(1.1)
        results.append(
            await probe_http(
                client,
                "alpha_vantage_quote",
                "https://www.alphavantage.co/query",
                params={
                    "function": "GLOBAL_QUOTE",
                    "symbol": "SPY",
                    "apikey": os.environ["ALPHA_VANTAGE_API_KEY"],
                },
                count_path=("Global Quote",),
            )
        )
        await asyncio.sleep(1.1)
        results.append(
            await probe_http(
                client,
                "alpha_vantage_insider_transactions",
                "https://www.alphavantage.co/query",
                params={
                    "function": "INSIDER_TRANSACTIONS",
                    "symbol": "NVDA",
                    "apikey": os.environ["ALPHA_VANTAGE_API_KEY"],
                },
                count_path=("data",),
                required=False,
            )
        )
    if not args.skip_openai:
        results.append(await probe_openai())
    success = all(
        result.get("status") == "ok" for result in results if result.get("required", True)
    )
    print(json.dumps({"success": success, "results": results}, ensure_ascii=True, indent=2))
    return 0 if success else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
