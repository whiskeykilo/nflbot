"""Tests for :mod:`app.adapters.odds_api`."""

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.adapters import odds_api


class DummySession:
    def __init__(self, response):
        self._response = response
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        return self._response

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _mock_response(json_data, status_code=200):
    response = Mock()
    response.json.return_value = json_data
    response.status_code = status_code
    response.headers = {"x-requests-last": "2", "x-requests-remaining": "400"}
    response.raise_for_status.return_value = None
    return response


def test_fetch_odds_events_makes_one_call_for_both_books():
    session = DummySession(_mock_response([{"id": "G1"}]))
    with patch.dict(os.environ, {"THEODDSAPI": "testkey"}):
        with patch("app.adapters.odds_api._build_retry_session", return_value=session):
            events = odds_api.fetch_odds_events()

    assert events == [{"id": "G1"}]
    assert len(session.calls) == 1
    params = session.calls[0]["params"]
    assert params["apiKey"] == "testkey"
    assert session.calls[0]["url"].endswith("/sports/americanfootball_nfl/odds")
    assert params["markets"] == "h2h,spreads,totals"
    books = params["bookmakers"].split(",")
    assert "hardrockbet" in books and "pinnacle" in books


def test_fetch_scores_clamps_days_from():
    session = DummySession(_mock_response([]))
    with patch("app.adapters.odds_api._build_retry_session", return_value=session):
        odds_api.fetch_scores(days_from=9)
    assert session.calls[0]["url"].endswith("/scores")
    assert session.calls[0]["params"]["daysFrom"] == "3"


def test_fetch_odds_events_http_error():
    response = _mock_response({}, status_code=500)
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    with patch("app.adapters.odds_api._build_retry_session", return_value=DummySession(response)):
        with pytest.raises(RuntimeError, match="HTTP 500"):
            odds_api.fetch_odds_events()


def test_fetch_odds_events_timeout():
    session = DummySession(_mock_response({}))
    session.get = Mock(side_effect=requests.Timeout)
    with patch("app.adapters.odds_api._build_retry_session", return_value=session):
        with pytest.raises(RuntimeError, match="Timeout"):
            odds_api.fetch_odds_events()


def test_is_stale():
    now = datetime(2099, 9, 7, 12, 0, tzinfo=timezone.utc)
    old = {"last_update": "2099-09-07T11:00:00Z"}
    new = {"last_update": "2099-09-07T11:59:00Z"}
    assert odds_api.is_stale(old, {}, now, 1200)
    assert not odds_api.is_stale(new, {}, now, 1200)
    # Falls back to the bookmaker timestamp; unknown age is not stale.
    assert odds_api.is_stale({}, old, now, 1200)
    assert not odds_api.is_stale({}, {}, now, 1200)
    assert not odds_api.is_stale(old, {}, now, 0)


def test_board_signature_changes_when_either_book_moves():
    def events(hr_price, pin_price):
        return [{
            "id": "G1",
            "bookmakers": [
                {"key": "hardrockbet", "markets": [{"key": "h2h", "outcomes": [{"name": "H", "price": hr_price}]}]},
                {"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [{"name": "H", "price": pin_price}]}]},
            ],
        }]

    base = odds_api.board_signature(events(-110, -105))
    assert base == odds_api.board_signature(events(-110, -105))
    assert base != odds_api.board_signature(events(-115, -105))
    assert base != odds_api.board_signature(events(-110, -120))  # Pinnacle moved, Hard Rock did not


def test_api_key_is_redacted_from_errors_and_logs(monkeypatch):
    import io
    import logging

    monkeypatch.setenv("THEODDSAPI", "SECRETKEY123")
    url = "/v4/sports/x/odds?regions=us&apiKey=SECRETKEY123"
    assert odds_api.redact(f"Max retries exceeded with url: {url}") == (
        "Max retries exceeded with url: /v4/sports/x/odds?regions=us&apiKey=***")
    assert odds_api.redact("apiKey=OTHERKEY&x=1") == "apiKey=***&x=1"  # also without the env var

    # A connection error carries the URL; the raised message must not.
    session = DummySession(_mock_response({}))
    session.get = Mock(side_effect=requests.ConnectionError(f"Max retries exceeded with url: {url}"))
    with patch("app.adapters.odds_api._build_retry_session", return_value=session):
        with pytest.raises(RuntimeError) as err:
            odds_api.fetch_odds_events()
    assert "SECRETKEY123" not in str(err.value) and "apiKey=***" in str(err.value)

    # The log filter cleans messages, arguments and tracebacks (the chained error has the URL).
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(odds_api.RedactKeyFilter())
    log = logging.getLogger("redaction-test")
    log.addHandler(handler)
    log.propagate = False
    try:
        log.warning("Retrying after connection broken: %s", url)
        try:
            raise err.value
        except RuntimeError:
            log.exception("Failed to fetch odds: %s", url)
    finally:
        log.removeHandler(handler)
    assert "SECRETKEY123" not in stream.getvalue() and "ConnectionError" in stream.getvalue()
