"""SR11-3 + SR12-6: Mozzartbet re-reads events from the portal API.

WHAT THESE TESTS PROVE
----------------------
* A refresh reads the fixture list (identity: teams, kickoff, competition),
  the catalog and one ``getBettingOdds`` batch for the requested ids — and no
  per-event request at all.
* Identity comes from the payload: the refreshed ``Match`` equals what a
  scrape builds from the same rows (dated captures of 2026-11-21).
* Fail closed: a failed request, a non-JSON body, a drifted cell, an odds row
  naming an event outside the batch, or a row without teams/kickoff/
  competition all raise ``ScrapeError`` and never return cached odds.
* An event the portal no longer lists, or whose picks are all suspended, is
  dropped, not an error.
* The adapter is an ``EventRefresher``; a live refresh raises (SR8-1).

WHAT THESE TESTS DO NOT PROVE
-----------------------------
That the endpoints keep these shapes. The dated captures are
``tests/fixtures/wire/mozzart_ba_*.json`` (SR12-6).
"""

from __future__ import annotations

import asyncio
import copy
import json
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from scrapers import mozzartbet as mozzart_module
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.mozzartbet import MozzartbetScraper
from scrapers.protocol import EventRefresher

WIRE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "wire"
LIST_PAGE = json.loads(
    (WIRE / "mozzart_ba_betoffer2_page.json").read_text(encoding="utf-8")
)["payload"]
CATALOG = json.loads(
    (WIRE / "mozzart_ba_all_games.json").read_text(encoding="utf-8")
)["payload"]
DISCOVERY_ROW = json.loads(
    (WIRE / "mozzart_ba_odds_discovery.json").read_text(encoding="utf-8")
)["payload"][0]
BATCH_ROWS = json.loads(
    (WIRE / "mozzart_ba_odds_batch.json").read_text(encoding="utf-8")
)["payload"]

EVENT_ID = str(BATCH_ROWS[0]["id"])  # 10130180, Bodo - LASK
SECOND_ID = str(BATCH_ROWS[1]["id"])
SCAN_TIME = datetime(2026, 11, 21, 3, 0)


class _Response:
    def __init__(self, payload: Any = None, error: Exception | None = None) -> None:
        self._payload = payload
        self._error = error

    def json(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._payload


class _Client:
    pass


def _install(monkeypatch, respond) -> dict[str, Any]:
    """Fake the transport and the requests; return the call log."""
    log: dict[str, Any] = {"calls": []}

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "mozzartbet"
        yield _Client()

    async def fake_fetch(client, url, headers=None, params=None, *, method="GET",
                         content=None, json=None, policy=None, **kw):
        log["calls"].append((method, url, json))
        return respond(url, json)

    monkeypatch.setattr(mozzart_module, "transport_client", fake_transport)
    monkeypatch.setattr(mozzart_module, "fetch_with_retry", fake_fetch)
    return log


def _portal(url: str, body: Any) -> Any:
    """The captured portal answers, keyed by endpoint."""
    if url.endswith("/betOffer2"):
        return _Response(LIST_PAGE)
    if url.endswith("/getAllGames"):
        return _Response(CATALOG)
    if url.endswith("/getBettingOdds"):
        if len(body["matchIds"]) == 1:
            probe = copy.deepcopy(DISCOVERY_ROW)
            probe["id"] = body["matchIds"][0]
            return _Response([probe])
        rows = []
        for position, event_id in enumerate(body["matchIds"]):
            row = copy.deepcopy(BATCH_ROWS[position % len(BATCH_ROWS)])
            row["id"] = event_id
            rows.append(row)
        return _Response(rows)
    raise AssertionError(url)


def _refresh(ids: list[str], *, live: bool = False):
    return asyncio.run(
        MozzartbetScraper().refresh_events(ids, live=live, scan_time=SCAN_TIME)
    )


def _signature(match) -> str:
    return json.dumps(
        match.model_dump(exclude={"fetched_at"}), sort_keys=True, default=str
    )


def test_one_list_walk_one_catalog_one_probe_one_batch(monkeypatch):
    log = _install(monkeypatch, _portal)

    matches = _refresh([EVENT_ID, SECOND_ID])

    kinds = [url.rsplit("/", 1)[-1] for _m, url, _b in log["calls"]]
    assert kinds == ["betOffer2", "getAllGames", "getBettingOdds", "getBettingOdds"]
    assert len(matches) == 2
    assert [m.event_id for m in matches] == [EVENT_ID, SECOND_ID]


def _scrape_one(shells: dict[str, dict], event_id: str):
    """The scrape path for one event, driven like ``fetch_and_parse`` does."""
    meta = mozzart_module.learn_family_table([copy.deepcopy(DISCOVERY_ROW)])
    rows = [row for row in copy.deepcopy(BATCH_ROWS) if str(row["id"]) == event_id]
    return mozzart_module._build_matches(shells, rows, meta, False, set())


def test_it_parses_the_same_match_a_scrape_would(monkeypatch):
    _install(monkeypatch, _portal)
    refreshed = _refresh([EVENT_ID])

    # The scrape path: the same captured rows through the same builder.
    shells = {str(row["id"]): row for row in LIST_PAGE["matches"]}
    scraped = _scrape_one(shells, EVENT_ID)

    assert len(refreshed) == len(scraped) == 1
    assert refreshed[0].home_team == "Bodo"
    assert refreshed[0].away_team == "LASK"
    assert refreshed[0].kickoff == datetime(2026, 11, 24, 17, 45)
    assert _signature(refreshed[0]) == _signature(scraped[0])


def test_a_failed_request_raises(monkeypatch):
    def respond(url, body):
        raise ScrapeError(ScrapeKind.TRANSPORT, "odds endpoint down")

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID])
    assert caught.value.kind is ScrapeKind.TRANSPORT


