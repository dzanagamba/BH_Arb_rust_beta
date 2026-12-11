"""M12-4: every member book's last-scan prices for one verified group.

Display only. The table carries no margin, no stake, no link and no
surebet claim, so it can never be read as a price the certainty gate
checked. Orientation is proven from the raw team names alone (same order or
crosswise); a listing that is neither is skipped, never guessed.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from models.schemas import Market, MarketType, Match, OddsValue
from server import api
from server.app import app
from server.feed_views import group_odds_table


def _odds(*pairs: tuple[str, float]) -> list[OddsValue]:
    return [OddsValue(label=label, value=value) for label, value in pairs]


def _listing(
    bookmaker: str,
    event_id: str,
    home: str,
    away: str,
    markets: list[Market],
) -> dict[str, Any]:
    """One cached listing, dumped the way the scan stores it."""
    return Match(
        bookmaker=bookmaker,
        event_id=event_id,
        home_team=home,
        away_team=away,
        markets=markets,
    ).model_dump(mode="json")


def _entry(book: str, event_id: str, home_raw: str, away_raw: str) -> dict[str, Any]:
    return {
        "bookmaker": book,
        "event_id": event_id,
        "home_team_raw": home_raw,
        "away_team_raw": away_raw,
    }


def _row(*entries: dict[str, Any], group_id: int = 7, status: str = "verified") -> dict:
    return {
        "group_id": group_id,
        "canonical_match": "Sarajevo – Zeljeznicar",
        "kickoff": "2030-01-01T18:00:00",
        "status": status,
        "sport": "football",
        "bookmakers": list(entries),
    }


HOME, AWAY = "Sarajevo", "Zeljeznicar"


def _pair_of_1x2() -> tuple[dict, dict]:
    """Book A in the group's order; book B listing the teams reversed."""
    listing_a = _listing(
        "mbet", "a-1", HOME, AWAY,
        [Market(market_type=MarketType.MATCH_RESULT, odds=_odds(("1", 1.90), ("X", 3.50), ("2", 4.00)))],
    )
    # B's own "1" is Zeljeznicar at 3.40, its "2" is Sarajevo at 2.10.
    listing_b = _listing(
        "wwin", "b-1", AWAY, HOME,
        [Market(market_type=MarketType.MATCH_RESULT, odds=_odds(("1", 3.40), ("X", 3.20), ("2", 2.10)))],
    )
    return listing_a, listing_b


def _pair_of_entries() -> tuple[dict, dict]:
    """Both member entries in the group row's order (book A's order)."""
    return (
        _entry("mbet", "a-1", HOME, AWAY),
        _entry("wwin", "b-1", HOME, AWAY),
    )


def test_two_books_one_board():
    listing_a, listing_b = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, listing_b], [])

    assert len(table["boards"]) == 1
    board = table["boards"][0]
    assert board["market_type"] == "1x2"
    assert board["labels"] == ["1", "X", "2"]
    assert [row["bookmaker"] for row in board["rows"]] == ["mbet", "wwin"]
    assert board["best"]["1"] == {"value": 2.10, "books": ["wwin"]}
    assert board["best"]["X"] == {"value": 3.50, "books": ["mbet"]}
    assert board["best"]["2"] == {"value": 4.00, "books": ["mbet"]}
    assert table["skipped_books"] == []
    assert table["group_id"] == 7
    assert table["canonical_match"] == "Sarajevo – Zeljeznicar"


def test_a_reversed_listing_is_flipped():
    """The row exists for this: a price must never sit on the wrong side."""
    listing_a, listing_b = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, listing_b], [])
    wwin = table["boards"][0]["rows"][1]

    # B's "1" was 3.40 for Zeljeznicar; flipped, B's "1" is Sarajevo at 2.10.
    assert wwin["prices"]["1"] == {"value": 2.10, "stale": False}
    assert wwin["prices"]["2"] == {"value": 3.40, "stale": False}


def test_an_unprovable_orientation_is_skipped():
    listing_a, _ = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()
    other = _listing(
        "wwin", "b-1", "Some Other", "Naming",
        [Market(market_type=MarketType.MATCH_RESULT, odds=_odds(("1", 2.0), ("2", 2.2)))],
    )

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, other], [])

    assert table["boards"] == [], "a lone row is not a board"
    assert table["skipped_books"] == [
        {"bookmaker": "wwin", "reason": "orientation_unknown"}
    ]


