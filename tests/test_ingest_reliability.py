from __future__ import annotations

import json
import sys
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest

from kalshi_scanner.cli import main
from kalshi_scanner.ingest import KalshiAPIError, KalshiClient
from kalshi_scanner.models import MarketContract
from kalshi_scanner.validators import validate_market


def http_error(code: int, retry_after: str | None = None) -> HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return HTTPError("https://example.invalid/markets", code, "test response", headers, None)


def test_page_retries_transient_errors_and_keeps_same_query(monkeypatch):
    responses = iter(
        [
            TimeoutError("read timed out"),
            http_error(429, "3"),
            BytesIO(b'{"markets": [{"ticker": "OK"}], "cursor": ""}'),
        ]
    )
    urls, delays = [], []

    def open_page(request, timeout):
        urls.append(request.full_url)
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr("kalshi_scanner.ingest.urlopen", open_page)
    monkeypatch.setattr("kalshi_scanner.ingest.sleep", delays.append)
    assert [market.ticker for market in KalshiClient().iter_markets(123)] == ["OK"]
    assert urls == [urls[0]] * 3
    assert "min_updated_ts=123" in urls[0]
    assert delays == [0.5, 3]


@pytest.mark.parametrize(
    ("status", "retry_after", "delays"),
    [(400, None, []), (429, "120", []), (503, None, [0.5, 1.0])],
)
def test_failing_requests_are_bounded(monkeypatch, status, retry_after, delays):
    waits = []
    calls = []

    def fail(*args, **kwargs):
        calls.append(None)
        raise http_error(status, retry_after)

    monkeypatch.setattr("kalshi_scanner.ingest.urlopen", fail)
    monkeypatch.setattr("kalshi_scanner.ingest.sleep", waits.append)
    with pytest.raises(KalshiAPIError, match=f"HTTP {status}"):
        list(KalshiClient().iter_markets())
    assert waits == delays
    assert len(calls) == len(delays) + 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"markets": [{"ticker": "WOULD_BE_VALID"}, {"ticker": 42}], "cursor": ""},
        {"markets": [{"ticker": "WOULD_BE_VALID"}], "cursor": 42},
    ],
)
def test_invalid_page_yields_no_rows(monkeypatch, invalid):
    monkeypatch.setattr(KalshiClient, "_get", lambda *_: invalid)
    with pytest.raises(KalshiAPIError):
        next(KalshiClient().iter_markets())


def test_invalid_fixture_exits_cleanly_without_creating_db(tmp_path: Path, monkeypatch, capsys):
    fixture, database = tmp_path / "fixture.json", tmp_path / "state.sqlite"
    fixture.write_text(json.dumps([{"ticker": "VALID"}, {"ticker": False}]), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["kalshi-scan", "scan", "--fixture", str(fixture), "--db", str(database)]
    )
    with pytest.raises(SystemExit) as failure:
        main()
    assert failure.value.code == 1
    message = capsys.readouterr()
    assert "market object 2" in message.err
    assert not message.out
    assert not database.exists()


@pytest.mark.parametrize(
    ("expiration", "message"),
    [("2026-11-01T00:00:00Z", "occurs after"), (False, "invalid")],
)
def test_chronology_checks_expiration_when_close_missing(expiration, message):
    market = MarketContract.from_api(
        {
            "open_time": "2026-11-02T00:00:00Z",
            "expiration_time": expiration,
        }
    )
    issue = next(issue for issue in validate_market(market) if issue.validator == "chronology")
    assert not issue.passed
    assert message in issue.explanation
