"""SR4-3i: strict wire schemas, WWin eighth.

WHAT THESE TESTS PROVE
----------------------
WWIN's dated fixtures freeze the ``bets[]`` array the parser reads (``idBt``,
``spec``, ``odds[]`` with ``t``/``va``/``isv``), so that array is what the
schema types. The rows arrive in the prematch envelope ``{"p": [...]}``
(historically ``{"events": [...]}``).

``tests/fixtures/markets/wwin_prematch.json`` passes the strict schema.
A string price, a renamed price field, a bet without its ``spec`` and a missing
page key are ``schema_drift``: the real ``scrape()`` raises ``ScrapeError`` and
contributes no legs. An integer price is accepted, and unknown bet/odd keys are
counted in ``bh_wire_unknown_keys_total`` and still scraped.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
The event shell (teams, kickoff, competition) has no dated capture and stays
unmodelled: its keys are neither rejected nor counted. A renamed team field
still drops that event silently; SR4-4/SR5-1 own the structural drift alarm.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import scrapers.wwin as wwin_module
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.wire_schemas import validate_wwin_events
from server.observability import metrics

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "markets"
SCAN_TIME = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
PREMATCH_EVENT_ID = 4679952


@pytest.fixture(autouse=True)
def _fresh_metrics():
    metrics.reset_values()
    yield
    metrics.reset_values()


def _capture() -> dict[str, Any]:
    path = FIXTURE_DIR / "wwin_prematch.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _prematch_event(bets: Any) -> dict[str, Any]:
    return {
        "id": PREMATCH_EVENT_ID,
        "hname": "Home FC",
        "aname": "Away FC",
        "tname": "Test League",
        "cname": "Testland",
        "startTime": int(SCAN_TIME.timestamp()) + 86_400,
        "brid": 12345,
        "bets": bets,
    }


def _prematch_tfrom0() -> str:
    day_start = SCAN_TIME.replace(hour=0, minute=0, second=0, microsecond=0)
    return str(int((day_start - timedelta(hours=1)).timestamp()))


class _FakeResponse:
    def __init__(
        self, payload: Any, content_type: str = "text/plain; charset=utf-8"
    ) -> None:
        if isinstance(payload, bytes):
            self.content = payload
        elif isinstance(payload, BaseException):
            raise payload
        else:
            self.content = json.dumps(payload).encode()
        self.headers = {"content-type": content_type}


def _scrape(
    monkeypatch,
    *,
    payload: Any,
    content_type: str = "text/plain; charset=utf-8",
):
    """Run the real ``scrape()`` against a faked transport and the given payloads."""
    from contextlib import asynccontextmanager

    response = _FakeResponse(payload, content_type)

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "wwin"
        yield object()

    async def fake_fetch_with_retry(client, url, params=None, headers=None, **kwargs):
        if params.get("tfrom") != _prematch_tfrom0():
            return _FakeResponse({"p": []}, content_type)
        return response

    monkeypatch.setattr(wwin_module, "transport_client", fake_transport)
    monkeypatch.setattr(wwin_module, "fetch_with_retry", fake_fetch_with_retry)

    async def scenario():
        return await wwin_module.WWINScraper().scrape(scan_time=SCAN_TIME)

    return asyncio.run(scenario())


def test_the_prematch_envelope_accepts_the_captured_rows():
    capture = _capture()

    events = validate_wwin_events({"p": [_prematch_event(capture["bets"])]})

    assert events
    assert "bh_wire_unknown_keys_total" not in metrics.render()


def test_the_legacy_prematch_events_key_is_accepted():
    capture = _capture()
    page = {"events": [_prematch_event(capture["bets"])]}

    events = validate_wwin_events(page)

    assert events[0]["id"] == PREMATCH_EVENT_ID


def test_a_missing_prematch_page_key_is_drift():
    with pytest.raises(ScrapeError) as caught:
        validate_wwin_events({"categories": []})

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_non_object_page_is_drift():
    with pytest.raises(ScrapeError) as caught:
        validate_wwin_events([{"id": 1}])

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_non_object_event_is_drift():
    with pytest.raises(ScrapeError) as caught:
        validate_wwin_events({"p": ["not-an-event"]})

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_the_real_scrape_emits_the_families_the_capture_declares(monkeypatch):
    capture = _capture()

    matches = _scrape(monkeypatch, payload={"p": [_prematch_event(capture["bets"])]})

    assert [match.bookmaker for match in matches] == ["wwin"]
    emitted = {market.market_type.value for market in matches[0].markets}
    assert emitted == set(capture["expected_markets"])


def test_the_real_scrape_validates_and_builds_off_the_event_loop(monkeypatch):
    """E3: slice validation and match building run in the shared parse worker."""
    import threading

    capture = _capture()
    threads: dict[str, bool] = {}
    real_validate = wwin_module.validate_wwin_events
    real_build = wwin_module._build_markets_from_bets

    def validate(payload, **kwargs):
        threads["validate"] = threading.current_thread() is threading.main_thread()
        return real_validate(payload, **kwargs)

    def build(bets):
        threads["build"] = threading.current_thread() is threading.main_thread()
        return real_build(bets)

    monkeypatch.setattr(wwin_module, "validate_wwin_events", validate)
    monkeypatch.setattr(wwin_module, "_build_markets_from_bets", build)

    matches = _scrape(monkeypatch, payload={"p": [_prematch_event(capture["bets"])]})

    assert matches
    assert threads == {"validate": False, "build": False}


def test_a_string_price_in_the_real_scrape_drops_the_book(monkeypatch):
    capture = _capture()
    rows = [dict(bet) for bet in capture["bets"]]
    rows[0] = {**rows[0], "odds": [dict(odd) for odd in rows[0]["odds"]]}
    rows[0]["odds"][0]["va"] = "8.0"

    with pytest.raises(ScrapeError) as caught:
        _scrape(monkeypatch, payload={"p": [_prematch_event(rows)]})

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_non_json_body_is_schema_drift(monkeypatch):
    with pytest.raises(ScrapeError) as caught:
        _scrape(monkeypatch, payload=b"not json at all")

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_an_empty_body_is_no_rows_not_drift(monkeypatch):
    """SR4-11: days past the published horizon answer 200 with a 0-byte body."""
    assert _scrape(monkeypatch, payload=b"") == []


def test_a_whitespace_body_is_no_rows_not_drift(monkeypatch):
    assert _scrape(monkeypatch, payload=b"  \n") == []


def test_an_html_challenge_page_is_blocked(monkeypatch):
    with pytest.raises(ScrapeError) as caught:
        _scrape(
            monkeypatch,
            payload=b"<html><body>Just a moment...</body></html>",
            content_type="text/html; charset=utf-8",
        )

    assert caught.value.kind is ScrapeKind.BLOCKED


def test_an_unknown_root_key_is_counted():
    capture = _capture()
    page = {"p": [_prematch_event(capture["bets"])], "brandNewRootField": 1}

    validate_wwin_events(page)

    assert (
        'bh_wire_unknown_keys_total{book="wwin",field="brandNewRootField",'
        'level="root"} 1' in metrics.render()
    )
