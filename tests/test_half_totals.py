"""First- and second-half goal totals (2026-11-28).

Parsers are fed the dated capture in ``docs/evidence/2026-11-28-half-totals/``
(three matches per book, trimmed to the half-total blocks). The engine half
checks that each line is its own market: compared, priced and price-guarded
per line, and never paired across halves or with the full-time total.
"""

from __future__ import annotations

import copy
import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from engine.arbitrage import ArbitrageEngine
from engine.market_consensus import devigged, find_outliers, market_line
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue
from scrapers import mozzartbet as mz
from scrapers.common import (
    half_line,
    half_ou_from_ranges,
    half_ou_markets,
    parse_nsoft_half_totals,
)
from scrapers.maxbet import parse_maxbet_half_totals
from scrapers.mbet import _half_totals
from scrapers.premier_kladionica import FOOTBALL_SPORT_ID, PremierKladionicaScraper
from scrapers.sportplus import SportPlusScraper

EVIDENCE = Path(__file__).resolve().parent.parent / "docs/evidence/2026-11-28-half-totals"
FH, SH = MarketType.FIRST_HALF_OU, MarketType.SECOND_HALF_OU
KICKOFF = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1)


def _load(name: str) -> dict:
    with gzip.open(EVIDENCE / f"{name}.json.gz", "rt", encoding="utf-8") as fh:
        return json.load(fh)


def _by_line(markets: list[Market]) -> dict[tuple[MarketType, str], dict[str, float]]:
    out: dict[tuple[MarketType, str], dict[str, float]] = {}
    for market in markets:
        line = market_line(market)
        assert line, f"{market} is not one complete line"
        key = (market.market_type, line)
        assert key not in out, f"{key} parsed twice"
        out[key] = {o.label: o.value for o in market.odds}
    return out


def _event(events: list[dict], needle: str) -> dict:
    return next(e for e in events if needle in str(e["name"]))


# ─── helpers ────────────────────────────────────────────────────────────────

def test_half_line_accepts_only_the_supported_lines():
    assert [half_line(x) for x in ("0.5", "1,5", 2.5, "3.5", "1", "", None, "x")] == [
        "0.5", "1.5", "2.5", None, None, None, None, None,
    ]


def test_ranges_map_only_exact_complements():
    markets = half_ou_from_ranges(SH, {"0": 4.0, "1+": 1.2, "2+": 2.0, "1-2": 1.5, "3+": 4.0})
    # 1.5 has no "0-1" and 2.5 has no "0-2": only the complete 0.5 pair is read.
    assert _by_line(markets) == {(SH, "0.5"): {"Over 0.5": 1.2, "Under 0.5": 4.0}}


def test_an_incomplete_or_non_positive_pair_is_not_a_market():
    assert half_ou_markets(FH, {"0.5": (1.3, None), "1.5": (2.0, 1.0), "3.5": (5.0, 1.1)}) == []
    with pytest.raises(ValueError):
        half_ou_markets(MarketType.OVER_UNDER_2_5, {"2.5": (2.0, 2.0)})


# ─── adapters, against the capture ──────────────────────────────────────────

@pytest.mark.parametrize("book", ["admiralbet", "mdshop"])
def test_nsoft_reads_143_and_144_by_outcome_type(book):
    event = _event(_load(book)["events"], "Betis")
    parsed = _by_line(parse_nsoft_half_totals(event["bets"], {"sport_id": "1"}))
    assert set(parsed) == {(t, line) for t in (FH, SH) for line in ("0.5", "1.5", "2.5")}
    assert parsed[(FH, "0.5")] == {"Over 0.5": 1.31, "Under 0.5": 3.55}
    assert parsed[(SH, "1.5")] == {"Over 1.5": 1.82, "Under 1.5": 1.99}


def test_nsoft_unknown_outcome_type_drops_the_line():
    event = _event(_load("admiralbet")["events"], "Betis")
    bets = copy.deepcopy(event["bets"])
    for bet in bets:
        if bet["betTypeId"] == 143 and bet["sBV"] == "0.5":
            bet["betOutcomes"][0]["betTypeOutcomeId"] = 999
    parsed = _by_line(parse_nsoft_half_totals(bets))
    assert (FH, "0.5") not in parsed and (FH, "1.5") in parsed


def test_mbet_ranges_become_half_totals():
    event = _event(_load("mbet")["events"], "Frosinone")
    parsed = _by_line(_half_totals("fb", event["odds"]))
    assert parsed[(FH, "0.5")] == {"Over 0.5": 1.18, "Under 0.5": 4.5}
    assert parsed[(SH, "1.5")] == {"Over 1.5": 1.56, "Under 1.5": 2.35}
    assert parsed[(SH, "2.5")] == {"Over 2.5": 2.68, "Under 2.5": 1.43}


