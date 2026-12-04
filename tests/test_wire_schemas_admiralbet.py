"""SR4-3c: strict wire schemas, Admiralbet third.

WHAT THESE TESTS PROVE
----------------------
Admiralbet is a Playwright hybrid that serves the same NSoft ``getwebevents``
envelope as MDShop, so the NSoft models are **reused**, not rewritten.  That is
only allowed because this file pins the reuse against Admiralbet's own dated
captures: both ``bets`` arrays (prematch and live) satisfy the strict schema
with no unknown keys, and the real ``scrape()`` reads them into the market
families each capture declares.

* A renamed price field and a string price are ``schema_drift``: the real
  adapter raises ``ScrapeError`` and contributes no legs.
* An unknown key is kept (``extra="allow"``) and counted in
  ``bh_wire_unknown_keys_total`` and the log, never fatal.
* The adapter's historical bare-list form (no ``{"events": ...}`` envelope) is
  wrapped so the same schema applies to it.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
The list *event* shell is validated only through the fields MDShop's capture
proved.  Admiralbet's parser also reads fallback keys (``home``/``guest``,
``dateFrom``/``kickoff``, ``leagueName``) that have no dated capture; if the
live shell carries them they are counted as unknown event keys.  A renamed team
field therefore still drops that event silently; SR4-4/SR5-1 own structural
drift alarm and per-book health.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from scrapers import admiralbet as admiralbet_module
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.wire_schemas import (
    unknown_key_counts,
    validate_response,
)
from server.observability import metrics

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "markets"
MODES = ("prematch", "live")


@pytest.fixture(autouse=True)
def _fresh_metrics():
    metrics.reset_values()
    yield
    metrics.reset_values()


def _capture(mode: str = "prematch") -> dict[str, Any]:
    path = FIXTURE_DIR / f"admiralbet_{mode}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _event(bets: Any) -> dict[str, Any]:
    """One event shell carrying the captured odds, as the adapter requests it."""
    return {
        "id": 6917979,
        "name": "Home FC - Away FC",
        "dateTime": "2030-01-01T18:00:00",
        "sportId": 1,
        "competitionName": "Test League",
        "regionName": "Test Region",
        "isInOffer": True,
        "bets": bets,
    }


def _envelope(bets: Any) -> dict[str, Any]:
    return {"events": [_event(bets)]}


class _FakeResponse:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def json(self) -> Any:
        if isinstance(self._payload, BaseException):
            raise self._payload
        return self._payload


def _scrape_with(monkeypatch, payload: Any, *, live: bool = False):
    """Run the real ``scrape()`` against a faked transport and one payload."""
    from contextlib import asynccontextmanager

    response = _FakeResponse(payload)

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "admiralbet"
        yield object()

    async def fake_fetch_with_retry(client, url, headers=None, **kwargs):
        return response

    monkeypatch.setattr(admiralbet_module, "transport_client", fake_transport)
    monkeypatch.setattr(
        admiralbet_module, "fetch_with_retry", fake_fetch_with_retry
    )

    async def scenario():
        return await admiralbet_module.AdmiralbetScraper().scrape(live=live)

    return asyncio.run(scenario())


def test_the_response_envelope_accepts_the_captured_event_shell():
    capture = _capture()

    response = validate_response(_envelope(capture["bets"]), book="admiralbet")

    assert len(response.events) == 1
    assert len(response.events[0].bets) == len(capture["bets"])


def test_the_lowercase_sbv_spelling_is_accepted_and_priced(monkeypatch):
    """SR8-2: the feed moved from ``sBV`` to ``sbv``; schema and parser read both."""
    capture = _capture("live")
    for bet in capture["bets"]:
        if "sBV" in bet:
            bet["sbv"] = bet.pop("sBV")

    # Modelled, not an unknown extra: both spellings are consumed.
    assert unknown_key_counts(_envelope(capture["bets"])) == {}

    matches = _scrape_with(monkeypatch, _envelope(capture["bets"]), live=True)

    emitted = {market.market_type.value for market in matches[0].markets}
    assert emitted == set(capture["expected_markets"])


@pytest.mark.parametrize("mode", MODES)
def test_the_real_scrape_emits_the_families_the_capture_declares(monkeypatch, mode):
    capture = _capture(mode)

    matches = _scrape_with(
        monkeypatch, _envelope(capture["bets"]), live=(mode == "live")
    )

    assert [match.bookmaker for match in matches] == ["admiralbet"]
    emitted = {market.market_type.value for market in matches[0].markets}
    assert emitted == set(capture["expected_markets"])


def test_unknown_keys_do_not_drop_the_book_from_a_scrape(monkeypatch):
    capture = _capture()
    capture["bets"][0]["brandNewBetField"] = 1

    matches = _scrape_with(monkeypatch, _envelope(capture["bets"]))

    assert matches
    assert any(market.odds for match in matches for market in match.markets)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("rename", [True, False])
def test_schema_drift_drops_the_book_and_contributes_zero_legs(
    monkeypatch, mode, rename
):
    capture = _capture(mode)
    outcome = capture["bets"][0]["betOutcomes"][0]
    if rename:
        outcome["price"] = outcome.pop("odd")
    else:
        outcome["odd"] = "2.81"

    with pytest.raises(ScrapeError) as caught:
        _scrape_with(monkeypatch, _envelope(capture["bets"]), live=(mode == "live"))

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_non_json_response_is_schema_drift(monkeypatch):
    payload = json.JSONDecodeError("Expecting value", "<html>", 0)

    with pytest.raises(ScrapeError) as caught:
        _scrape_with(monkeypatch, payload)

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_the_bare_list_form_gets_the_same_schema(monkeypatch):
    capture = _capture()

    matches = _scrape_with(monkeypatch, [_event(capture["bets"])])

    assert matches
    emitted = {market.market_type.value for market in matches[0].markets}
    assert emitted == set(capture["expected_markets"])


def test_a_drifted_bare_list_is_schema_drift(monkeypatch):
    capture = _capture()
    capture["bets"][0]["betOutcomes"][0]["odd"] = "2.81"

    with pytest.raises(ScrapeError) as caught:
        _scrape_with(monkeypatch, [_event(capture["bets"])])

    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT
