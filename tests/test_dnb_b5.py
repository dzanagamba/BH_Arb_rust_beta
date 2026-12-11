"""Draw no bet ≡ Asian handicap 0 (B5, 2026-12-11).

Evidence: ``docs/evidence/2026-12-11-dnb/`` — live captures from the endpoints
each adapter already calls. NSoft 154 is named "Draw No Bet" (outcomes 1/2, no
line); MBet carries ``ofb:dnb:1``/``ofb:dnb:2`` ACTIVE; WWIN ``idBt=7`` (spec
"") is the draw-no-bet block ``MARKET_MAPPING.md`` already names; Premier
``KLAĐENJE NA POBJEDU`` quotes ``kp1``/``kp2`` between the double-chance and
1X2 prices; SportPlus id 25 "AZIJSKI HENDIKEP" states in its own description
that a draw settles at odds 1.00 — the AH 0 settlement. So DNB is emitted as
``asian_handicap`` at line 0 ("1 0"/"2 0") and pairs through the existing line
market, push included.
"""

from __future__ import annotations

import copy
import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from engine.arbitrage import ArbitrageEngine
from engine.market_consensus import devigged, find_outliers, market_line
from engine.market_registry import ids_for, registry
from engine.pricing_invariant import outcome_returns
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue
from scrapers.common import normalize_outcome, parse_nsoft_bets
from scrapers.mbet import _resolve_mbet_market
from scrapers.nsoft import parse_bets as nsoft_parse_bets
from scrapers.premier_kladionica import PremierKladionicaScraper
from scrapers.sportplus import SportPlusScraper
from scrapers.wwin import _build_markets_from_bets, _request_market_ids

EVIDENCE = Path(__file__).resolve().parent.parent / "docs/evidence/2026-12-11-dnb"
AH = MarketType.ASIAN_HANDICAP
KICKOFF = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1)


def _load(name: str) -> dict:
    with gzip.open(EVIDENCE / f"{name}.json.gz", "rt", encoding="utf-8") as fh:
        return json.load(fh)


def _ah_prices(markets: list[Market]) -> dict[str, float]:
    found = [m for m in markets if m.market_type is AH]
    assert len(found) == 1, f"expected one AH market, got {found}"
    return {o.label: o.value for o in found[0].odds}


def _group(books: dict[str, list[Market]]) -> MatchGroup:
    return MatchGroup(
        status="verified", canonical_home="Sarajevo", canonical_away="Zeljeznicar",
        league="premier_liga_bih", kickoff=KICKOFF,
        matches=[
            Match(bookmaker=book, home_team="Sarajevo", away_team="Željezničar",
                  league="BiH - Premier Liga", kickoff=KICKOFF, markets=markets)
            for book, markets in books.items()
        ],
    )


def _ah(home: float, away: float, **kw) -> Market:
    return Market(market_type=AH, odds=[
        OddsValue(label="1 0", value=home), OddsValue(label="2 0", value=away),
    ], **kw)


# ─── registry ───────────────────────────────────────────────────────────────

def test_registry_maps_dnb_sources_to_ah_line_zero():
    expected = {
        "mdshop": {154}, "admiralbet": {154}, "wwin": {7},
        "mbet": {"ofb:dnb"}, "sportplus": {25},
        "premier_kladionica": {"KLAĐENJE_NA_POBJEDU"},
    }
    for book, ids in expected.items():
        assert ids_for(book, "prematch", AH) == ids, book
        spec = registry().lookup_type(book, "prematch", next(iter(ids)), AH)
        assert spec is not None and spec.line == 0.0 and spec.min_legs == 2
        assert spec.labels == {"1 0", "2 0"} and spec.settlement == "full_time"


def test_dnb_sources_leave_the_excluded_lists():
    reg = registry()
    assert "154" not in reg.excluded["mdshop"]
    assert "154" not in reg.excluded["admiralbet"]
    assert "7" not in reg.excluded["wwin"]
    assert "ofb:dnb" not in reg.excluded["mbet"]
    assert not any("KLAĐENJE*POBJEDU" in p for p in reg.excluded["premier_kladionica"])
    # The lookalikes stay excluded: win-to-nil, double win, three-way handicap.
    assert "153" in reg.excluded["mdshop"] and "174" in reg.excluded["mdshop"]
    assert "10" in reg.excluded["wwin"]


# ─── parsers, against the 2026-12-11 capture ────────────────────────────────

def test_nsoft_154_is_draw_no_bet_at_line_zero():
    for book in ("mdshop", "admiralbet"):
        event = _load(book)["events"][0]  # Sunderland - Nottingham Forest
        bets = [b for b in event["bets"] if b["betTypeId"] in (153, 154, 166, 174)]
        markets = parse_nsoft_bets(copy.deepcopy(bets), bookmaker=book, mode="prematch")
        # 153 (win to nil), 166 (first goal) and 174 (double win) emit nothing.
        assert _ah_prices(markets) == {"1 0": 2.42, "2 0": 1.52}
        assert markets[0].source_id == "154"


