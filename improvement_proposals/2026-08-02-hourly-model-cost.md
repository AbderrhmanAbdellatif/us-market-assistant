# Improvement Proposal: Evidence-Gated Model Routing

## Problem

Three verified GPT-5.6 Sol runs averaged 44,316 input tokens and 3,632 output
tokens. No run received cached-input tokens; nearly all input tokens were
reported as cache writes. Under the published standard pricing assumption of
$5 per million input tokens, $30 per million output tokens, and 1.25x billing
for cache writes, the observed workload calculates to about $0.39 per run,
$9.26 per day, or $277.86 per 30-day month at 24 runs per day.

A fourth live run used 56,588 input tokens and 3,328 output tokens. Its model
packet measured 175,738 characters, including 96,450 characters of company
intelligence. This confirmed that transport duplication, not only model choice,
was a material cost driver.

The actual invoiced amount is Data unavailable.

## Why it matters

The current 51/100 Data Reliability Score prohibits recommendations, yet the
frontier model runs every hour. Repeated cache writes also show that the current
hourly cadence is not receiving a prompt-cache read discount.

## Proposed solution

The first production change is evidence-preserving packet compaction. Keep all
raw data in the archived JSON, but send only recent transactions, recent ratings,
targeted fundamentals, current news, and higher-reliability ownership evidence
to the model. Record packet characters and actual API token usage on every run.

Run a shadow benchmark on at least 30 archived packets comparing GPT-5.6 Sol
high reasoning with GPT-5.6 Terra medium/high reasoning. Score factual accuracy,
unsupported claims, schema pass rate, confidence-cap compliance, red-team
quality, decision agreement, latency, and standard-list-price cost. Route
sub-threshold no-action packets to Terra only if it is non-inferior on every
safety and accuracy gate. Separately test explicit prompt-cache boundaries and
retention using measured cache-read rates.

Do not change production routing before the benchmark threshold is met.

The implemented compaction reduced the same packet from 175,738 to 116,660
characters, a measured 33.6% reduction, while leaving the archived source data
unchanged. The first scheduler-launched run after compaction used 38,447 input
tokens versus 56,588 before compaction, a measured 32.1% reduction. Total tokens
fell from 59,916 to 40,787, the model passed deterministic validation on its
first attempt, and the decision remained No Trade. This supports retaining the
compaction without changing the analytical methodology.

## Expected benefit

Terra's published token prices are 50% of Sol's. The theoretical maximum saving
is therefore about $138.93 per 30-day month at the observed workload; realized
savings are Data unavailable until the shadow benchmark measures output length,
cache behavior, and validation retries.

## Estimated implementation effort

Medium: 2-3 engineering days plus at least 30 paired runs.

## Required APIs, software, or infrastructure

- Existing OpenAI Responses API access to GPT-5.6 Sol and GPT-5.6 Terra.
- Versioned archived packet fixtures and an evaluation ledger.
- Automated claim-to-source, schema, confidence-cap, latency, and cost checks.
- OpenAI billing export to replace list-price calculations with invoiced cost.

## Priority

High
