"""Formula.ba: which events and odds reach the matcher, and in what shape.

The payload shapes are the ones the live sports-sm ``/api/v1/events`` and
``/api/v1/meta`` responses served on 2026-11-28
(``docs/evidence/2026-11-28-formula-evlbet-capture/`` and
``tests/fixtures/markets/formula_prematch.json``). The list is served with
one-letter keys and a ``_mapping``; ``formula_envelope`` re-encodes a decoded
fixture the same way, with letters the capture used, so the decoder is tested
against the wire form and not against itself.

WHAT THESE TESTS PROVE
----------------------
* The captured markets parse into exactly 1X2, double chance and O/U 2.5; the
  goal-total controls ("2-3", "1.5 Više") and the one-sided BTTS block do not
  become markets, and BTTS is counted as unmapped.
* Home and away come from competitor ``type``, not list order.
* An outcome whose name contradicts its id, an inactive outcome or a duplicate
  outcome drops its market rather than pricing it.
* A response without ``_mapping``, or whose map lacks a field the parser reads,
  is schema drift.
* An event whose tournament is not in the meta catalogue is not listed, and the
  adapter says so in ``last_scrape_note``; a past kickoff is not listed.

WHAT THEY DO NOT PROVE
----------------------
That ``rootEventId`` is Betradar's id: that is the dated comparison in
``docs/evidence/2026-11-28-formula-evlbet-comparison/``.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from engine.market_registry import unmapped_markets
from models.schemas import MarketType
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.formula import FormulaScraper, decode_events, parse_formula_markets
from scrapers.wire_schemas import validate_formula_events, validate_formula_meta

FIXTURE = Path(__file__).parent / "fixtures" / "markets" / "formula_prematch.json"

# The capture's own _mapping (2026-11-28).
MAPPING: dict[str, dict[str, str]] = {
    "event": {"id": "a", "sportId": "b", "categoryId": "c", "categoryName": "d",
              "categoryPosition": "e", "tournamentId": "f", "tournamentName": "g",
              "tournamentPosition": "h", "tournamentGroupId": "i", "name": "j",
              "description": "k", "active": "l", "totalMarkets": "m", "startsAt": "n",
              "markets": "o", "competitors": "p", "rootEventId": "q", "displayId": "r",
              "tournamentPrefix": "s"},
    "market": {"id": "a", "marketId": "b", "name": "c", "active": "d", "favourite": "e",
               "marketGroups": "f", "specialValues": "g", "outcomes": "h", "competitors": "i"},
    "outcome": {"id": "a", "outcomeId": "b", "active": "c", "shortcut": "d", "name": "e",
                "description": "f", "odd": "g"},
    "competitor": {"id": "a", "teamId": "b", "type": "c", "name": "d", "shortName": "e"},
}

SCAN_TIME = datetime(2026, 11, 28, 8, 0)


def _bets() -> list[dict[str, Any]]:
    return copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["bets"])


def _encode(row: dict[str, Any], level: str) -> dict[str, Any]:
    return {MAPPING[level][k]: v for k, v in row.items() if k in MAPPING[level]}


def formula_event(
    bets: list[dict[str, Any]] | None = None,
    *,
    event_id: int = 3721848,
    home: str = "Bali United",
    away: str = "Bhayangkara Presisi",
    away_first: bool = True,
    starts_at: str = "2030-01-01T18:00:00.000Z",
    tournament_id: int = 87,
    root_event_id: str = "73576748",
) -> dict[str, Any]:
    """One event in the list's short-key wire form (markets/competitors id-keyed)."""
    markets = {}
    for bet in _bets() if bets is None else bets:
        encoded = _encode({k: v for k, v in bet.items() if k != "outcomes"}, "market")
        encoded[MAPPING["market"]["outcomes"]] = [_encode(o, "outcome") for o in bet["outcomes"]]
        markets[str(bet["id"])] = encoded
    competitors = [
        {"a": 1, "b": 11, "c": 1, "d": home, "e": home},
        {"a": 2, "b": 12, "c": 2, "d": away, "e": away},
    ]
    if away_first:
        competitors.reverse()
    return {
        "a": event_id, "b": 18, "c": 45, "f": tournament_id, "j": f"{home} - {away}",
        "k": None, "l": 1, "n": starts_at, "o": markets,
        "p": {str(c["a"]): c for c in competitors}, "q": root_event_id, "r": 4745,
    }


def formula_envelope(events: list[dict[str, Any]]) -> dict[str, Any]:
    return {"data": {"events": events, "_mapping": copy.deepcopy(MAPPING)}}


def formula_meta(tournaments: dict[int, str] | None = None) -> dict[str, Any]:
    tours = tournaments or {87: "Njemačka 1.Liga"}
    return {"data": {
        "categories": {"45": {"id": 45, "name": "Njemačka"}},
        "tournaments": {str(k): {"id": k, "categoryId": 45, "name": v} for k, v in tours.items()},
    }}


