# USA Market Institutional Trading Desk

This Windows-native pipeline collects source-stamped market data, sends the
validated packet to OpenAI Responses with a strict JSON schema, renders dark
HTML and Markdown reports, records the complete JSON audit artifact, emails the
report, and maintains the Decision Journal.

## Run

```powershell
.\run_hourly.ps1
```

The SMTP app password is stored as a Windows DPAPI-protected value in
`.secrets/smtp_password.dpapi`. It can only be decrypted by the Windows user
that configured it on this machine.

To rotate the SMTP app password, run `scripts\set-smtp-secret.ps1` interactively
under the same Windows account used by the scheduled task.

Reports are written under `reports\YYYY\MM\DD`, and detailed execution logs are
written as JSON Lines under `logs`.

## Dashboard

Start the local institutional dashboard with:

```powershell
.\run_dashboard.ps1
```

Open `http://127.0.0.1:8501`. The dashboard reads the existing report archive,
Decision Journal, and structured logs; it does not invoke collectors, the AI
model, or email delivery. New reports are detected automatically, expensive
archive reads are cached, and data views refresh every 30 seconds.

Dashboard-only preferences and watchlists are stored in
`config\dashboard.json`. Credential fields are masked and only nonblank
replacement values are written to the existing `.env`. Saving a new scheduler
interval is the only dashboard action that can explicitly re-register the
existing hourly task.

## Data limitations

Polygon/Massive and Finnhub independently validate five core price series each
hour. FMP validates supported end-of-day symbols and supplies earnings,
financial statements, and analyst estimates. Alpha Vantage performs daily SPY
price and NVDA insider cross-checks under its 25-call daily free limit. Yahoo
supplies broad historical-price fallback, FRED supplies macro series, Benzinga
supplies news/calendar/ratings/options flow, and NewsAPI provides independent
news coverage.

Nasdaq supplies low-rated options and ownership fallbacks because Polygon
option snapshots are not included in the configured plan. FMP Basic is limited
to 250 calls per day and has symbol- and endpoint-level restrictions, so only
live-tested entitlements are scheduled. Dealer gamma, gamma flip, dark-pool
activity, and verified real-time institutional flows remain `Data unavailable.`
