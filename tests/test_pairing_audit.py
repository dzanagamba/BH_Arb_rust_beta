"""The pairing audit measures unpaired same-fixture offers, not raw counts."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.pairing_audit import audit, main
from server.pairing_audit import classify_miss

KICKOFF = "2026-11-07T18:00:00"


def _match(book: str, home: str, away: str, event_id: str, league: str = "league") -> dict:
    return {
        "bookmaker": book,
        "home_team": home,
        "away_team": away,
        "home_team_normalized": home.lower(),
        "away_team_normalized": away.lower(),
        "league_normalized": league,
        "kickoff": KICKOFF,
        "event_id": event_id,
    }


def _group(group_id: int, members: list[dict]) -> dict:
    return {
        "group_id": group_id,
        "canonical_match": f"{members[0]['home_team']} vs {members[0]['away_team']}",
        "league": members[0]["league_normalized"],
        "kickoff": KICKOFF,
        "status": "verified",
        "bookmakers": [
            {
                "bookmaker": member["bookmaker"],
                "event_id": member["event_id"],
                "home_team_raw": member["home_team"],
                "away_team_raw": member["away_team"],
                "league_normalized": member["league_normalized"],
            }
            for member in members
        ],
    }


def _cache(matches: list[dict], groups: list[dict]) -> dict:
    return {"matches": matches, "match_groups": groups, "scan_time": KICKOFF}


def test_a_same_fixture_offer_left_out_of_its_group_is_a_strict_miss():
    a = _match("a", "Alpha", "Beta", "1")
    b = _match("b", "Alpha", "Beta", "2")
    c = _match("c", "Alpha", "Beta", "3")
    cache = _cache([a, b, c], [_group(1, [a, b])])

    report = audit(cache)

    assert report["strict_misses"] == 1
    assert report["strict_miss_examples"][0]["bookmaker"] == "c"
    assert report["strict_miss_rate"] == round(1 / 3, 4)
    assert report["duplicate_book_groups"] == []


def test_a_second_listing_from_a_book_already_in_the_group_is_not_a_miss():
    a = _match("a", "Alpha", "Beta", "1")
    b = _match("b", "Alpha", "Beta", "2")
    a2 = _match("a", "Alpha", "Beta", "3")
    cache = _cache([a, b, a2], [_group(1, [a, b])])

    report = audit(cache)

    assert report["strict_misses"] == 0
    assert report["duplicate_listings"] == 1


def test_a_group_that_repeats_a_bookmaker_fails_the_check(tmp_path: Path):
    a = _match("a", "Alpha", "Beta", "1")
    a2 = _match("a", "Alpha", "Beta", "2")
    cache = _cache([a, a2], [_group(1, [a, a2])])
    cache_path = tmp_path / "cache.json"
    cache_path.write_text(json.dumps(cache), encoding="utf-8")

    report = audit(cache)

    assert report["duplicate_book_groups"] == [1]
    assert main(["--cache", str(cache_path), "--check"]) == 1


def test_a_clean_scan_passes_the_check(tmp_path: Path):
    a = _match("a", "Alpha", "Beta", "1")
    b = _match("b", "Alpha", "Beta", "2")
    cache_path = tmp_path / "cache.json"
    cache_path.write_text(json.dumps(_cache([a, b], [_group(1, [a, b])])), encoding="utf-8")

    assert main(["--cache", str(cache_path), "--check"]) == 0


# ─── M10-2: explain every strict miss ─────────────────────────────────────────


class _Result:
    def __init__(self, status: str, reasons: list[str] | None = None):
        self.status = status
        self.reasons = reasons or []


class _Gate:
    def __init__(self, pair=None, group=None):
        self._pair = pair or _Result("verified")
        self._group = group or _Result("verified")

    def evaluate_pair(self, left, right):
        return self._pair

    def evaluate(self, match, group):
        return self._group


class _Match:
    def __init__(self, bookmaker: str):
        self.bookmaker = bookmaker


class _Group:
    def __init__(self, books: list[str]):
        self.matches = [_Match(book) for book in books]


def test_every_strict_miss_can_be_explained_when_the_cap_is_off():
    a = _match("a", "Alpha", "Beta", "1")
    b = _match("b", "Alpha", "Beta", "2")
    c = _match("c", "Alpha", "Beta", "3")
    d = _match("d", "Alpha", "Beta", "4")
    cache = _cache([a, b, c, d], [_group(1, [a, b])])

    assert len(audit(cache, max_examples=None)["strict_miss_examples"]) == 2
    assert len(audit(cache, max_examples=1)["strict_miss_examples"]) == 1
    # The default stays the audit's historical cap.
    assert len(audit(cache)["strict_miss_examples"]) == 2


def test_a_miss_whose_book_is_already_in_the_group_says_so():
    seen = classify_miss(
        _Match("c"), _Match("b"), _Group(["a", "c"]), _Gate(), confidence=0.9, min_confidence=0.8
    )
    assert seen[0] == "book_already_in_group"


def test_a_refused_pair_reports_the_reason_prefixes():
    gate = _Gate(pair=_Result("suggested", ["team_unresolved:null", "league_mismatch:x"]))
    seen = classify_miss(
        _Match("c"), _Match("b"), _Group(["a", "b"]), gate, confidence=0.9, min_confidence=0.8
    )
    assert seen[0] == "pair_refused:league_mismatch,team_unresolved"


def test_a_low_confidence_pair_is_pruned():
    seen = classify_miss(
        _Match("c"), _Match("b"), _Group(["a", "b"]), _Gate(), confidence=0.5, min_confidence=0.8
    )
    assert seen[0] == "pruned_by_confidence"


def test_a_refused_group_reports_the_reason_prefixes():
    gate = _Gate(group=_Result("suggested", ["betradar_mismatch:a"]))
    seen = classify_miss(
        _Match("c"), _Match("b"), _Group(["a", "b"]), gate, confidence=0.95, min_confidence=0.8
    )
    assert seen[0] == "group_refused:betradar_mismatch"


def test_a_miss_that_would_verify_now_is_named_as_such():
    seen = classify_miss(
        _Match("c"), _Match("b"), _Group(["a", "b"]), _Gate(), confidence=0.95, min_confidence=0.8
    )
    assert seen[0] == "would_verify_now"


def _verified_group(book: str, home: str, away: str, event_id: str, league: str = "premijer liga bih") -> dict:
    return {
        "bookmaker": book,
        "home_team": home,
        "away_team": away,
        "league": league.capitalize(),
        "kickoff": KICKOFF,
        "event_id": event_id,
        "sport": "football",
        "deep_link_verified": True,
    }


def test_explain_classifies_a_groupable_miss_and_says_what_it_is_not():
    """A real matcher/gate run on three listings the engine can group (M10-2)."""
    from server.pairing_audit import explain

    a = _verified_group("mdshop", "Sarajevo", "Zeljeznicar", "1")
    b = _verified_group("mbet", "FK Sarajevo", "Zeljeznicar", "2")
    c = _verified_group("betole", "Sarajevo", "Zeljeznicar", "3")
    payload = explain(
        {
            "matches": [a, b, c],
            "match_groups": [
                {
                    "group_id": 0,
                    "bookmakers": [
                        {"bookmaker": "mdshop", "event_id": "1"},
                        {"bookmaker": "mbet", "event_id": "2"},
                    ],
                }
            ],
        }
    )

    assert payload["explained"] == len(payload["rows"])
    assert sum(payload["classes"].values()) == payload["strict_misses"]
    assert "not permission to merge" in payload["note"]
    # Every row names a class and the group it was left out of.
    for row in payload["rows"]:
        assert row["class"]
        assert isinstance(row["group_books"], list)
