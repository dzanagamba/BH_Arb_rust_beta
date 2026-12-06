"""SR10-4: a failed page fails the book for the adapters that walk a feed.

The HTTP adapters' cases live in ``test_transport_adapters.py``. These need
fakes at the request seam: Mozzartbet walks the Mozzart portal's fixture list
page by page (SR12-6), and Admiralbet reads one sport at a time. Both used to
catch any error and return the pages/sports read so far, which the scan
recorded as a successful, shorter scrape.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scrapers import admiralbet as admiralbet_module
from scrapers import errors
from scrapers import mozzartbet as mozzart_module
from scrapers.transport import POLICIES, policy_for

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "markets"


def _capture(book: str, mode: str = "prematch") -> dict[str, Any]:
    path = FIXTURE_DIR / f"{book}_{mode}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _install_quiet_policy(monkeypatch, book: str, mode: str = "prematch") -> None:
    active = policy_for(book, mode)
    quiet = replace(active, retry_backoff_base=0.0, requests_per_second=None)
    monkeypatch.setitem(POLICIES, (book, mode), quiet)


class _FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: Any) -> None:
        self._payload = payload
        # The adapters decode ``content`` (scrapers.common.response_json), so
        # the body bytes must be the payload, as on a real response.
        self.content = json.dumps(payload).encode("utf-8")

    def json(self) -> Any:
        return self._payload


def test_admiralbet_a_failed_sport_fails_the_book(monkeypatch):
    """SR10-4: one sport failing must not return the sports already read."""
    _install_quiet_policy(monkeypatch, "admiralbet")
    capture = _capture("admiralbet")

    envelope = {
        "events": [
            {
                "id": 6917979,
                "name": "Home FC - Away FC",
                "dateTime": "2030-01-01T18:00:00",
                "sportId": 1,
                "competitionName": "Test League",
                "regionName": "Test Region",
                "isInOffer": True,
                "bets": capture["bets"],
            }
        ]
    }

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "admiralbet"
        yield object()

    async def fake_fetch_with_retry(client, url, headers=None, **kwargs):
        if "sportId=1" in url:
            return _FakeResponse(envelope)
        raise RuntimeError("basketball feed broke")

    monkeypatch.setattr(admiralbet_module, "transport_client", fake_transport)
    monkeypatch.setattr(
        admiralbet_module, "fetch_with_retry", fake_fetch_with_retry
    )

    async def scenario() -> None:
        with pytest.raises(errors.ScrapeError) as caught:
            await admiralbet_module.AdmiralbetScraper().scrape(
                sports_wanted=["football", "basketball"]
            )
        assert caught.value.kind is errors.ScrapeKind.PARSE_ERROR

    asyncio.run(scenario())




# ─── SR12-6: the Mozzart portal's offset walk fails the same way ────────────
#
# The portal's ``betOffer2`` pages are bounded by ``total`` instead of a
# short-page rule, so the partial-offer proofs move with them: a broken or
# empty page must fail the book before any odds request is spent, and the
# walk's three numbers still reach the cost record.

_WIRE = Path(__file__).parent / "fixtures" / "wire"
_CATALOG = json.loads((_WIRE / "mozzart_ba_all_games.json").read_text(encoding="utf-8"))["payload"]
_DISCOVERY_ROW = json.loads((_WIRE / "mozzart_ba_odds_discovery.json").read_text(encoding="utf-8"))["payload"][0]
_BATCH_ROW = json.loads((_WIRE / "mozzart_ba_odds_batch.json").read_text(encoding="utf-8"))["payload"][0]
_LIST_ROW = json.loads((_WIRE / "mozzart_ba_betoffer2_page.json").read_text(encoding="utf-8"))["payload"]["matches"][0]


class _PortalResponse:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def json(self) -> Any:
        return self._payload


def _portal_items(offset: int, size: int) -> list[dict]:
    rows = []
    for index in range(size):
        row = json.loads(json.dumps(_LIST_ROW))
        row["id"] = 20000000 + offset + index
        rows.append(row)
    return rows


def _fake_portal(monkeypatch, page_sizes: list[int], total: int, *, break_at: int | None = None):
    """Fake the portal API; return the per-endpoint request counts."""
    counts = {"betOffer2": 0, "getAllGames": 0, "getBettingOdds": 0}

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "mozzartbet"
        yield object()

    async def fake_fetch(client, url, headers=None, params=None, *, method="GET",
                         content=None, policy=None, **kw):
        body = kw.get("json")
        if url.endswith("/betOffer2"):
            read = counts["betOffer2"]
            counts["betOffer2"] += 1
            offset = body["offset"]
            if break_at is not None and offset == break_at:
                raise RuntimeError("page broke")
            size = page_sizes[read] if read < len(page_sizes) else 0
            return _PortalResponse({"total": total, "matches": _portal_items(offset, size)})
        if url.endswith("/getAllGames"):
            counts["getAllGames"] += 1
            return _PortalResponse(_CATALOG)
        if url.endswith("/getBettingOdds"):
            counts["getBettingOdds"] += 1
            if len(body["matchIds"]) == 1:
                probe = json.loads(json.dumps(_DISCOVERY_ROW))
                probe["id"] = body["matchIds"][0]
                return _PortalResponse([probe])
            rows = []
            for event_id in body["matchIds"]:
                row = json.loads(json.dumps(_BATCH_ROW))
                row["id"] = event_id
                rows.append(row)
            return _PortalResponse(rows)
        raise AssertionError(url)

    monkeypatch.setattr(mozzart_module, "transport_client", fake_transport)
    monkeypatch.setattr(mozzart_module, "fetch_with_retry", fake_fetch)
    return counts


def _portal_walk(monkeypatch, page_sizes: list[int], total: int, *, break_at: int | None = None):
    """Run the Mozzartbet scrape over fake portal pages; return the outcome."""
    from scrapers import cost

    _install_quiet_policy(monkeypatch, "mozzartbet")
    counts = _fake_portal(monkeypatch, page_sizes, total, break_at=break_at)

    async def scenario():
        token = cost.begin_book("mozzartbet", "prematch", uses_browser=False)
        try:
            try:
                outcome: Any = await mozzart_module.MozzartbetScraper().scrape()
            except errors.ScrapeError as exc:
                outcome = exc
            return outcome, cost.finish_book("success")
        finally:
            cost._current.reset(token)

    outcome, record = asyncio.run(scenario())
    return outcome, counts, record


def test_mozzartbet_a_failed_page_fails_the_book(monkeypatch):
    """SR10-4: a broken second page must not return page 1 as a good scrape."""
    outcome, counts, _record = _portal_walk(
        monkeypatch, [100, 100, 37], total=237, break_at=100
    )

    assert isinstance(outcome, errors.ScrapeError)
    assert counts == {"betOffer2": 2, "getAllGames": 0, "getBettingOdds": 0}


def test_mozzartbet_a_full_walk_records_its_pages(monkeypatch):
    """SR11-7: every page read; the three numbers reach the cost record."""
    outcome, counts, record = _portal_walk(monkeypatch, [100, 100, 37], total=237)

    assert not isinstance(outcome, errors.ScrapeError)
    assert (record["list_pages"], record["list_pages_read"], record["list_items"]) == (3, 3, 237)
    assert counts["betOffer2"] == 3, "a walk that reaches the total asks for no extra page"
    assert counts["getBettingOdds"] == 1 + 5, "one discovery probe and five batches"


def test_mozzartbet_an_empty_page_before_the_total_fails_the_book(monkeypatch):
    """SR11-7: a walk that stops short is a partial offer, not a scrape."""
    outcome, counts, record = _portal_walk(monkeypatch, [100, 4, 0], total=237)

    assert isinstance(outcome, errors.ScrapeError)
    assert outcome.kind is errors.ScrapeKind.PARSE_ERROR
    assert "stopped at offset 104 of 237" in str(outcome)
    assert (record["list_pages"], record["list_pages_read"], record["list_items"]) == (3, 3, 104)
    assert counts["getBettingOdds"] == 0, "no odds request is spent on a partial list"
