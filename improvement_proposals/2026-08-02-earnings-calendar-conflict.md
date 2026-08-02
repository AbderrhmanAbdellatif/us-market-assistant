# Improvement Proposal: Issuer-Confirmed Event Calendar

## Problem

For the August 2, 2026 collection window, the filtered Benzinga endpoint
returned zero configured-universe earnings while Nasdaq returned seven events.
The system correctly retained the conflict and downgraded Earnings Data to Low
Reliability, but the report still requires manual event confirmation.

## Why it matters

Incorrect earnings timing creates gap risk and can invalidate entries,
invalidation levels, and 24-72 hour risk monitoring.

## Proposed solution

Add issuer investor-relations calendar links and SEC filing checks for every
universe event. Require two agreeing timestamped sources before an event is
promoted above Low Reliability. Record disagreements and source resolution in
the Decision Journal.

## Expected benefit

Eliminates single-calendar dependence and materially reduces event-timing false
positives. The exact reliability-score improvement is 5.5 points if Earnings
Data moves from Low to High under the current formula.

## Estimated implementation effort

Medium: 3-5 engineering days plus issuer mapping maintenance.

## Required APIs, software, or infrastructure

- SEC EDGAR submissions feed.
- Versioned issuer investor-relations URL registry.
- Optional second licensed corporate-events calendar for reconciliation.

## Priority

High
