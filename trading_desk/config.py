from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class SecretSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    polygon_api_key: SecretStr
    benzinga_api_key: SecretStr
    newsapi_api_key: SecretStr
    fred_api_key: SecretStr
    finnhub_api_key: SecretStr
    alpha_vantage_api_key: SecretStr
    fmp_api_key: SecretStr
    openai_api_key: SecretStr


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_settings() -> dict[str, Any]:
    return load_json(PROJECT_ROOT / "config" / "settings.json")


def load_universe() -> dict[str, list[str]]:
    return load_json(PROJECT_ROOT / "config" / "universe.json")


def load_secrets() -> SecretSettings:
    return SecretSettings()


def ensure_runtime_directories() -> None:
    for relative in (
        ".secrets",
        "logs",
        "reports",
        "state",
        "state/cache",
        "state/cache_v2",
        "decision_journal",
        "improvement_proposals",
    ):
        (PROJECT_ROOT / relative).mkdir(parents=True, exist_ok=True)
