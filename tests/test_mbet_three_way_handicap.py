"""SR10-5: MBet's football `ofb:hc` is a three-way handicap, not an Asian line.

WHAT THESE TESTS PROVE
----------------------
The 2026-11-12 capture of MBet's football offer (18 events, 112 handicap line
groups) keys each line as ``ofb:hc:{H1,HX,H2}|{line}``: the key line is the HOME
team's handicap and ``HX`` is the draw at that line. Every one of the 112 groups
carried ``HX``; the three legs sum to an implied 1.064-1.182, while ``H1`` +
``H2`` alone sums to 0.824-1.039. That underround exists only because the
exact-margin draw is missing from the two-way reading.

The parser used to read ``H1``/``H2`` as an Asian handicap and derive the sign
from the prices ("the favourite is negative"). On a near-balanced line that
inverted the side, and because the payload carries both signs of every line
(``H1|1`` and ``H1|-1``), the same label was emitted twice -- ``1 -1`` at 4.33
and at 1.51 in one market. Priced against another book, the 0.893 two-way
underround is a phantom edge; the "leg" it buys loses when the home side wins by
exactly the line, because that case is ``HX``, not a push.

These tests pin the fix against the captured payload: the family is dropped, so
the scan reports MBet without a handicap instead of with a false one.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
* That a three-way handicap is priced at all. The operator decided on
  2026-11-12 not to add new market types (SR10-8), so the family stays dropped
  by decision — this is not a parser gap waiting to be filled.
* That MBet never serves a two-way football handicap. The capture shows it does
  not today. If it ever does, its key convention (which side owns the line) needs
  its own capture before the parser may read it -- the basketball keys are signed
  per side and the football three-way keys are not, so the convention cannot be
  carried over.
"""

from __future__ import annotations

import json
from pathlib import Path

from models.schemas import MarketType, Match
from scrapers.mbet import MBetScraper, _resolve_mbet_market, _resolve_mbet_sport_market

FIXTURE = Path(__file__).parent / "fixtures" / "markets" / "mbet_prematch.json"
SIDES = ("H1", "HX", "H2")


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _parse_captured_football() -> Match:
    """Drive the real parser with the captured football odds."""
    data = _fixture()
    event = {
        "id": "mbet-fixture",
        "id_sport": data["context"]["id_sport"],
        "utc_scheduled": "2026-11-13T18:00:00",
        "competitors": [{"name": "Fixture Home"}, {"name": "Fixture Away"}],
        "odds": data["bets"],
    }
    scraper = MBetScraper()
    match = scraper._parse_event(event, set(), live=False)
    assert match is not None
    return match


def _captured_group(data: dict) -> tuple[str, dict[str, float]]:
    """The one `ofb:hc` line group the capture keeps, keyed by side."""
    odds = data["bets"]
    line = next(
        key.split("|", 1)[1] for key in odds if key.startswith("ofb:hc:H1|")
    )
    return line, {
        side: odds[f"ofb:hc:{side}|{line}"]["value"] for side in SIDES
    }


def test_the_captured_group_is_a_three_way_offer_not_an_underround():
    """The two-way reading of a real group is an impossible underround."""
    line, prices = _captured_group(_fixture())

    two_way = 1 / prices["H1"] + 1 / prices["H2"]
    three_way = two_way + 1 / prices["HX"]

    assert set(prices) == set(SIDES), f"line {line} has no draw at the line"
    assert two_way < 1.0, (
        f"line {line}: H1+H2 imply {two_way:.3f}, so reading it as a two-way "
        "market would invent an arbitrage inside one book"
    )
    assert three_way > 1.05, (
        f"line {line}: H1+HX+H2 imply {three_way:.3f}, which is a normal "
        "overround for a three-way handicap"
    )


def test_a_captured_handicap_group_is_not_emitted_as_an_asian_handicap():
    match = _parse_captured_football()

    assert MarketType.ASIAN_HANDICAP not in {m.market_type for m in match.markets}
    assert MarketType.HANDICAP not in {m.market_type for m in match.markets}


def test_the_capture_produces_no_duplicate_outcome_labels():
    """The old sign guess emitted `1 -1` twice; a market cannot repeat a label."""
    match = _parse_captured_football()

    labels = [odd.label for market in match.markets for odd in market.odds]
    assert len(labels) == len(set(labels)), f"duplicate outcome labels: {labels}"


def test_a_two_way_football_handicap_group_is_not_priced_from_a_guess():
    """Fail closed: football's key convention is unproven without the draw leg."""
    odds = {
        "ofb:fs:1": {"value": 2.1, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:fs:X": {"value": 3.3, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:fs:2": {"value": 3.2, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:H1|-1.0": {"value": 2.02, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:H2|-1.0": {"value": 1.98, "market_status": "ACTIVE", "oddtype_status": 1},
    }

    resolved = _resolve_mbet_market("fb", odds)

    assert "asian_handicap" not in resolved


def test_both_signs_of_one_captured_line_do_not_collide():
    """The payload carries H1|1 and H1|-1; neither may become a two-way label."""
    odds = {
        "ofb:hc:H1|-1.0": {"value": 4.33, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:HX|-1.0": {"value": 4.33, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:H2|-1.0": {"value": 1.50, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:H1|1.0": {"value": 1.51, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:HX|1.0": {"value": 4.33, "market_status": "ACTIVE", "oddtype_status": 1},
        "ofb:hc:H2|1.0": {"value": 4.33, "market_status": "ACTIVE", "oddtype_status": 1},
    }

    resolved = _resolve_mbet_market("fb", odds)

    # The old rule mapped both signs onto "home -1" whenever the home price was
    # the shorter one, so it produced `1 -1` at 1.51 next to `1 -1` at 4.33.
    assert "asian_handicap" not in resolved
    labels = [odd.label for market in resolved.values() for odd in market]
    assert len(labels) == len(set(labels))


def test_the_basketball_handicap_still_reads_its_signed_keys():
    """Only football changed: basketball keys are signed per side and are kept."""
    resolved = _resolve_mbet_sport_market(
        "bb",
        {"obb:fsot:1": 1.82, "obb:fsot:2": 2.05,
         "obb:hc:H1|-6.5": 2.42, "obb:hc:H2|6.5": 1.52},
    )

    assert {(o.label, o.value) for o in resolved["handicap"][0][1]} == {
        ("1 -6.5", 2.42), ("2 +6.5", 1.52)
    }


def test_a_dropped_family_is_not_reported_as_a_new_market(monkeypatch):
    """`ofb:hc` is known and deliberately unpriced, so it is not 'unmapped'."""
    from engine import market_registry

    monkeypatch.setattr(market_registry, "unmapped_markets", {})

    _resolve_mbet_market("fb", _fixture()["bets"])

    assert "mbet:ofb:hc" not in market_registry.unmapped_markets
