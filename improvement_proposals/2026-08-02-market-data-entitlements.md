# Improvement Proposal: Decision-Grade Positioning Data

## Problem

Live tests established that the configured Polygon plan supports aggregate bars
but rejects option-chain snapshots and batched stock snapshots with HTTP 403.
Finnhub, FMP, and Alpha Vantage now independently validate core prices and
selected insider and earnings records, but none of the configured subscriptions
provides decision-grade dealer positioning, dark-pool activity, or real-time
institutional flows. Nasdaq still supplies options open interest and ownership
as Low Reliability fallbacks.

## Why it matters

Options Data, Open Interest, and Institutional Holdings remain Low Reliability;
Dark Pool is unavailable. Live cross-source validation improved Insider
Transactions to Medium Reliability and raised the score from 51 to 57, but the
result still cannot clear the 65 actionability threshold. An option chain alone
would still not prove dealer-side positioning.

## Proposed solution

1. Upgrade Polygon/Massive only if the contracted plan includes option-chain
   snapshots and batched stock snapshots at an hourly production rate.
2. Evaluate a licensed dealer-positioning source with explicit methodology,
   trade-side classification, timestamp guarantees, and historical replay.
3. Add SEC EDGAR Form 4 and 13F ingestion as the authoritative ownership audit
   layer; retain explicit filing lags rather than treating it as real-time flow.
4. Do not label chain-derived gamma as dealer gamma unless the source establishes
   position sign or the report clearly identifies a scenario assumption.

## Expected benefit

If Options Data and Open Interest improve from Low to High Reliability while all
other categories remain unchanged, the score rises from 57 to approximately 68
under the current equal-weight formula. Dealer-side and dark-pool feeds would
improve positioning confidence further, but the exact gain is Data unavailable
until vendor coverage and latency are tested.

## Estimated implementation effort

High: 5-10 engineering days after entitlements and schemas are available.

## Required APIs, software, or infrastructure

- Polygon/Massive subscription with verified option and batch-snapshot rights.
- Licensed dealer-positioning and off-exchange print feed with historical replay.
- SEC EDGAR submissions/API ingestion with issuer CIK mapping.
- Provider conformance tests, timestamp SLAs, and monthly source reconciliation.

## Priority

Critical