def test_an_unclassified_request_error_is_a_scrape_error(monkeypatch):
    def respond(url, body):
        raise RuntimeError("socket closed")

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError):
        _refresh([EVENT_ID])


def test_a_non_json_body_raises(monkeypatch):
    def respond(url, body):
        if url.endswith("/getBettingOdds"):
            return _Response(error=ValueError("not json"))
        return _portal(url, body)

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID])
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_drifted_cell_raises(monkeypatch):
    def respond(url, body):
        if url.endswith("/getBettingOdds") and len(body["matchIds"]) > 1:
            rows = _portal(url, body).json()
            for cell in rows[0]["kodds"].values():
                if isinstance(cell, dict):
                    cell["value"] = {"odd": "1.38"}
                    break
            return _Response(rows)
        return _portal(url, body)

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID, SECOND_ID])
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_an_odds_row_outside_the_batch_is_drift(monkeypatch):
    def respond(url, body):
        if url.endswith("/getBettingOdds") and len(body["matchIds"]) > 1:
            rows = _portal(url, body).json()
            rows[0]["id"] = 999999  # not an id the refresh asked for
            return _Response(rows)
        return _portal(url, body)

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID, SECOND_ID])
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


@pytest.mark.parametrize(
    "mutate",
    [
        lambda row: row.update(participants=[]),
        lambda row: row.pop("startTime"),
        lambda row: row.pop("competition"),
    ],
    ids=["no-teams", "no-kickoff", "no-competition"],
)
def test_identity_must_come_from_the_payload(monkeypatch, mutate):
    def respond(url, body):
        if url.endswith("/betOffer2"):
            page = copy.deepcopy(LIST_PAGE)
            mutate(page["matches"][0])
            return _Response(page)
        return _portal(url, body)

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID])
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_shell_of_the_wrong_type_is_drift(monkeypatch):
    def respond(url, body):
        if url.endswith("/betOffer2"):
            page = copy.deepcopy(LIST_PAGE)
            page["matches"][0]["startTime"] = "2026-11-24T20:00:00Z"
            return _Response(page)
        return _portal(url, body)

    _install(monkeypatch, respond)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID])
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_an_event_the_portal_no_longer_lists_is_dropped(monkeypatch):
    def respond(url, body):
        if url.endswith("/betOffer2"):
            return _Response({"total": 0, "matches": []})
        return _portal(url, body)

    _install(monkeypatch, respond)
    assert _refresh(["404404"]) == []


def test_an_event_whose_picks_are_all_suspended_is_dropped(monkeypatch):
    def respond(url, body):
        if url.endswith("/getBettingOdds") and len(body["matchIds"]) > 1:
            rows = _portal(url, body).json()
            rows[0]["kodds"] = {sid: None for sid in rows[0]["kodds"]}
            return _Response(rows)
        return _portal(url, body)

    _install(monkeypatch, respond)
    matches = _refresh([EVENT_ID, SECOND_ID])

    assert [m.event_id for m in matches] == [SECOND_ID]


def test_no_ids_means_no_requests(monkeypatch):
    log = _install(monkeypatch, _portal)
    assert _refresh([]) == []
    assert log["calls"] == []


def test_live_refresh_is_not_covered(monkeypatch):
    log = _install(monkeypatch, _portal)
    with pytest.raises(ScrapeError) as caught:
        _refresh([EVENT_ID], live=True)
    assert caught.value.kind is ScrapeKind.SKIPPED
    assert log["calls"] == []


def test_mozzartbet_is_an_event_refresher():
    assert isinstance(MozzartbetScraper(), EventRefresher)
