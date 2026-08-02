from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ..schemas import ProviderHealth


class ProviderError(RuntimeError):
    pass


class ProviderEntitlementError(ProviderError):
    pass


class RetryableProviderError(ProviderError):
    pass


class AsyncProviderClient:
    provider = "provider"
    base_url = ""
    secret_parameter_names = {"apiKey", "api_key", "apikey", "token"}

    def __init__(
        self,
        api_key: str,
        cache_dir: Path,
        logger: Any,
        *,
        timeout_seconds: int = 30,
        attempts: int = 3,
        max_connections: int = 12,
    ) -> None:
        self.api_key = api_key
        self.cache_dir = cache_dir / self.provider
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.logger = logger
        self.attempts = attempts
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(float(timeout_seconds), connect=10.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=max_connections, max_keepalive_connections=max_connections),
            headers={"Accept": "application/json", "User-Agent": "USA-Market-Desk/2.0"},
        )
        self.health = ProviderHealth(provider=self.provider)

    async def __aenter__(self) -> "AsyncProviderClient":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.client.aclose()

    def auth_params(self) -> dict[str, str]:
        return {}

    def auth_headers(self) -> dict[str, str]:
        return {}

    def validate_payload(self, endpoint: str, payload: Any) -> None:
        if isinstance(payload, dict) and payload.get("error"):
            raise ProviderError(f"{self.provider} {endpoint}: {str(payload['error'])[:300]}")

    def _cache_path(self, endpoint: str, params: dict[str, Any]) -> Path:
        public_params = {key: value for key, value in params.items() if key not in self.secret_parameter_names}
        material = json.dumps([self.provider, endpoint, public_params], sort_keys=True, default=str)
        return self.cache_dir / f"{hashlib.sha256(material.encode()).hexdigest()[:24]}.json"

    @staticmethod
    def _read_cache(path: Path) -> dict[str, Any] | None:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def _write_cache(path: Path, payload: dict[str, Any]) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=True, separators=(",", ":")), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def _response_error(response: httpx.Response) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                message = payload.get("message") or payload.get("error") or payload.get("errors")
                if message:
                    return str(message)[:300]
        except ValueError:
            pass
        return response.text.replace("\n", " ")[:300]

    async def _request_once(
        self, endpoint: str, params: dict[str, Any], headers: dict[str, str]
    ) -> Any:
        started = time.perf_counter()
        response = await self.client.get(endpoint, params=params, headers=headers)
        duration_ms = round((time.perf_counter() - started) * 1000)
        self.logger.info(
            "provider_request",
            extra={
                "event_data": {
                    "provider": self.provider,
                    "endpoint": endpoint,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                }
            },
        )
        if response.status_code in {401, 403}:
            raise ProviderEntitlementError(
                f"{self.provider} {endpoint}: HTTP {response.status_code}: {self._response_error(response)}"
            )
        if response.status_code == 429 or response.status_code >= 500:
            raise RetryableProviderError(
                f"{self.provider} {endpoint}: HTTP {response.status_code}: {self._response_error(response)}"
            )
        if not response.is_success:
            raise ProviderError(
                f"{self.provider} {endpoint}: HTTP {response.status_code}: {self._response_error(response)}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.provider} {endpoint}: non-JSON response") from exc

    async def get_json(
        self,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        ttl_seconds: int,
        cache_key: str | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        request_params = {**(params or {}), **self.auth_params()}
        request_headers = self.auth_headers()
        cache_path = self._cache_path(cache_key or endpoint, request_params)
        cached = self._read_cache(cache_path)
        now = time.time()
        if cached and now - float(cached.get("fetched_epoch", 0)) <= ttl_seconds:
            try:
                self.validate_payload(endpoint, cached["data"])
            except ProviderError:
                cached = None
            else:
                self.health.success += 1
                return cached["data"], {
                    "provider": self.provider,
                    "endpoint": endpoint,
                    "fetched_at_utc": cached["fetched_at_utc"],
                    "cache_status": "fresh",
                    "age_seconds": round(now - float(cached["fetched_epoch"])),
                }

        try:
            data: Any = None
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.attempts),
                wait=wait_exponential_jitter(initial=1, max=12),
                retry=retry_if_exception_type((httpx.TransportError, RetryableProviderError)),
                reraise=True,
            ):
                with attempt:
                    data = await self._request_once(endpoint, request_params, request_headers)
                    self.validate_payload(endpoint, data)
            fetched_at = datetime.now(timezone.utc).isoformat()
            self._write_cache(
                cache_path,
                {"fetched_epoch": now, "fetched_at_utc": fetched_at, "data": data},
            )
            self.health.success += 1
            return data, {
                "provider": self.provider,
                "endpoint": endpoint,
                "fetched_at_utc": fetched_at,
                "cache_status": "network",
                "age_seconds": 0,
            }
        except ProviderEntitlementError as exc:
            self.health.entitlement_failures += 1
            self.health.last_error = str(exc)
            raise
        except Exception as exc:
            self.health.failure += 1
            self.health.last_error = f"{type(exc).__name__}: {exc}"[:500]
            if cached:
                age = round(now - float(cached.get("fetched_epoch", 0)))
                self.health.stale_cache += 1
                return cached["data"], {
                    "provider": self.provider,
                    "endpoint": endpoint,
                    "fetched_at_utc": cached["fetched_at_utc"],
                    "cache_status": "stale",
                    "age_seconds": age,
                }
            raise
