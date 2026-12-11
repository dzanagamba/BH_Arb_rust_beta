"""MaxBet: which events and odds reach the matcher, and in what shape.

Payload shapes are the ones the live /sportsbook/rest/v2/matches feed served on
2026-10-27, plus the 2026-11-11 re-capture that keeps each outcome's row ``id``
(see tests/fixtures/markets/maxbet_*.json for captured ones).
"""

import json
from datetime import datetime
from pathlib import Path

import pytest

from models.schemas import MarketType
from scrapers.maxbet import MaxBetScraper, parse_maxbet_odds

FIXTURE = Path(__file__).parent / "fixtures" / "markets"


def _outcome(outcome_id: str, label: str, value: float, status: int = 0) -> dict:
    return {"outcome": label, "outcomeId": outcome_id, "status": status,
            "oddValue": value, "marketAvailableForBetting": True}


def _total(line: str, over: float, under: float, over_status: int = 0) -> dict:
    return {"id": 17, "name": "Ukupno golova", "specifiers": {"total": line}, "outcomes": [
        _outcome("17002", "Manje {total}", under),
        _outcome("17001", "Više {total}", over, status=over_status),
    ]}


def _1x2(home: float = 2.1, draw: float = 3.3, away: float = 3.4) -> dict:
    return {"id": 1, "name": "Konačan ishod", "outcomes": [
        _outcome("1001", "1", home), _outcome("1002", "X", draw), _outcome("1003", "2", away),
    ]}


def _event(**overrides) -> dict:
    event = {
        "id": 914594,
        "name": "Bochum v Mainz",
        "startDate": "2026-10-27T17:00:00.000+0000",
        "status": 1,
        "eventType": "Match",
        "sportId": 1,
        "categoryName": "Germany",
        "leagueName": "Germany DFB Pokal",
        "competitors": [{"name": "Bochum"}, {"name": "Mainz"}],
        "odds": [_1x2(), _total("2.5", 1.8, 2.0)],
        "externalIds": {"betradarUnified": "sr:match:74374512", "shortCode": "10059"},
        "antepost": False,
    }
    event.update(overrides)
    return event


def test_totals_are_read_at_the_registered_lines_only():
    markets = parse_maxbet_odds(
        [_total("0.5", 1.02, 10.0), _total("2.5", 1.8, 2.0), _total("4.5", 5.5, 1.1)]
    )
    assert [(m.market_type, {o.label: o.value for o in m.odds}) for m in markets] == [
        (MarketType.OVER_UNDER_0_5, {"Over 0.5": 1.02, "Under 0.5": 10.0}),
        (MarketType.OVER_UNDER_2_5, {"Over 2.5": 1.8, "Under 2.5": 2.0}),
        (MarketType.OVER_UNDER_4_5, {"Over 4.5": 5.5, "Under 4.5": 1.1}),
    ]


def test_a_suspended_outcome_is_dropped_and_its_market_with_it():
    assert parse_maxbet_odds([_total("2.5", 1.8, 2.0, over_status=1)]) == []


def test_an_outcome_whose_text_contradicts_its_id_is_not_trusted():
    swapped = _1x2()
    swapped["outcomes"][0]["outcome"] = "2"
    assert parse_maxbet_odds([swapped]) == []


def test_each_open_outcome_keeps_its_own_row_id_for_the_ticket():
    """SR9-2: ``?outcome=`` needs ``outcomes[].id``, not the ``outcomeId`` type."""
    one_x_two = _1x2()
    for row, row_id in zip(one_x_two["outcomes"], (146730861, 146730862, 146730863), strict=True):
        row["id"] = row_id
    total = _total("2.5", 1.8, 2.0)
    for row, row_id in zip(total["outcomes"], (147294042, 147294040), strict=True):
        row["id"] = row_id

    by_type = {market.market_type: market for market in parse_maxbet_odds([one_x_two, total])}

    assert by_type[MarketType.MATCH_RESULT].outcome_ids == {
        "1": "146730861",
        "X": "146730862",
        "2": "146730863",
    }
    # The label a total carries is the parser's ("Over 2.5"), and the id moves
    # with it.
    assert by_type[MarketType.OVER_UNDER_2_5].outcome_ids == {
        "Under 2.5": "147294042",
        "Over 2.5": "147294040",
    }


def test_an_epoch_update_date_is_not_logged_as_a_dropped_kickoff(monkeypatch, caplog):
    """The live ``updateDate`` is a ms epoch string (2026-12-11 capture).

    It leaves the source time empty, as before, without ``parse_dt`` warning
    that a listing's kickoff was dropped.
    """
    import scrapers.common as common

    monkeypatch.setattr(common, "_UNPARSED_SHAPES", set())
    total = _total("2.5", 1.8, 2.0)
    for row in total["outcomes"]:
        row["updateDate"] = "1796972749000"
        row["providerTimestamp"] = "2026-12-11T07:05:41.000+0000"

    with caplog.at_level("WARNING"):
        [market] = parse_maxbet_odds([total])

    assert {odd.label: odd.value for odd in market.odds} == {"Over 2.5": 1.8, "Under 2.5": 2.0}
    assert all(odd.source_updated_at is None for odd in market.odds)
    assert "unreadable kickoff" not in caplog.text


