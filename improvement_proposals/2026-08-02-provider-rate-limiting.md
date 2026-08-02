# Improvement Proposal: Shared Provider Rate Governance

## Problem

The live Phase 4 NVDA collection received Polygon HTTP 429 responses when
multiple benchmark and symbol requests were issued concurrently. Retry logic
recovered the data, but the collection took longer and used avoidable requests.
Each pipeline currently governs its own call timing, so the hourly report,
alert engine, and research worker can compete for the same provider quota.

## Why it matters

Rate-limit collisions increase answer latency, create intermittent coverage
gaps, and can lower Data Reliability during the exact periods when simultaneous
research and alert activity is most valuable. Retries protect correctness but
do not coordinate quota consumption across processes.

## Proposed solution

Add a provider-aware, cross-process token bucket backed by SQLite. Persist the
last call, retry-after deadline, endpoint cost, and daily usage for each API.
Require all three collectors to acquire a provider token before a network call,
while preserving each pipeline's existing collection and delivery behavior.
Prioritize Critical alert calls, then interactive foreground research, then
hourly and background refresh work.

## Expected benefit

Eliminate locally caused 429 collisions, reduce tail latency, and preserve
provider coverage during concurrent runs. The exact latency improvement is
Data unavailable until one week of before-and-after telemetry is collected;
success should be measured by 429 count, p50/p95 collection time, retry count,
and provider-completeness rate.

## Estimated implementation effort

Medium: 1-2 engineering days, plus one week of passive outcome measurement.

## Required APIs, software, or infrastructure

- Existing SQLite runtime with a dedicated rate-governor database.
- Per-provider quota and endpoint-cost configuration.
- Existing JSON Lines logs extended with wait time and quota outcome fields.
- No new paid service is required.

## Priority

High