def test_nsoft_154_incomplete_pair_is_not_a_market():
    bets = [{"betTypeId": 154, "betOutcomes": [{"name": "1", "odd": 2.42}]}]
    assert parse_nsoft_bets(bets, bookmaker="mdshop", mode="prematch") == []
    assert nsoft_parse_bets(bets, "admiralbet") == []


def test_nsoft_ah_label_normalisation():
    assert normalize_outcome("1", AH) == "1 0"
    assert normalize_outcome("2", AH) == "2 0"
    assert normalize_outcome("1 0", AH) == "1 0"


def test_mbet_dnb_keys_become_ah_zero():
    event = _load("mbet")["events"][1]
    markets = _resolve_mbet_market("fb", copy.deepcopy(event["dnb"]))
    assert markets["asian_handicap"] and {
        o.label: o.value for o in markets["asian_handicap"]
    } == {"1 0": 1.42, "2 0": 2.55}


def test_mbet_dnb_suspended_side_is_not_a_market():
    event = _load("mbet")["events"][1]
    odds = copy.deepcopy(event["dnb"])
    odds["ofb:dnb:2"]["oddtype_status"] = 0
    markets = _resolve_mbet_market("fb", odds)
    assert "asian_handicap" not in markets


def test_wwin_idbt7_is_dnb_at_line_zero():
    event = _load("wwin")["events"][0]
    markets = _build_markets_from_bets(copy.deepcopy(event["bets"]))
    assert _ah_prices(markets) == {"1 0": 4.8, "2 0": 1.11}
    assert [m for m in markets if m.market_type is AH][0].source_id == "7"


def test_wwin_idbt7_requires_empty_spec_and_both_sides():
    event = _load("wwin")["events"][0]
    bets = [b for b in copy.deepcopy(event["bets"]) if b["idBt"] == 7]
    assert _build_markets_from_bets(bets)  # sanity: the captured pair parses
    with_spec = copy.deepcopy(bets)
    with_spec[0]["spec"] = "handicap=0"
    assert not [m for m in _build_markets_from_bets(with_spec) if m.market_type is AH]
    one_side = copy.deepcopy(bets)
    one_side[0]["odds"] = one_side[0]["odds"][:1]
    assert not [m for m in _build_markets_from_bets(one_side) if m.market_type is AH]


def test_wwin_dnb_rides_the_free_slot_of_the_710_pair():
    ids = _request_market_ids()
    pairs = [ids[i:i + 2] for i in range(0, len(ids), 2)]
    # 7 joins the single-id 710 group: one more id, zero more requests.
    assert pairs == [[95, 6], [3, 11], [2, 446], [710, 7]]


def test_premier_kp1_kp2_become_ah_zero():
    data = _load("premier_kladionica")
    set_tip: dict = {}
    set_tip_tip: dict = {}
    for row in data["events"][0]["decoded"]:
        set_tip[(2, row["setTipID"])] = row["setTipName"]
        set_tip_tip[(2, row["setTipID"], row["tipID"])] = row["code"]
    markets = PremierKladionicaScraper()._build_markets(
        [list(r) for r in data["events"][0]["rows"]], set_tip, {}, set_tip_tip
    )
    assert _ah_prices(markets) == {"1 0": 1.29, "2 0": 3.3}
    assert [m for m in markets if m.market_type is AH][0].source_id == "1437"


def test_premier_dnb_needs_the_exact_name_and_codes():
    scraper = PremierKladionicaScraper()
    rows = [[0, 0, 1437, 1, 1, 1.29, 1, 0, 0], [0, 0, 1437, 1, 2, 3.3, 1, 0, 0]]
    wrong_codes = scraper._build_markets(
        rows, {(2, 1437): "KLAĐENJE NA POBJEDU"}, {},
        {(2, 1437, 1): "1", (2, 1437, 2): "2"},
    )
    assert not [m for m in wrong_codes if m.market_type is AH]
    wrong_name = scraper._build_markets(
        rows, {(2, 1437): "KLAĐENJE NA POBJEDU - 1. POLUVRIJEME"}, {},
        {(2, 1437, 1): "kp1", (2, 1437, 2): "kp2"},
    )
    assert not [m for m in wrong_name if m.market_type is AH]


def test_sportplus_ah0_from_capture():
    market = _load("sportplus")["events"][0]["market"]
    markets = SportPlusScraper()._parse_markets([copy.deepcopy(market)])
    assert _ah_prices(markets) == {"1 0": 1.85, "2 0": 1.75}


