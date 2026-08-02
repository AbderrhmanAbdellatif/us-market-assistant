# Decision Journal

This directory is the durable record for investment theses. Each actionable
recommendation is written as one JSON object per line in `theses.jsonl` and
must validate against `thesis.schema.json`.

## Recording rules

- Record the thesis at publication time. Do not rewrite original evidence,
  confidence, reliability, risks, or invalidation conditions after the fact.
- Keep original thesis records immutable. Append measured outcomes to
  `outcome_events.jsonl` when their measurement windows have elapsed.
- Use source timestamps and source identifiers for every price and evidence
  item.
- Measure long returns as `(exit / entry) - 1` and short returns as
  `(entry / exit) - 1`.
- Use corporate-action-adjusted prices for performance calculations.
- Mark unavailable observations as `null`; never estimate a missing value.
- A methodology change requires measured historical evidence and an associated
  Improvement Proposal.

## Review windows

- `1d`: first eligible close at least one trading session after publication.
- `1w`: first eligible close at least five trading sessions after publication.
- `1m`: first eligible close at least 21 trading sessions after publication.

These conventions must remain unchanged within a performance series. Any
future change starts a new methodology version so results remain comparable.

Monthly reviews are generated under `reports/performance/YYYY-MM`. Methodology
changes are proposed only when an explicit measured trigger and minimum sample
size are met.

