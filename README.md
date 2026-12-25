# US Market Assistant

An assistant for questions about US stocks. A language model writes the answer.
Ordinary code then checks it: facts without a source are removed, and an answer
that is surer than its data goes back to be written again.

> **Research only.** It reads market data and writes text. It has no broker
> account and no code that places orders, and nothing it writes is investment
> advice.

## How an answer is made

```mermaid
flowchart LR
    Q[Question] --> C[Collect fresh data<br/>from several providers]
    C --> P[Data packet<br/>source IDs and a reliability score]
    P --> M[OpenAI model<br/>strict JSON schema]
    M --> V{Checks in code}
    V -- pass --> A[Answer with its sources]
    V -- "fail: the errors go back, 3 attempts at most" --> M
```

The model never decides whether its own answer is good enough. The checks are
plain Python in [`research_assistant/model.py`](research_assistant/model.py) and
[`trading_desk/ai.py`](trading_desk/ai.py):

| When the answer | the code |
|---|---|
| states a fact without a source from the data packet | removes that statement |
| is more confident than the reliability score of the data | refuses the answer |
| recommends an action while the data scores below 65 | refuses it: the default is "No actionable edge." |
| says buy or sell without two independent, freshly read providers | refuses it |
| says buy or sell without contrary evidence and a condition that would prove it wrong | refuses it |

The hourly report is not checked for the first and the fourth row; these hold for
the research assistant.

After three refused attempts the request fails. No unchecked answer is shown.

## What is in it

| Part | Folder | What it does |
|---|---|---|
| Research assistant | `research_assistant/` | answers questions on one stock, a comparison, an event or unusual options activity |
| Hourly report | `trading_desk/` | collects data, writes a checked report and keeps a journal of past views and what became of them |
| Alerts | `alert_engine/` | watches prices, options and macro data; only alerts marked Critical are mailed |
| Dashboard | `dashboard/` | Streamlit pages over the saved reports, alerts and journal |

An open conversation is refreshed every five minutes, but the model is called
again only when the data has really changed: the packet is hashed without its
timestamps and compared with the last one.

Data comes from Polygon, Finnhub, Financial Modeling Prep, Alpha Vantage, FRED,
Benzinga, NewsAPI, Yahoo, Nasdaq and the SEC. A figure that no provider gives is
written as `Data unavailable.`

## Run it

It runs on **Windows** with Python 3.12: it uses PowerShell, the Task Scheduler
and Windows file locks and password protection.

```powershell
pip install -r requirements.txt
copy .env.example .env        # then add your own API keys
.\run_hourly.ps1              # one report
.\run_dashboard.ps1           # http://127.0.0.1:8501
```

Before the first run:

- In `config\alerts.json` and `config\research_assistant.json`, put your own
  address in `sec_user_agent`. The SEC asks automated readers to say who they are.
- E-mail is off. To turn it on, fill in `smtp` in `config\settings.json`, set
  `enabled` to `true`, and store the app password with
  `scripts\set-smtp-secret.ps1`. It is encrypted for your Windows account.
- To answer questions and watch for alerts in the background, run
  `scripts\install_research_assistant.ps1` and `scripts\install_alert_engine.ps1`.

The dashboard has no sign-in and its settings page can change the API keys, so
keep it on your own computer.

## Tests

```powershell
pip install pytest
python -m pytest
```

56 tests, none of which calls a provider or the model. Three open dashboard
pages on a saved report, and are skipped until the hourly report has run once.

## Limits

- Free data plans have daily limits. Dealer gamma, dark-pool activity and
  real-time institutional flows are not available and are never estimated.
- The source check covers the statements in the evidence lists and the sections.
  The short direct answer at the top is free text, and only its confidence and
  its recommendation are checked.
- The checks do not prove that the reasoning is right.
- Cost per answer is not measured.

## Licence

[MIT](LICENSE)