def test_premier_reads_both_halves_one_market_per_line():
    data = _load("premier_kladionica")
    f = FOOTBALL_SPORT_ID
    set_tip = {(f, int(k)): v for k, v in data["set_tip"].items()}
    set_tip_var = {(f, *map(int, k.split("/"))): v for k, v in data["set_tip_var"].items()}
    set_tip_tip = {(f, *map(int, k.split("/"))): v for k, v in data["set_tip_tip"].items()}
    event = _event(data["events"], "Betis")
    markets = PremierKladionicaScraper()._build_markets(
        event["rows"], set_tip, set_tip_var, set_tip_tip, live=False
    )
    parsed = _by_line([m for m in markets if m.market_type in (FH, SH)])
    assert parsed[(FH, "0.5")] == {"Over 0.5": 1.27, "Under 0.5": 3.55}
    assert parsed[(SH, "1.5")] == {"Over 1.5": 1.85, "Under 1.5": 2.0}
    assert len([k for k in parsed if k[0] is FH]) == 3


def test_sportplus_reads_298_and_the_goal_in_first_half_market():
    event = _event(_load("sportplus")["events"], "Koln")
    markets = SportPlusScraper()._parse_markets(event["markets"])
    parsed = _by_line([m for m in markets if m.market_type in (FH, SH)])
    assert set(parsed) <= {(FH, "0.5"), (FH, "1.5")}
    assert (FH, "1.5") in parsed


def test_sportplus_requires_id_and_name_together():
    event = _event(_load("sportplus")["events"], "Koln")
    raw = copy.deepcopy(event["markets"])
    for market in raw:
        market["name"] = "ZBROJ GOLOVA 1. POL. 2.5"
    markets = SportPlusScraper()._parse_markets(raw)
    assert not [m for m in markets if m.market_type in (FH, SH)]


def test_maxbet_reads_62_and_82():
    event = _event(_load("maxbet")["events"], "Betis")
    parsed = _by_line(parse_maxbet_half_totals(event["odds"]))
    assert parsed[(FH, "0.5")] == {"Over 0.5": 1.3, "Under 0.5": 4.0}
    assert parsed[(SH, "1.5")] == {"Over 1.5": 1.8, "Under 1.5": 2.0}
    assert (FH, "3.5") not in parsed


def test_maxbet_outcome_text_must_agree_with_the_id():
    event = _event(_load("maxbet")["events"], "Betis")
    odds = copy.deepcopy(event["odds"])
    for market in odds:
        if market["id"] == 62:
            for outcome in market["outcomes"]:
                outcome["outcome"] = "Ug 2P više {total}"
    parsed = _by_line(parse_maxbet_half_totals(odds))
    assert not [k for k in parsed if k[0] is FH]


def _mozzart_markets(rows: list[dict]) -> list[Market]:
    meta = mz.learn_family_table(rows)
    out: list[Market] = []
    for row in rows:
        event = mz._synthesize_event(
            {"id": row["id"], "participants": [{"name": "A"}, {"name": "B"}],
             "startTime": 1, "competition": {"id": 1, "name": "x"}},
            row["kodds"], meta,
        )
        assert event is not None
        out += mz._parse_markets(event)
    return out


def test_mozzart_half_families_are_learned_and_parsed():
    rows = _load("mozzartbet")["rows"]
    meta = mz.learn_family_table(rows)
    assert {short for _gid, short, _name in meta.values()} == {"1ug", "2ug"}
    markets = _mozzart_markets(rows[:1])
    assert {m.market_type for m in markets} == {FH, SH}


def test_mozzart_half_ranges_never_become_full_time_totals():
    """'Ukupno golova prvo poluvrijeme' contains 'ukupno golova'; it must not
    reach the full-time totals branch, even with an unknown game id."""
    event = {"odds": [
        {"game": {"id": 77, "shortName": "x", "name": "Ukupno golova prvo poluvrijeme"},
         "subgame": {"name": "2+"}, "value": 2.4},
        {"game": {"id": 77, "shortName": "x", "name": "Ukupno golova prvo poluvrijeme"},
         "subgame": {"name": "0-1"}, "value": 1.6},
    ]}
    markets = mz._parse_markets(event)
    assert not [m for m in markets if m.market_type.value.startswith("over_under")]


# ─── engine ─────────────────────────────────────────────────────────────────

def _half(market_type: MarketType, line: str, over: float, under: float) -> Market:
    return Market(market_type=market_type, odds=[
        OddsValue(label=f"Over {line}", value=over),
        OddsValue(label=f"Under {line}", value=under),
    ])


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