def _parse(events: list[dict[str, Any]], meta: dict[str, Any] | None = None):
    scraper = FormulaScraper()
    decoded = validate_formula_events(decode_events(formula_envelope(events)["data"]))
    catalogue = validate_formula_meta(meta or formula_meta())
    return scraper, scraper.parse_events(decoded, catalogue, scan_time=SCAN_TIME)


def _odds(markets) -> dict[str, dict[str, float]]:
    return {m.market_type.value: {o.label: o.value for o in m.odds} for m in markets}


def test_the_capture_parses_into_exactly_the_registered_markets():
    before = unmapped_markets.get("formula:425", 0)
    markets = parse_formula_markets(_bets())
    assert _odds(markets) == {
        "1x2": {"1": 1.72, "X": 3.75, "2": 3.8},
        "double_chance": {"1X": 1.18, "12": 1.19, "X2": 1.89},
        "over_under_2_5": {"Under 2.5": 2.25, "Over 2.5": 1.5},
    }
    assert {m.source_id for m in markets} == {"6", "368", "443"}
    assert all(m.settlement == "full_time" for m in markets)
    # The one-sided BTTS block is counted, never guessed.
    assert unmapped_markets.get("formula:425", 0) == before + 1


def test_each_leg_keeps_its_own_outcome_row_id():
    one_x_two = next(m for m in parse_formula_markets(_bets()) if m.market_type is MarketType.MATCH_RESULT)
    assert one_x_two.outcome_ids == {"1": "596019369", "X": "596019372", "2": "596019375"}


def test_home_and_away_come_from_competitor_type_not_list_order():
    _, [match] = _parse([formula_event(away_first=True)])
    assert (match.home_team, match.away_team) == ("Bali United", "Bhayangkara Presisi")
    assert match.betradar_id == "73576748"
    assert match.event_id == "3721848"
    assert match.league == "Njemačka 1.Liga"  # already names its country
    assert match.kickoff == datetime(2030, 1, 1, 18, 0)
    assert match.url.endswith("/3721848-x")
    assert match.is_live is False and match.deep_link_verified is False


def test_an_event_without_one_home_and_one_away_competitor_is_not_listed():
    event = formula_event()
    for competitor in event["p"].values():
        competitor["c"] = 1
    scraper, matches = _parse([event])
    assert matches == []
    assert "without one home and one away" in (scraper.last_scrape_note or "")


def test_an_outcome_whose_name_contradicts_its_id_drops_its_market():
    bets = _bets()
    bets[0]["outcomes"][0]["name"] = "2"
    assert "1x2" not in _odds(parse_formula_markets(bets))


@pytest.mark.parametrize("field,value", [("active", 0), ("odd", None), ("odd", 1.0)])
def test_an_unusable_outcome_drops_its_market(field, value):
    bets = _bets()
    over = next(o for o in bets[2]["outcomes"] if o["outcomeId"] == 1415)
    over[field] = value
    assert "over_under_2_5" not in _odds(parse_formula_markets(bets))


def test_a_duplicated_outcome_drops_its_market():
    bets = _bets()
    bets[0]["outcomes"].append(dict(bets[0]["outcomes"][0], id=1, odd=9.0))
    assert "1x2" not in _odds(parse_formula_markets(bets))


def test_an_inactive_market_is_not_priced():
    bets = _bets()
    bets[1]["active"] = 0
    assert "double_chance" not in _odds(parse_formula_markets(bets))


def test_a_response_without_its_mapping_is_schema_drift():
    with pytest.raises(ScrapeError) as caught:
        decode_events({"events": []})
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_mapping_missing_a_field_the_parser_reads_is_schema_drift():
    data = formula_envelope([formula_event()])["data"]
    del data["_mapping"]["outcome"]["odd"]
    with pytest.raises(ScrapeError) as caught:
        decode_events(data)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT
    assert "odd" in str(caught.value)


def test_a_string_price_is_schema_drift():
    event = formula_event()
    first = next(iter(event["o"].values()))
    first["h"][0]["g"] = "1.72"
    with pytest.raises(ScrapeError) as caught:
        validate_formula_events(decode_events(formula_envelope([event])["data"]))
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_an_event_missing_from_the_catalogue_is_not_listed_and_is_reported():
    scraper, matches = _parse([formula_event(tournament_id=999)])
    assert matches == []
    assert scraper.last_scrape_note == (
        "Formula: 1 events missing from the meta catalogue (not priced)"
    )


def test_a_kickoff_already_past_is_not_listed():
    _, matches = _parse([formula_event(starts_at="2026-11-28T07:00:00.000Z")])
    assert matches == []


def test_an_unreadable_kickoff_is_kept_without_one_for_the_gate_to_refuse():
    _, [match] = _parse([formula_event(starts_at="28.11.2026 18:00 CEST")])
    assert match.kickoff is None


def test_a_meta_catalogue_without_tournaments_is_schema_drift():
    with pytest.raises(ScrapeError) as caught:
        validate_formula_meta({"data": {"categories": {}}})
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_live_and_other_sports_send_no_request():
    import asyncio

    scraper = FormulaScraper()
    assert asyncio.run(scraper.scrape(live=True)) == []
    assert asyncio.run(scraper.scrape(sports_wanted=["basketball"])) == []
