# Improvement Proposal: Decision Journal Automation

## Problem

The project has no persistent ingestion pipeline, verified market-price feed,
exchange calendar, scheduler, or automated performance calculator. A schema can
preserve recommendations, but it cannot yet evaluate outcomes automatically.

## Why it matters

Manual price collection introduces hindsight bias, inconsistent measurement
windows, transcription errors, and selective review. Those defects would make
win rate, drawdown, confidence calibration, and thesis attribution unreliable.

## Proposed solution

Build an append-only journal service that validates each thesis at publication,
captures a source-stamped executable reference price, and schedules outcome
measurements after 1, 5, and 21 trading sessions. Calculate directional returns,
maximum favorable excursion, and maximum adverse excursion from adjusted market
data. Generate a versioned monthly review only after completeness checks pass.

## Expected benefit

- Reproducible performance measurement without look-ahead edits.
- Comparable thesis outcomes across time and market regimes.
- Evidence-based confidence calibration and false-positive analysis.
- A defensible audit trail for methodology changes.

## Estimated implementation effort

Medium: approximately 3-5 engineering days for a reliable first version after a
market-data provider and deployment environment are selected.

## Required APIs, software, or infrastructure

- A licensed, timestamped US equities feed with adjusted OHLCV, intraday quotes,
  corporate actions, and stable symbol identifiers.
- An exchange calendar covering holidays, shortened sessions, and halts.
- SQLite for a single-user local deployment or PostgreSQL for a scheduled,
  multi-process deployment.
- A scheduler with persistent retries and failure alerts.
- Schema validation, immutable audit history, automated tests, and encrypted
  secret storage.

Options recommendations would additionally require timestamped options trades,
quotes, open interest, implied volatility, and contract reference data. Without
that feed, options outcomes and flow attribution must remain `Data unavailable.`

## Priority

Critical

