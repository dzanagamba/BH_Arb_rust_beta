"""SR12-8: the 50 MB mapping ledger is parsed once per file version.

WHY THIS FILE EXISTS
--------------------
A scan parsed ``config/generated/mapping_evidence.json`` three times (~1.7 s
each on the operator's ledger): the learner's own copy, the matcher the
learner built only to normalize names, and the grouping matcher. Readers now
share one read-only parse per file version, and the learner offers the
ledger it just saved.

WHAT THESE TESTS PROVE
----------------------
* An unchanged file is parsed once; a rewrite is parsed again.
* A scan's learn-then-group sequence parses the file once (the learner's own
  copy) and the grouping matcher reuses the saved ledger.
* A save that another writer replaced is never offered.
* The offered ledger answers ``is_accepted`` (the only thing the gate asks)
  exactly like a fresh load of the file it wrote.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from engine import mapping_evidence
from engine.mapping_evidence import (
    Evidence,
    MappingLedger,
    share_saved,
    shared_ledger,
    team_alias_key,
)
from engine.matcher import MatchMatcher
from models.schemas import Market, MarketType, Match, OddsValue
from server.api import learn_scan_mappings

K = datetime(2026, 11, 7, 18, 0)


def _m(book: str, home: str, away: str, event_id: str) -> Match:
    return Match(
        bookmaker=book,
        home_team=home,
        away_team=away,
        league="Test League",
        kickoff=K,
        event_id=event_id,
        deep_link_verified=True,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[OddsValue(label="1", value=2.0)],
            )
        ],
    )


def _saved_ledger(path) -> MappingLedger:
    ledger = MappingLedger(path)
    ledger.accept(
        "team_alias",
        team_alias_key("Alpha", "Alfa"),
        [Evidence(type="betradar_shared_id", scan="s1", observed_at="2026-11-03T12:00:00")],
    )
    ledger.save()
    return ledger


@pytest.fixture
def parses(monkeypatch):
    """Count real file parses."""
    count = {"n": 0}
    original = MappingLedger.load

    def counting(self):
        count["n"] += 1
        return original(self)

    monkeypatch.setattr(MappingLedger, "load", counting)
    return count


def test_an_unchanged_file_is_parsed_once(tmp_path, parses):
    path = tmp_path / "evidence.json"
    _saved_ledger(path)

    first = shared_ledger(path)
    second = shared_ledger(path)

    assert first is second
    assert parses["n"] == 1


def test_a_rewritten_file_is_parsed_again(tmp_path, parses):
    path = tmp_path / "evidence.json"
    _saved_ledger(path)
    first = shared_ledger(path)

    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["claims"] = {}
    path.write_text(json.dumps(raw) + "\n", encoding="utf-8")
    second = shared_ledger(path)

    assert second is not first
    assert second.claims == {}
    assert parses["n"] == 2


def test_learn_then_group_parses_the_file_once(tmp_path, parses, monkeypatch):
    path = tmp_path / "evidence.json"
    monkeypatch.setattr(mapping_evidence, "DEFAULT_PATH", path)
    matches = [
        _m("mdshop", "Alpha", "Beta United", "1"),
        _m("mbet", "Alpha", "Beta Utd", "2"),
    ]

    report = learn_scan_mappings(matches, "scan-1", str(path))
    matcher = MatchMatcher(evidence_path=path)

    assert report["counts"]["accepted"] >= 1
    assert parses["n"] == 1, "only the learner's own copy is parsed"
    assert matcher._ledger.is_accepted(
        "team_alias", team_alias_key("Beta United", "Beta Utd")
    )


def test_a_save_replaced_by_another_writer_is_not_offered(tmp_path, parses):
    path = tmp_path / "evidence.json"
    ours = _saved_ledger(path)
    theirs = MappingLedger(path)
    theirs.save()  # another writer replaces the file after our save

    assert share_saved(ours) is False
    assert shared_ledger(path).claims == {}, "the reader sees the file on disk"


def test_the_offered_ledger_answers_like_a_fresh_load(tmp_path):
    path = tmp_path / "evidence.json"
    matches = [
        _m("mdshop", "Alpha", "Beta United", "1"),
        _m("mbet", "Alpha", "Beta Utd", "2"),
        _m("mdshop", "Gamma", "Delta FC", "3"),
        _m("wwin", "Gamma", "Delta", "4"),
    ]
    learn_scan_mappings(matches, "scan-1", str(path))
    offered = shared_ledger(path)
    fresh = MappingLedger(path).load()

    assert offered is not fresh
    assert set(offered.claims) == set(fresh.claims)
    for key, claim in fresh.claims.items():
        assert offered.is_accepted(claim.kind, claim.key) == fresh.is_accepted(
            claim.kind, claim.key
        ), key


def test_normalizing_inside_learn_parses_no_ledger(tmp_path, parses):
    from engine.mapping_learner import learn

    ledger = MappingLedger(tmp_path / "evidence.json")
    learn([_m("mdshop", "Alpha", "Beta", "1"), _m("mbet", "Alpha", "Beta", "2")], ledger)

    assert parses["n"] == 0


def test_two_spellings_of_one_path_share_the_parse(tmp_path, parses):
    """The matcher spells the default ledger ``engine/../config/...``."""
    (tmp_path / "engine").mkdir()
    path = tmp_path / "evidence.json"
    ours = _saved_ledger(path)
    assert share_saved(ours) is True

    reader = shared_ledger(tmp_path / "engine" / ".." / "evidence.json")

    assert reader is ours
    assert parses["n"] == 0
