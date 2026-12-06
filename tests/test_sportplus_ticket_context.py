"""D1: SportPlus markets carry the block their priced legs came from.

The ticket filler finds a pick by the block's ``code`` and the pick's
``alias``. The goal totals are built after the block loop from the goal-range
blocks (800/802), and they used to be tagged with whatever block the loop saw
last (the 2026-11-04 replay tags O/U 1.5/2.5/3.5 all with block 320) and with
"Više"/"Manje" aliases the range blocks do not have. Now each leg keeps its own
block and alias: a market whose legs share one block gets that block's code, a
market whose legs come from two blocks gets no code (the filler refuses rather
than guesses), and a directly listed O/U 2.5 (768) keeps its own context unless
a range quote beats one of its legs. Prices, labels and emitted markets are
unchanged.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from models.schemas import Market
from scrapers.sportplus import SportPlusScraper

FIXTURE = Path(__file__).parent / "fixtures" / "markets" / "sportplus_prematch.json"


def _blocks() -> list[dict[str, Any]]:
    """The captured blocks, each given a code (the capture dropped ``code``)."""
    blocks = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["bets"])
    for block in blocks:
        block["code"] = f"64500{block['id']:05d}"
    return blocks


def _by_type(blocks: list[dict[str, Any]]) -> dict[str, Market]:
    return {m.market_type.value: m for m in SportPlusScraper()._parse_markets(blocks)}


def _context(market: Market) -> tuple[str, str, dict[str, str]]:
    ctx = market.source_context
    return (
        ctx["sportplus_market_code"],
        ctx["sportplus_market_id"],
        json.loads(ctx["sportplus_odd_aliases"]),
    )


def _code(block_id: int) -> str:
    return f"64500{block_id:05d}"


def test_prices_and_emitted_markets_are_the_captured_ones():
    markets = _by_type(_blocks())

    assert {k: {o.label: o.value for o in m.odds} for k, m in markets.items()} == {
        "1x2": {"1": 1.6, "X": 4.1, "2": 5.0},
        "double_chance": {"1X": 1.15, "X2": 2.05, "12": 1.2},
        "btts": {"GG": 1.8, "NG": 1.9},
        "over_under_2_5": {"Over 2.5": 1.75, "Under 2.5": 1.95},
        "over_under_1_5": {"Over 1.5": 1.2, "Under 1.5": 3.5},
        "over_under_3_5": {"Over 3.5": 3.15, "Under 3.5": 1.3},
    }


def test_the_directly_listed_total_keeps_its_own_block():
    """768 and the range block tie on both legs; the earlier 768 quote stays."""
    market = _by_type(_blocks())["over_under_2_5"]

    assert _context(market) == (_code(768), "768", {"Over 2.5": "Više", "Under 2.5": "Manje"})
    assert market.source_id == "768"


@pytest.mark.parametrize(
    ("market_type", "aliases", "blocks"),
    [
        ("over_under_1_5", {"Over 1.5": "2+", "Under 1.5": "01"}, {"802", "800"}),
        ("over_under_3_5", {"Over 3.5": "4+", "Under 3.5": "03"}, {"800", "802"}),
    ],
)
def test_a_total_built_from_two_range_blocks_gets_no_ticket_code(market_type, aliases, blocks):
    market = _by_type(_blocks())[market_type]

    code, market_id, got_aliases = _context(market)
    assert (code, market_id) == ("", "")
    assert got_aliases == aliases
    assert set(market.source_id.split(",")) == blocks


def test_a_total_from_one_range_block_names_that_block_and_its_aliases():
    blocks = [b for b in _blocks() if b["id"] != 768]

    market = _by_type(blocks)["over_under_2_5"]

    assert _context(market) == (_code(800), "800", {"Over 2.5": "3+", "Under 2.5": "02"})
    assert market.source_id == "800"
    assert {o.label: o.value for o in market.odds} == {"Over 2.5": 1.75, "Under 2.5": 1.95}


def test_a_range_quote_that_beats_one_listed_leg_leaves_no_ticket_code():
    """The best quote per leg is still published; its two legs now differ in block."""
    blocks = _blocks()
    range_800 = next(b for b in blocks if b["id"] == 800)
    next(o for o in range_800["odds"] if o["alias"] == "02")["value"] = 2.5

    market = _by_type(blocks)["over_under_2_5"]

    assert {o.label: o.value for o in market.odds} == {"Over 2.5": 1.75, "Under 2.5": 2.5}
    code, market_id, aliases = _context(market)
    assert (code, market_id) == ("", "")
    assert aliases == {"Over 2.5": "Više", "Under 2.5": "02"}
    assert market.source_id == "768,800"


def test_a_single_block_market_keeps_its_block():
    markets = _by_type(_blocks())

    assert _context(markets["1x2"]) == (_code(1), "1", {"1": "1", "X": "X", "2": "2"})
    assert _context(markets["btts"]) == (_code(6), "6", {"GG": "Da", "NG": "Ne"})
    assert markets["1x2"].source_id == "1"
