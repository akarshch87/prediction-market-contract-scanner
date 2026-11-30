from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from time import sleep
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from kalshi_scanner.models import MarketContract

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
MAX_RETRY_DELAY = 30.0


class KalshiAPIError(RuntimeError):
    """A public market request failed or returned unusable data."""


def market_rows(rows: object) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("expected a list of market objects")
    for index, row in enumerate(rows, start=1):
        ticker = row.get("ticker")
        if not isinstance(ticker, str) or not ticker.strip():
            raise ValueError(
                f"market object {index} is without a ticker (expected a nonempty string)"
            )
    return rows


def _retry_after(value: str | None) -> float:
    if not value:
        return 0
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return (retry_at - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return 0


class KalshiClient:
    def __init__(
        self, base_url: str = "https://external-api.kalshi.com/trade-api/v2", timeout: float = 30
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def iter_markets(
        self, min_updated_ts: int | None = None, limit: int = 100
    ) -> Iterator[MarketContract]:
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            params: dict[str, str | int] = {"limit": limit, "mve_filter": "exclude"}
            if cursor:
                params["cursor"] = cursor
            if min_updated_ts is not None:
                params["min_updated_ts"] = min_updated_ts
            data = self._get("/markets", params)
            next_cursor = data.get("cursor")
            if next_cursor is not None and not isinstance(next_cursor, str):
                raise KalshiAPIError("Kalshi API response contained an invalid cursor")
            if next_cursor and next_cursor in seen:
                raise KalshiAPIError("Kalshi API returned a repeated pagination cursor")
            try:
                rows = market_rows(data.get("markets"))
            except ValueError as exc:
                raise KalshiAPIError(f"Invalid Kalshi market page: {exc}") from exc
            for raw in rows:
                yield MarketContract.from_api(raw)
            if not next_cursor:
                return
            seen.add(next_cursor)
            cursor = next_cursor

    def _get(self, path: str, params: dict[str, str | int]) -> dict[str, Any]:
        request = Request(
            f"{self.base_url}{path}?{urlencode(params)}", headers={"Accept": "application/json"}
        )
        for attempt in range(MAX_ATTEMPTS):
            delay = 0.5 * 2**attempt
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    body = response.read()
            except HTTPError as exc:
                retry_after = _retry_after(exc.headers.get("Retry-After")) if exc.headers else 0
                exc.close()
                if exc.code not in RETRYABLE_STATUS or attempt == MAX_ATTEMPTS - 1:
                    raise KalshiAPIError(f"Kalshi API returned HTTP {exc.code}") from exc
                delay = max(delay, retry_after)
                if delay > MAX_RETRY_DELAY:
                    raise KalshiAPIError(
                        f"Kalshi API returned HTTP {exc.code}; retry after {delay:.0f} seconds"
                    ) from exc
            except (URLError, TimeoutError, ConnectionError, IncompleteRead) as exc:
                if attempt == MAX_ATTEMPTS - 1:
                    raise KalshiAPIError(
                        f"Kalshi API request failed after {MAX_ATTEMPTS} attempts: {exc}"
                    ) from exc
            else:
                try:
                    payload = json.loads(body.decode("utf-8"))
                except (UnicodeError, ValueError) as exc:
                    raise KalshiAPIError("Kalshi API response was not valid UTF-8 JSON") from exc
                if not isinstance(payload, dict):
                    raise KalshiAPIError("Kalshi API response must be a JSON object")
                return cast(dict[str, Any], payload)
            sleep(delay)
        raise AssertionError("retry loop must return or raise")