def test_update_date_is_each_prices_change_time_and_never_a_source_time():
    """B1 (operator, 2026-12-11): show when MaxBet last changed the price.

    ``updateDate`` reaches ``price_changed_at`` per outcome; the stale-price
    guard reads ``source_updated_at`` only, which stays empty, so a price
    unchanged for hours is never refused because of it.
    """
    total = _total("2.5", 1.8, 2.0)
    total["outcomes"][0]["updateDate"] = "1796972749000"  # the under
    total["outcomes"][1]["updateDate"] = "1796908452123"  # the over
    total["outcomes"][1]["providerTimestamp"] = "2026-12-10T13:14:12.000+0000"

    [market] = parse_maxbet_odds([total])

    changed = {odd.label: odd.price_changed_at for odd in market.odds}
    assert changed == {
        "Under 2.5": datetime(2026, 12, 11, 7, 5, 49),
        "Over 2.5": datetime(2026, 12, 10, 13, 14, 12, 123000),
    }
    assert all(odd.source_updated_at is None for odd in market.odds)


@pytest.mark.parametrize("raw", [None, "", "2026-12-11T07:05:41.000+0000", "12ab", 17969727490])
def test_an_update_date_that_is_not_an_epoch_string_is_left_empty(raw):
    total = _total("2.5", 1.8, 2.0)
    for row in total["outcomes"]:
        row["updateDate"] = raw
    [market] = parse_maxbet_odds([total])
    assert all(odd.price_changed_at is None for odd in market.odds)


def test_a_payload_without_row_ids_still_parses_and_leaves_the_ticket_unset():
    """A feed without ``id`` still prices; only the slip route is lost, never guessed."""
    [market] = parse_maxbet_odds([_1x2()])
    assert market.outcome_ids == {}
    assert {odd.label for odd in market.odds} == {"1", "X", "2"}


@pytest.mark.parametrize("mode", ["prematch", "live"])
def test_the_dated_capture_carries_each_row_id_the_ticket_needs(mode):
    capture = json.loads((FIXTURE / f"maxbet_{mode}.json").read_text(encoding="utf-8"))
    raw_ids: dict[str, set[str]] = {}
    for block in capture["bets"]:
        raw_ids.setdefault(str(block["id"]), set()).update(
            str(outcome["id"]) for outcome in block["outcomes"]
        )

    markets = parse_maxbet_odds(capture["bets"], mode=mode)

    assert markets
    for market in markets:
        assert set(market.outcome_ids) == {odd.label for odd in market.odds}
        assert set(market.outcome_ids.values()) <= raw_ids[market.source_id]


def test_parse_events_builds_a_match_with_identity_and_link_fields():
    [match] = MaxBetScraper().parse_events([_event()])
    assert (match.home_team, match.away_team) == ("Bochum", "Mainz")
    assert match.league == "Germany DFB Pokal"
    assert match.country == ""
    assert match.kickoff == datetime(2026, 10, 27, 17, 0)
    assert match.event_id == "914594"
    assert match.betradar_id == "74374512"
    # SR9-1 operator decision: the declared page is the one a browser renders.
    assert match.url == "https://www.maxbet.ba/ba/sportsbook/match/914594"
    assert match.deep_link_verified is False
    assert {m.market_type for m in match.markets} == {
        MarketType.MATCH_RESULT, MarketType.OVER_UNDER_2_5,
    }


def test_the_event_name_spelling_wins_over_abbreviated_competitors():
    [match] = MaxBetScraper().parse_events([_event(
        name="Boston River v Torque",
        competitors=[{"name": "Boston River"}, {"name": "Montevideo C."}],
    )])
    assert match.away_team == "Torque"


def test_competitors_are_used_when_the_name_cannot_be_split():
    [match] = MaxBetScraper().parse_events([_event(name="Bochum vs Mainz")])
    assert (match.home_team, match.away_team) == ("Bochum", "Mainz")


def test_league_gains_the_country_when_it_lacks_it():
    [match] = MaxBetScraper().parse_events([_event(leagueName="Cup", categoryName="Paraguay")])
    assert match.league == "Paraguay - Cup"


def test_outrights_live_games_and_other_sports_are_not_prematch_listings():
    events = [
        _event(id=1, eventType="Tournament"),
        _event(id=2, status=3),
        _event(id=3, sportId=2),
        _event(id=4, antepost=True),
        _event(id=5, odds=[]),
        _event(id=6),
        _event(id=6),
    ]
    assert [m.event_id for m in MaxBetScraper().parse_events(events)] == ["6"]
    assert [m.event_id for m in MaxBetScraper().parse_events(events, live=True)] == ["2"]
