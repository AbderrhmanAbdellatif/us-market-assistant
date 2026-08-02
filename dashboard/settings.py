from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from trading_desk.config import PROJECT_ROOT, load_settings


DASHBOARD_SETTINGS = PROJECT_ROOT / "config" / "dashboard.json"
ENV_PATH = PROJECT_ROOT / ".env"
TICKER_PATTERN = re.compile(r"^[A-Z0-9.\-^=]{1,15}$")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

DEFAULT_WATCHLISTS = {
    "AI": ["NVDA", "MSFT", "GOOGL", "AMZN", "META", "PLTR"],
    "Semiconductors": ["NVDA", "AMD", "AVGO", "TSM", "ASML", "ARM", "MU", "MRVL", "SMH"],
    "Software": ["MSFT", "ORCL", "CRM", "PLTR", "NOW", "CRWD", "PANW", "DDOG", "NET", "IGV"],
    "Defense": ["LMT", "RTX", "NOC", "GD", "KTOS", "AVAV", "ITA"],
    "Energy": ["XOM", "CVX", "OXY", "SLB", "XLE"],
    "Nuclear": ["CEG", "VST", "OKLO", "SMR", "NNE", "LEU", "CCJ", "URA"],
    "Crypto": ["BTC-USD", "ETH-USD", "COIN", "MSTR"],
}

DEFAULT_DASHBOARD_SETTINGS = {
    "theme": "Dark",
    "refresh_seconds": 30,
    "watchlists": DEFAULT_WATCHLISTS,
}

API_KEY_FIELDS = {
    "Polygon": "POLYGON_API_KEY",
    "Benzinga": "BENZINGA_API_KEY",
    "NewsAPI": "NEWSAPI_API_KEY",
    "FRED": "FRED_API_KEY",
    "Finnhub": "FINNHUB_API_KEY",
    "Alpha Vantage": "ALPHA_VANTAGE_API_KEY",
    "Financial Modeling Prep": "FMP_API_KEY",
    "OpenAI": "OPENAI_API_KEY",
}


@dataclass(frozen=True)
class SchedulerStatus:
    status: str
    enabled: bool | None
    last_run_time: str
    next_run_time: str
    last_result: int | None
    interval: str
    detail: str = ""


def _atomic_json_write(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_dashboard_settings(path: Path = DASHBOARD_SETTINGS) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        loaded = {}
    watchlists = {
        name: [str(symbol).upper() for symbol in loaded.get("watchlists", {}).get(name, defaults)]
        for name, defaults in DEFAULT_WATCHLISTS.items()
    }
    return {
        "theme": loaded.get("theme", DEFAULT_DASHBOARD_SETTINGS["theme"]),
        "refresh_seconds": int(loaded.get("refresh_seconds", 30)),
        "watchlists": watchlists,
    }


def save_dashboard_settings(value: dict[str, Any], path: Path = DASHBOARD_SETTINGS) -> None:
    _atomic_json_write(path, value)


def normalize_ticker(value: str) -> str:
    ticker = value.strip().upper()
    if not TICKER_PATTERN.fullmatch(ticker):
        raise ValueError("Ticker must be 1-15 uppercase letters, numbers, dots, dashes, carets, or equals signs")
    return ticker


def add_ticker(category: str, ticker: str, path: Path = DASHBOARD_SETTINGS) -> dict[str, Any]:
    settings = load_dashboard_settings(path)
    if category not in settings["watchlists"]:
        raise ValueError("Unknown watchlist category")
    normalized = normalize_ticker(ticker)
    values = settings["watchlists"][category]
    if normalized not in values:
        values.append(normalized)
    save_dashboard_settings(settings, path)
    return settings


def remove_ticker(category: str, ticker: str, path: Path = DASHBOARD_SETTINGS) -> dict[str, Any]:
    settings = load_dashboard_settings(path)
    if category not in settings["watchlists"]:
        raise ValueError("Unknown watchlist category")
    settings["watchlists"][category] = [
        value for value in settings["watchlists"][category] if value != ticker
    ]
    save_dashboard_settings(settings, path)
    return settings


def update_runtime_settings(email: str, interval_minutes: int, theme: str) -> None:
    if not EMAIL_PATTERN.fullmatch(email.strip()):
        raise ValueError("Enter a valid email address")
    if interval_minutes < 15 or interval_minutes > 1440:
        raise ValueError("Scheduler interval must be between 15 and 1440 minutes")
    if theme not in {"Dark", "Light", "System"}:
        raise ValueError("Unknown theme")
    settings_path = PROJECT_ROOT / "config" / "settings.json"
    settings = load_settings()
    settings["smtp"]["to_addresses"] = [email.strip()]
    settings["scheduler"]["interval_minutes"] = interval_minutes
    _atomic_json_write(settings_path, settings)
    dashboard = load_dashboard_settings()
    dashboard["theme"] = theme
    save_dashboard_settings(dashboard)


def update_api_keys(replacements: dict[str, str], env_path: Path = ENV_PATH) -> int:
    allowed = set(API_KEY_FIELDS.values())
    updates = {name: value.strip() for name, value in replacements.items() if value.strip()}
    if not updates:
        return 0
    if set(updates) - allowed:
        raise ValueError("Unknown API key field")
    if not env_path.exists():
        raise ValueError(
            "No .env file is present. On Streamlit Community Cloud, set API keys in the app's "
            "Secrets panel instead; the container filesystem is ephemeral and .env is not deployed."
        )
    lines = env_path.read_text(encoding="utf-8").splitlines()
    found: set[str] = set()
    output: list[str] = []
    for line in lines:
        name = line.split("=", 1)[0] if "=" in line else ""
        if name in updates:
            output.append(f"{name}={updates[name]}")
            found.add(name)
        else:
            output.append(line)
    for name in sorted(set(updates) - found):
        output.append(f"{name}={updates[name]}")
    with env_path.open("r+", encoding="utf-8", newline="\n") as handle:
        handle.seek(0)
        handle.write("\n".join(output) + "\n")
        handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())
    return len(updates)


def scheduler_status() -> SchedulerStatus:
    task_name = load_settings()["scheduler"]["task_name"]
    script = (
        f"$t=Get-ScheduledTask -TaskName '{task_name}';"
        f"$i=Get-ScheduledTaskInfo -TaskName '{task_name}';"
        "[pscustomobject]@{status=[string]$t.State;enabled=$t.Settings.Enabled;"
        "last_run_time=$i.LastRunTime.ToString('o');next_run_time=$i.NextRunTime.ToString('o');"
        "last_result=$i.LastTaskResult;interval=$t.Triggers.Repetition.Interval}|ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            cwd=PROJECT_ROOT,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=15,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip()[-300:])
        payload = json.loads(completed.stdout)
        return SchedulerStatus(**payload)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, RuntimeError) as exc:
        return SchedulerStatus(
            status="Data unavailable.",
            enabled=None,
            last_run_time="Data unavailable.",
            next_run_time="Data unavailable.",
            last_result=None,
            interval="Data unavailable.",
            detail=str(exc)[:300],
        )


def reinstall_scheduler() -> tuple[bool, str]:
    script = PROJECT_ROOT / "scripts" / "install_scheduler.ps1"
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            cwd=PROJECT_ROOT,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Task Scheduler is only available on Windows: {exc}"[:1000]
    detail = (completed.stdout + "\n" + completed.stderr).strip()[-1000:]
    return completed.returncode == 0, detail


def scheduler_status_dict() -> dict[str, Any]:
    return asdict(scheduler_status())