def test_missing_and_ambiguous_listings_are_skipped():
    listing_a, listing_b = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()
    entry_missing = _entry("mdshop", "gone-9", HOME, AWAY)
    entry_twice = _entry("maxbet", "twin-1", HOME, AWAY)
    listings = [
        listing_a,
        listing_b,
        _listing("maxbet", "twin-1", HOME, AWAY, [Market(market_type=MarketType.MATCH_RESULT, odds=_odds(("1", 1.5)))]),
        _listing("maxbet", "twin-1", HOME, AWAY, [Market(market_type=MarketType.MATCH_RESULT, odds=_odds(("1", 1.6)))]),
    ]

    table = group_odds_table(
        _row(entry_a, entry_b, entry_missing, entry_twice), listings, []
    )

    assert table["skipped_books"] == [
        {"bookmaker": "mdshop", "reason": "listing_not_found"},
        {"bookmaker": "maxbet", "reason": "ambiguous_listing"},
    ]


def test_a_stale_price_is_never_best():
    listing_a = _listing(
        "mbet", "a-1", HOME, AWAY,
        [Market(market_type=MarketType.MATCH_RESULT, odds=_odds(("1", 1.90), ("X", 3.50), ("2", 4.00)))],
    )
    listing_b = _listing(
        "wwin", "b-1", AWAY, HOME,
        [Market(market_type=MarketType.MATCH_RESULT, odds=[
            OddsValue(label="1", value=3.40),
            OddsValue(label="X", value=3.20),
            # B's Sarajevo price at 2.10, marked frozen by the stale guard.
            OddsValue(label="2", value=2.10, stale_price=True),
        ])],
    )
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, listing_b], [])
    board = table["boards"][0]

    # After the flip B's "1" is Sarajevo at 2.10 — and it is stale.
    assert board["rows"][1]["prices"]["1"] == {"value": 2.10, "stale": True}
    assert board["best"]["1"] == {"value": 1.90, "books": ["mbet"]}
    assert board["best"]["2"] == {"value": 4.00, "books": ["mbet"]}


def test_a_quarantined_book_is_never_best():
    listing_a, listing_b = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, listing_b], ["wwin"])
    board = table["boards"][0]

    assert board["rows"][1]["priced"] is False
    # Every label's best comes from the priced book alone.
    for label in board["labels"]:
        assert board["best"][label]["books"] == ["mbet"]


def test_settlement_and_period_keep_boards_apart():
    # Both books list the winner market both ways: incl. overtime and
    # regulation. Different settlements are different bets, so two boards.
    listing_a = _listing(
        "mbet", "a-1", HOME, AWAY,
        [
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=_odds(("1", 1.90), ("X", 3.40), ("2", 2.00)),
                settlement="full_time_incl_ot",
            ),
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=_odds(("1", 2.30), ("X", 3.40), ("2", 1.70)),
                settlement="regulation",
            ),
        ],
    )
    listing_b = _listing(
        "wwin", "b-1", AWAY, HOME,
        [
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=_odds(("1", 2.10), ("X", 3.40), ("2", 1.95)),
                settlement="full_time_incl_ot",
            ),
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=_odds(("1", 2.25), ("X", 3.40), ("2", 1.75)),
                settlement="regulation",
            ),
        ],
    )
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, listing_b], [])

    assert len(table["boards"]) == 2
    assert {board["settlement"] for board in table["boards"]} == {
        "full_time_incl_ot",
        "regulation",
    }
    for board in table["boards"]:
        assert len(board["rows"]) == 2
    # And the two boards never share a best price: regulation's "1" is 2.30.
    by_settlement = {board["settlement"]: board for board in table["boards"]}
    assert by_settlement["full_time_incl_ot"]["best"]["1"] == {
        "value": 1.95,
        "books": ["wwin"],
    }
    assert by_settlement["regulation"]["best"]["1"] == {
        "value": 2.30,
        "books": ["mbet"],
    }


def test_a_board_needs_two_books():
    listing_a, _ = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a], [])

    assert table["boards"] == []


def test_the_table_carries_no_pricing_claim():
    listing_a, listing_b = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()

    table = group_odds_table(_row(entry_a, entry_b), [listing_a, listing_b], ["mdshop"])

    dump = json.dumps(table)
    for forbidden in ("margin", "profit", "stake", "url", "surebet"):
        assert forbidden not in dump, forbidden


def test_the_odds_route_answers_200_404_409(monkeypatch):
    listing_a, listing_b = _pair_of_1x2()
    entry_a, entry_b = _pair_of_entries()
    verified = _row(entry_a, entry_b, group_id=7)
    suggested = _row(entry_a, entry_b, group_id=8, status="suggested")
    monkeypatch.setattr(api, "cached_match_groups_report", [verified, suggested])
    monkeypatch.setattr(api, "cached_matches", [listing_a, listing_b])
    client = TestClient(app)

    ok = client.get("/api/groups/7/odds")
    assert ok.status_code == 200
    body = ok.json()
    assert body["group_id"] == 7
    assert body["boards"], "the verified group must have a board"
    assert "group" not in body

    assert client.get("/api/groups/99/odds").status_code == 404

    refused = client.get("/api/groups/8/odds")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Only a verified group has an odds table"