def test_market_line_needs_one_exact_pair():
    assert market_line(_half(SH, "1.5", 1.9, 1.9)) == "1.5"
    two_lines = Market(market_type=FH, odds=[
        *_half(FH, "0.5", 1.3, 3.5).odds, *_half(FH, "1.5", 2.4, 1.6).odds,
    ])
    assert market_line(two_lines) == "" and devigged(two_lines) is None
    assert devigged(_half(FH, "3.5", 9.0, 1.05)) is None


def test_second_half_surebet_is_found_per_line():
    group = _group({
        "mbet": [_half(SH, "1.5", 2.10, 1.80)],
        "maxbet": [_half(SH, "1.5", 1.70, 2.20)],
    })
    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.5, investment=100.0, enabled_markets={"second_half_ou"}
    )
    assert len(surebets) == 1 and surebets[0].market_type is SH
    assert {s.outcome_label for s in surebets[0].stakes} == {"Over 1.5", "Under 1.5"}


def test_halves_never_pair_with_each_other_or_full_time():
    group = _group({
        "mbet": [_half(FH, "1.5", 2.6, 1.3)],
        "maxbet": [_half(SH, "1.5", 1.3, 2.6)],
        "premier_kladionica": [Market(market_type=MarketType.OVER_UNDER_1_5, odds=[
            OddsValue(label="Over 1.5", value=1.3), OddsValue(label="Under 1.5", value=2.6),
        ])],
    })
    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.5, investment=100.0,
        enabled_markets={"first_half_ou", "second_half_ou", "over_under_1_5"},
    )
    assert surebets == []


def test_price_guard_compares_each_half_line_on_its_own():
    group = _group({
        "mbet": [_half(FH, "0.5", 1.30, 3.60), _half(FH, "1.5", 2.40, 1.60)],
        "maxbet": [_half(FH, "0.5", 1.31, 3.50), _half(FH, "1.5", 2.45, 1.58)],
        "sportplus": [_half(FH, "0.5", 1.29, 3.70), _half(FH, "1.5", 2.35, 1.62)],
        # An outlier on 1.5 only (a swapped pair).
        "premier_kladionica": [_half(FH, "0.5", 1.30, 3.55), _half(FH, "1.5", 1.60, 2.40)],
    })
    outliers, compared = find_outliers([group])
    assert compared == 2
    flagged = {(row["bookmaker"], row["label"]) for row in outliers}
    assert ("premier_kladionica", "Over 1.5") in flagged
    assert not any(label.endswith("0.5") for _book, label in flagged)


# ─── WWIN (id 446, named in the site's staticContent table) ─────────────────

def test_wwin_names_446_as_first_half_goals_and_53_as_cards():
    names = {m["id"]: m["np"] for m in _load("wwin")["market_names"]}
    assert names[446] == "1. pol. - zbir golova"
    assert names[53] == "1. pol. - zbir kartona"


def test_wwin_reads_446_at_the_supported_lines_only():
    from scrapers.wwin import _build_markets_from_bets

    event = _event(_load("wwin")["events"], "Brentford")
    markets = _build_markets_from_bets(event["bets"])
    parsed = _by_line([m for m in markets if m.market_type in (FH, SH)])
    # The operator's slip: first-half Under 0.5 at 3.45. Quarter and whole
    # lines (0.75, 1, 1.25 ...) are not read; 710 offers only 1.5 here.
    assert parsed == {
        (FH, "0.5"): {"Over 0.5": 1.27, "Under 0.5": 3.45},
        (FH, "1.5"): {"Over 1.5": 2.2, "Under 1.5": 1.6},
        (FH, "2.5"): {"Over 2.5": 4.6, "Under 2.5": 1.16},
        (SH, "1.5"): {"Over 1.5": 1.75, "Under 1.5": 1.97},
    }
    live = _build_markets_from_bets(event["bets"], mode="live")
    assert not [m for m in live if m.market_type in (FH, SH)]


def test_wwin_cards_and_odd_outcomes_never_become_goal_totals():
    from scrapers.wwin import _build_markets_from_bets

    bets = copy.deepcopy(_load("wwin")["match_page_half_bets"])
    cards = [b for b in bets if b["idBt"] == 53]
    assert cards and not _build_markets_from_bets(cards)
    goals = [b for b in bets if b["idBt"] == 446 and b["spec"] == "total=1,5"]
    goals[0]["odds"][0]["t"] = "Over and home"
    assert not _build_markets_from_bets(goals)
    twice = [b for b in bets if b["idBt"] == 446 and b["spec"] == "total=0,5"] * 2
    assert not _build_markets_from_bets(twice)


def test_wwin_half_totals_cost_one_more_request_group():
    from scrapers.wwin import _request_market_ids

    ids = _request_market_ids("prematch")
    pairs = [ids[i:i + 2] for i in range(0, len(ids), 2)]
    assert pairs == [[95, 6], [3, 11], [2, 446], [710]]
    assert not {446, 710} & set(_request_market_ids("live"))