# ─── pricing ────────────────────────────────────────────────────────────────

def test_dnb_crosses_sportplus_ah0_only_when_it_truly_crosses():
    group = _group({
        "mdshop": [_ah(2.42, 1.52)],        # NSoft DNB, captured prices
        "sportplus": [_ah(1.85, 1.95)],     # AH 0 away side makes the cross
    })
    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.5, investment=100.0, enabled_markets={"asian_handicap"}
    )
    assert len(surebets) == 1
    stakes = {s.bookmaker: s for s in surebets[0].stakes}
    assert set(stakes) == {"mdshop", "sportplus"}
    assert stakes["mdshop"].outcome_label == "1 0"
    assert stakes["sportplus"].outcome_label == "2 0"
    # Draw push: both stakes are refunded, never lost.
    returns = outcome_returns(AH, 0.0, surebets[0].stakes)
    total_staked = sum(s.stake for s in surebets[0].stakes)
    assert min(returns) == total_staked  # type: ignore[arg-type]
    assert all(r >= total_staked - 1e-9 for r in returns)
    # Decisive returns pay the crossed price on the winning leg.
    assert max(returns) > total_staked


def test_dnb_pair_that_does_not_cross_is_not_served():
    group = _group({
        "mbet": [_ah(1.90, 1.90)],
        "wwin": [_ah(1.90, 1.90)],
        "premier_kladionica": [_ah(1.90, 1.90)],
    })
    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.5, investment=100.0, enabled_markets={"asian_handicap"}
    )
    assert surebets == []


def test_dnb_never_pairs_across_lines():
    half_home = Market(market_type=AH, odds=[
        OddsValue(label="1 -0.5", value=2.60), OddsValue(label="2 +0.5", value=1.60),
    ])
    group = _group({
        "mbet": [_ah(2.60, 1.60)],
        "sportplus": [half_home],
    })
    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.5, investment=100.0, enabled_markets={"asian_handicap"}
    )
    assert surebets == []


def test_settlement_mismatch_refuses_the_different_settlement():
    # A regulation/overtime-style settlement is a different bet: its better
    # price must never be the leg that crosses.
    regulation = _ah(2.90, 1.90, settlement="includes_overtime")
    group = _group({
        "mbet": [_ah(2.20, 1.70)],
        "sportplus": [_ah(1.85, 1.95)],
        "wwin": [regulation],
    })
    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.5, investment=100.0, enabled_markets={"asian_handicap"}
    )
    assert len(surebets) == 1
    assert {s.bookmaker for s in surebets[0].stakes} == {"mbet", "sportplus"}
    # And a lone mismatched pair cannot cross at all.
    pair = _group({"mbet": [_ah(2.90, 1.90)], "wwin": [regulation]})
    alone = ArbitrageEngine().find_surebets(
        [pair], min_profit=0.5, investment=100.0, enabled_markets={"asian_handicap"}
    )
    assert lone_pair_books(alone) == set()


def lone_pair_books(surebets):
    return {s.bookmaker for sb in surebets for s in sb.stakes}


# ─── consensus / guards keying ──────────────────────────────────────────────

def test_market_line_keys_ah_by_its_home_line():
    assert market_line(_ah(1.90, 1.90)) == "0"
    neg = Market(market_type=AH, odds=[
        OddsValue(label="1 -0.5", value=1.90), OddsValue(label="2 +0.5", value=1.90),
    ])
    assert market_line(neg) == "-0.5"
    lone = Market(market_type=AH, odds=[OddsValue(label="1 0", value=1.90)])
    assert market_line(lone) == ""
    mismatched = Market(market_type=AH, odds=[
        OddsValue(label="1 0", value=1.90), OddsValue(label="2 +0.5", value=1.90),
    ])
    assert market_line(mismatched) == ""


def test_devigged_knows_a_complete_ah0_pair_only():
    probs = devigged(_ah(1.85, 1.75))
    assert probs is not None and abs(sum(probs.values()) - 1.0) < 1e-9
    assert devigged(Market(market_type=AH, odds=[OddsValue(label="1 0", value=1.9)])) is None


def test_price_guard_compares_each_ah_line_on_its_own():
    group = _group({
        "mbet": [_ah(1.85, 1.85)],
        "wwin": [_ah(1.86, 1.84)],
        "sportplus": [_ah(1.84, 1.86)],
        "premier_kladionica": [_ah(2.60, 1.60)],  # outlier on the 0 line only
    })
    outliers, compared = find_outliers([group])
    assert compared == 1
    flagged = {(row["bookmaker"], row["label"]) for row in outliers}
    assert ("premier_kladionica", "1 0") in flagged
    assert not any(book != "premier_kladionica" for book, _label in flagged)
