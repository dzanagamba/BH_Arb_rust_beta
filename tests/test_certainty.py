"""CertaintyGate: hard gates for verified same-event claims."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from engine.certainty import CertaintyGate
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue

K = datetime(2026, 9, 25, 18, 0)


def _m(
    bookmaker,
    home,
    away,
    league,
    kickoff=K,
    home_n=None,
    away_n=None,
    tags=None,
    url="",
    event_id="",
    link_ok=True,
    betradar_id="",
):
    m = Match(
        bookmaker=bookmaker,
        home_team=home,
        away_team=away,
        league=league,
        kickoff=kickoff,
        home_team_normalized=home_n or home.lower(),
        away_team_normalized=away_n or away.lower(),
        category_tags=tags or [],
        url=url,
        event_id=event_id,
        betradar_id=betradar_id,
        deep_link_verified=link_ok,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[
                    OddsValue(label="1", value=2.0),
                    OddsValue(label="X", value=3.0),
                    OddsValue(label="2", value=3.0),
                ],
            )
        ],
    )
    return m


def _g(match, league="premier_liga_bih"):
    return MatchGroup(
        canonical_home=match.home_team_normalized,
        canonical_away=match.away_team_normalized,
        league=league,
        kickoff=match.kickoff,
        matches=[match],
    )


def test_verified_when_all_gates_pass():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1", link_ok=True)
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=True)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified"
    assert r.reasons == []
    assert any(e.rule == "league_identity" for e in r.evidence)
    assert any(e.rule == "kickoff" for e in r.evidence)
    assert any(e.rule == "team_identity" for e in r.evidence)


def test_aware_and_naive_kickoffs_compare_equal_in_both_orders():
    gate = CertaintyGate()
    aware = K.replace(tzinfo=timezone(timedelta(hours=2))) + timedelta(hours=2)
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", kickoff=K, event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", kickoff=aware, event_id="2")
    gate.normalize([a, b])

    r_naive_aware = gate.evaluate_pair(a, b)
    assert r_naive_aware.status == "verified"
    assert r_naive_aware.reasons == []

    r_aware_naive = gate.evaluate_pair(b, a)
    assert r_aware_naive.status == "verified"
    assert r_aware_naive.reasons == []


def test_missing_kickoff_is_suggested_with_exact_reason():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", kickoff=None, event_id="2")
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["kickoff_missing"]


def test_verified_kickoff_window_boundary_is_inclusive():
    gate = CertaintyGate()
    a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    at_limit = _m(
        "b",
        "Sarajevo",
        "Zeljeznicar",
        "Premijer Liga BiH",
        kickoff=K + timedelta(minutes=15),
        event_id="2",
    )
    gate.normalize([a, at_limit])
    result = gate.evaluate_pair(a, at_limit)
    assert "kickoff_delta" not in result.reasons

    over_limit = at_limit.model_copy(update={"kickoff": K + timedelta(minutes=15, seconds=1)})
    over_result = gate.evaluate_pair(a, over_limit)
    assert "kickoff_delta" in over_result.reasons


def test_kickoff_delta_over_15_minutes_is_suggested_with_exact_reason():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m(
        "mbet",
        "Sarajevo",
        "Zeljeznicar",
        "Premijer Liga BiH",
        kickoff=K + timedelta(minutes=45),
        event_id="2",
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["kickoff_delta"]


def test_league_mismatch_is_rejected_with_exact_reason():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Engleska - Premier liga", event_id="2")
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "rejected"
    assert r.reasons == ["league_mismatch"]


def test_category_mismatch_is_rejected_with_exact_reason():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", tags=[], event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", tags=["U21"], event_id="2")
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "rejected"
    assert r.reasons == ["category_mismatch"]


def test_home_away_swap_is_provable():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("mbet", "Zeljeznicar", "Sarajevo", "Premijer Liga BiH", event_id="2")
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified"
    assert r.is_swapped is True


def test_link_unverified_blocks_verified():
    gate = CertaintyGate()
    a = _m(
        "mdshop",
        "Sarajevo",
        "Zeljeznicar",
        "BiH - Premier Liga",
        url="https://bookmaker.test/sarajevo-zeljeznicar",
        event_id="",
        link_ok=False,
    )
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=True)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["link_unverified"]


def test_team_unresolved_is_suggested_with_exact_reason():
    gate = CertaintyGate()
    a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("b", "Arsenal", "Chelsea", "Premijer Liga BiH", event_id="2")
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["team_unresolved"]


def test_gate_reason_vocabulary_is_reachable():
    gate = CertaintyGate()

    league_a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    # Both leagues mapped and different: a real contradiction. (An unmapped name
    # with exact teams is settled by the fixture — see the next tests.)
    league_b = _m("b", "Sarajevo", "Zeljeznicar", "Serie A", event_id="2")
    missing_a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    missing_b = _m(
        "b", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", kickoff=None, event_id="2"
    )
    delta_a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    delta_b = _m(
        "b",
        "Sarajevo",
        "Zeljeznicar",
        "Premijer Liga BiH",
        kickoff=K + timedelta(minutes=45),
        event_id="2",
    )
    category_a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    category_b = _m(
        "b", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", tags=["U21"], event_id="2"
    )
    team_a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    team_b = _m("b", "Arsenal", "Chelsea", "Premijer Liga BiH", event_id="2")
    link_a = _m(
        "a",
        "Sarajevo",
        "Zeljeznicar",
        "BiH - Premier Liga",
        url="https://bookmaker.test/match",
        link_ok=False,
    )
    link_b = _m("b", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2")
    no_link_a = _m(
        "a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", link_ok=False
    )
    no_link_b = _m("b", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", link_ok=False)
    # A shared provider id proves the event, but names that tie both ways cannot
    # decide which side is home. The gate must emit `orientation_unresolved`.
    orientation_a = _m("a", "Aa", "Bb", "League", betradar_id="111")
    orientation_b = _m("b", "Cc", "Dd", "League", betradar_id="111")
    # Sport identity is checked before every other proof and returns an explicit
    # rejected result, so it is in the vocabulary even though it is not a member
    # of HARD_REJECT_REASONS.
    sport_a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    sport_b = _m("b", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2")
    sport_b.sport = "basketball"

    results = []
    for left, right in (
        (league_a, league_b),
        (missing_a, missing_b),
        (delta_a, delta_b),
        (category_a, category_b),
        (team_a, team_b),
        (link_a, link_b),
        (no_link_a, no_link_b),
        (orientation_a, orientation_b),
        (sport_a, sport_b),
    ):
        gate.normalize([left, right])
        results.append(gate.evaluate_pair(left, right))

    observed = {reason for result in results for reason in result.reasons}
    assert observed == {
        "league_mismatch",
        "kickoff_missing",
        "kickoff_delta",
        "category_mismatch",
        "team_unresolved",
        "link_unverified",
        "no_event_link",
        "orientation_unresolved",
        "sport_mismatch",
    }


def test_missing_event_link_is_reported_separately():
    gate = CertaintyGate()
    a = _m("a", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", link_ok=False)
    b = _m("b", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["no_event_link"]


def test_explicit_equivalence_allows_different_leagues():
    gate = CertaintyGate(league_equivalences={("europa_league", "conference_league")})
    a = _m("mdshop", "Midtjylland", "Rijeka", "Liga Evrope", event_id="1")
    b = _m("mbet", "Midtjylland", "Rijeka", "Liga Konferencija", event_id="2")
    a.league_normalized, b.league_normalized = "europa_league", "conference_league"
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert "league_mismatch" not in r.reasons


def test_fuzzy_normalizer_result_requires_raw_allowlist():
    a = _m("a", "Sarajevo", "Thun", "Liga Evrope", event_id="1")
    b = _m("b", "Sarjevo", "Thun", "Liga Evrope", event_id="2")
    a.home_team_normalized = a.away_team_normalized = ""
    b.home_team_normalized = b.away_team_normalized = ""

    gate = CertaintyGate()
    gate.normalize([a, b])
    assert a.home_team_normalized == b.home_team_normalized
    without_allowlist = gate.evaluate_pair(a, b)
    assert without_allowlist.status == "suggested"
    assert without_allowlist.reasons == ["team_unresolved"]

    allowed_gate = CertaintyGate(alias_allowlist={"sarjevo|sarajevo"})
    with_allowlist = allowed_gate.evaluate_pair(a, b)
    assert with_allowlist.status == "verified"
    team_evidence = next(e for e in with_allowlist.evidence if e.rule == "team_identity")
    assert team_evidence.source == "allowlist"
    assert team_evidence.reason == "allowlisted_alias"


def test_allowlisted_alias_is_accepted_but_unlisted_fuzzy_is_not():
    # "lech p" is a reviewed alias of "lech poznan" (written as "lech p|lech poznan")
    gate = CertaintyGate(alias_allowlist={"lech p|lech poznan"})
    a = _m("mdshop", "Lech Poznan", "Thun", "Liga Evrope", event_id="1")
    b = _m("mbet", "Lech P.", "Thun", "Liga Evrope", event_id="2")
    gate.normalize([a, b])
    b.home_team_normalized = "lech p"  # force the alias form (normalizer may have stripped it)
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified"
    assert any(e.rule == "team_identity" and e.source == "allowlist" for e in r.evidence)

    # A genuine misspelling, not an abbreviation: no allowlist, no merge.
    typo = _m("mbet", "Lech Pznan", "Thun", "Liga Evrope", event_id="3")
    gate2 = CertaintyGate()  # no allowlist
    gate2.normalize([a, typo])
    typo.home_team_normalized = "lech pznan"
    r2 = gate2.evaluate_pair(a, typo)
    assert r2.status == "suggested"
    assert r2.reasons == ["team_unresolved"]


def test_group_canonical_fuzzy_name_requires_allowlist():
    gate = CertaintyGate()
    a = _m("a", "Sarajevo", "Thun", "Liga Evrope", event_id="1")
    b = _m("b", "Sarajevo", "Thun", "Liga Evrope", event_id="2")
    a.home_team_normalized = a.away_team_normalized = ""
    b.home_team_normalized = b.away_team_normalized = ""
    gate.normalize([a, b])
    group = _g(a, league=a.league_normalized)
    group.canonical_home = "Sarjevo"

    without_allowlist = gate.evaluate(b, group)
    assert without_allowlist.status == "suggested"
    assert without_allowlist.reasons == ["team_unresolved"]

    allowed_gate = CertaintyGate(alias_allowlist={"sarjevo|sarajevo"})
    with_allowlist = allowed_gate.evaluate(b, group)
    assert with_allowlist.status == "verified"
    assert with_allowlist.is_swapped is False


def test_allowlisted_alias_passes_pair_and_group_evaluation():
    gate = CertaintyGate(alias_allowlist={"lech p|lech poznan"})
    a = _m("mdshop", "Lech Poznan", "Thun", "Liga Evrope", event_id="1")
    b = _m("mbet", "Lech P.", "Thun", "Liga Evrope", event_id="2")
    gate.normalize([a, b])
    b.home_team_normalized = "lech p"
    group = _g(a, league=a.league_normalized)

    pair_result = gate.evaluate_pair(b, a)
    group_result = gate.evaluate(b, group)
    assert pair_result.status == "verified"
    assert group_result.status == "verified"
    assert group_result.is_swapped is False


def test_allowlisted_alias_swap_requires_both_team_pairs():
    gate = CertaintyGate(alias_allowlist={"alpha united|alpha"})
    a = _m(
        "a",
        "Alpha United",
        "Bravo United",
        "League",
        home_n="alpha united",
        away_n="bravo united",
        event_id="1",
    )
    b = _m(
        "b",
        "Bravo United",
        "Alpha",
        "League",
        home_n="bravo united",
        away_n="alpha",
        event_id="2",
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified"
    assert r.is_swapped is True


def test_exact_swap_is_rule_evidence_even_when_alias_allowlist_contains_teams():
    gate = CertaintyGate(alias_allowlist={"alpha|alpha beta"})
    a = _m(
        "a",
        "Alpha",
        "Alpha Beta",
        "League",
        home_n="alpha",
        away_n="alpha beta",
        event_id="1",
    )
    b = _m(
        "b",
        "Alpha Beta",
        "Alpha",
        "League",
        home_n="alpha beta",
        away_n="alpha",
        event_id="2",
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified"
    team_evidence = next(e for e in r.evidence if e.rule == "team_identity")
    assert team_evidence.source == "rule"
    assert team_evidence.reason == "swapped"


def test_consistent_alias_swap_flag_survives_other_failed_gates():
    gate = CertaintyGate(alias_allowlist={"alpha united|alpha"})
    a = _m(
        "a",
        "Alpha United",
        "Bravo United",
        "League A",
        home_n="alpha united",
        away_n="bravo united",
        event_id="1",
    )
    b = _m(
        "b",
        "Bravo United",
        "Alpha",
        "League B",
        home_n="bravo united",
        away_n="alpha",
        event_id="2",
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "rejected"
    assert r.is_swapped is True


def test_allowlisted_alias_does_not_bypass_hard_gates():
    gate = CertaintyGate(alias_allowlist={"alpha united|alpha"})
    a = _m(
        "a",
        "Alpha United",
        "Bravo United",
        "League A",
        home_n="alpha united",
        away_n="bravo united",
        event_id="1",
    )
    b = _m(
        "b",
        "Alpha",
        "Bravo United",
        "League B",
        home_n="alpha",
        away_n="bravo united",
        event_id="2",
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "rejected"
    assert not any(
        evidence.rule == "team_identity" and evidence.source == "allowlist"
        for evidence in r.evidence
    )


def test_allowlist_lookup_is_invalidated_when_the_set_changes():
    """The index must follow in-place additions, as the matcher does them."""
    allowlist = {"unrelated one|unrelated two"}
    gate = CertaintyGate(alias_allowlist=allowlist)
    assert gate.alias_allowlist is allowlist
    assert gate._is_allowlisted("Alpha United", "Alpha") is False

    allowlist.add("alpha united|alpha")

    assert gate._is_allowlisted("Alpha United", "Alpha") is True


def test_allowlist_evidence_records_only_the_proving_entry():
    """F1/P0-1: the record names the entry that proved the pair, not the allowlist.

    A real scan persisted the entire 3,000-entry allowlist inside every
    allowlist-sourced evidence record. The decision was right; the payload was
    not. The record must stay non-empty and exact.
    """
    proving = {"alpha united|alpha", "bravo city|bravo"}
    unrelated = {f"unrelated {i}|other {i}" for i in range(2_000)}
    gate = CertaintyGate(alias_allowlist=proving | unrelated)
    a = _m(
        "a",
        "Alpha United",
        "Bravo City",
        "League",
        home_n="alpha united",
        away_n="bravo city",
        event_id="1",
    )
    b = _m(
        "b",
        "Alpha",
        "Bravo",
        "League",
        home_n="alpha",
        away_n="bravo",
        event_id="2",
    )
    gate.normalize([a, b])

    result = gate.evaluate_pair(a, b)

    assert result.status == "verified"
    team = next(e for e in result.evidence if e.rule == "team_identity")
    assert team.source == "allowlist"
    assert set(team.allowlist_entries) == proving
    assert len(team.allowlist_entries) == 2
    assert len(team.allowlist_entries) < len(gate.alias_allowlist)


def test_evaluate_against_group_uses_group_as_canonical():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2")
    gate.normalize([a, b])
    g = _g(a)
    r = gate.evaluate(b, g)
    assert r.status == "verified"
    # An unmapped league name on the candidate is settled by the fixture itself
    # when both teams match exactly, and the acceptance is recorded as evidence.
    c = _m("wwin", "Sarajevo", "Zeljeznicar", "Liga totally unknown", event_id="3")
    gate.normalize([c])
    r2 = gate.evaluate(c, g)
    assert r2.status == "verified"
    assert any(e.reason == "league_unmapped_teams_exact" for e in r2.evidence)
    # ...but not when a team spelling differs: then the league is a hard reject.
    d = _m("wwin", "Sarajevo", "Zeljo", "Liga totally unknown", event_id="4")
    gate.normalize([d])
    r3 = gate.evaluate(d, g)
    assert r3.status == "rejected"
    assert "league_mismatch" in r3.reasons


def test_evaluate_uses_group_canonical_league_not_the_anchor_spelling():
    gate = CertaintyGate(alias_allowlist={"rb leipzig|leipzig"})
    anchor = _m("betole", "RB Leipzig", "Augsburg", "Germany, Bundesliga", event_id="1")
    peer = _m("mdshop", "RB Leipzig", "Augsburg", "Bundesliga", event_id="2")
    candidate = _m("premier_kladionica", "Leipzig", "Augsburg", "Bundesliga", event_id="3")
    gate.normalize([anchor, peer, candidate])
    # Pin the spellings this test is about; the real mapping file may add more.
    # Production canonical ids use underscores, as the matcher builds them.
    anchor.home_team_normalized = "rb_leipzig"
    peer.home_team_normalized = "rb_leipzig"
    candidate.home_team_normalized = "rb_leipzig"
    anchor.league_normalized = "germany, bundesliga"
    peer.league_normalized = "bundesliga"
    candidate.league_normalized = "bundesliga"
    group = MatchGroup(
        canonical_home="rb_leipzig",
        canonical_away="augsburg",
        league="bundesliga",
        kickoff=K,
        matches=[anchor, peer],
    )

    result = gate.evaluate(candidate, group)

    assert result.status == "verified", result.reasons
    assert "league_mismatch" not in result.reasons
    assert "team_unresolved" not in result.reasons
    assert any(item.reason == "group_canonical_league" for item in result.evidence)
    assert any(item.reason == "group_canonical_teams" for item in result.evidence)


def test_a_club_designator_alone_is_not_an_identity_difference():
    gate = CertaintyGate()
    assert gate._team_pair_details("FC Liefering", "liefering", "Liefering", "liefering") == (
        True,
        "designator",
    )
    assert gate._team_pair_details("SV Austria Salzburg", "austria salzburg", "Austria Salzburg", "austria salzburg") == (
        True,
        "designator",
    )
    # Words that belong to a club's name are not designators.
    assert gate._team_pair_details("Atletico Madrid", "madrid", "Madrid", "madrid") == (False, "")


def test_token_abbreviations_are_not_different_clubs():
    gate = CertaintyGate()
    assert gate._team_pair_details(
        "Man Utd", "man_utd", "Manchester Utd", "manchester_utd"
    ) == (True, "abbreviation")
    assert gate._team_pair_details(
        "Dynamo D", "dynamo_d", "Dynamo Dresden", "dynamo_dresden"
    ) == (True, "abbreviation")
    assert gate._team_pair_details(
        "Qingdao H", "qingdao_h", "Qingdao Hainiu", "qingdao_hainiu"
    ) == (True, "abbreviation")
    assert gate._team_pair_details(
        "Cambridge United", "cambridge_united", "Cambridge Utd", "cambridge_utd"
    ) == (True, "abbreviation")
    assert gate._team_pair_details(
        "St Mirren", "st_mirren", "Saint Mirren", "saint_mirren"
    ) == (True, "abbreviation")
    assert gate._raw_team_key("Wingate&Finchley") == gate._raw_team_key("Wingate & Finchley")
    assert gate._team_pair_details(
        "Shimizu S-Pulse",
        "shimizu s-pulse",
        "Shimizu S Pulse",
        "shimizu s pulse",
    ) == (True, "")
    # A shared first token is not enough: the differing token must abbreviate.
    assert gate._team_pair_details(
        "Manchester Utd", "manchester_utd", "Manchester City", "manchester_city"
    ) == (False, "")
    # A one-sided qualifier is a different rule: the extra token is not a
    # generic club word, so this pair is accepted by the qualifier path.
    assert gate._team_pair_details(
        "Central Coast (W)",
        "central_coast_w",
        "Central Coast Mariners (W)",
        "central_coast_mariners_w",
    ) == (True, "qualifier")


def test_a_one_sided_qualifier_is_accepted_only_when_it_is_not_a_club_word():
    gate = CertaintyGate()
    assert gate._team_pair_details(
        "Werder", "werder", "Werder Bremen", "werder_bremen"
    ) == (True, "qualifier")
    assert gate._team_pair_details(
        "Bayern", "bayern", "Bayern Munich", "bayern_munich"
    ) == (True, "qualifier")
    assert gate._team_pair_details(
        "Central Coast (W)",
        "central_coast_w",
        "Central Coast Mariners (W)",
        "central_coast_mariners_w",
    ) == (True, "qualifier")
    assert gate._team_pair_details(
        "Slatina CSM", "slatina_csm", "CSM Slatina", "csm_slatina"
    ) == (True, "qualifier")
    # Ambiguous club words keep the pair unresolved.
    assert gate._team_pair_details(
        "Manchester", "manchester", "Manchester City", "manchester_city"
    ) == (False, "")
    assert gate._team_pair_details(
        "Milan", "milan", "Inter Milan", "inter_milan"
    ) == (False, "")
    assert gate._team_pair_details(
        "Madrid", "madrid", "Real Madrid", "real_madrid"
    ) == (False, "")
    assert gate._team_pair_details(
        "Atletico Madrid", "atletico_madrid", "Madrid", "madrid"
    ) == (False, "")
    assert gate._team_pair_details(
        "Sporting", "sporting", "Sporting CP", "sporting_cp"
    ) == (False, "")


def test_group_member_proves_a_team_the_anchor_cannot():
    gate = CertaintyGate()
    anchor = _m("betole", "Liefering", "A. Salzburg", "Austria, 2. Liga", event_id="1")
    peer = _m("mdshop", "Liefering", "Austria Salzburg", "Austrian 2. Liga", event_id="2")
    candidate = _m("maxbet", "FC Liefering", "SV Austria Salzburg", "Austrian 2. Liga", event_id="3")
    gate.normalize([anchor, peer, candidate])
    anchor.home_team_normalized = "liefering"
    anchor.away_team_normalized = "a salzburg"
    peer.home_team_normalized = "liefering"
    peer.away_team_normalized = "austria salzburg"
    candidate.home_team_normalized = "liefering"
    candidate.away_team_normalized = "austria salzburg"
    anchor.league_normalized = "austria, 2. liga"
    peer.league_normalized = "austrian_2_liga"
    candidate.league_normalized = "austrian_2_liga"
    group = MatchGroup(
        canonical_home="liefering",
        canonical_away="austria salzburg",
        league="austrian_2_liga",
        kickoff=K,
        matches=[anchor, peer],
    )

    result = gate.evaluate(candidate, group)

    assert result.status == "verified", result.reasons


def test_group_canonical_league_does_not_clear_a_real_league_conflict():
    gate = CertaintyGate(alias_allowlist={"rb leipzig|leipzig"})
    anchor = _m("betole", "RB Leipzig", "Augsburg", "Germany, Bundesliga", event_id="1")
    candidate = _m("premier_kladionica", "Leipzig", "Augsburg", "Championship", event_id="2")
    gate.normalize([anchor, candidate])
    anchor.league_normalized = "germany, bundesliga"
    candidate.league_normalized = "championship"
    group = MatchGroup(
        canonical_home="rb_leipzig",
        canonical_away="augsburg",
        league="bundesliga",
        kickoff=K,
        matches=[anchor],
    )

    result = gate.evaluate(candidate, group)

    assert result.status == "rejected"
    assert "league_mismatch" in result.reasons


def test_evaluate_records_group_league_mismatch_with_soft_pair_failure():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    # Admiralbet, not mbet: this test is about a soft failure that the group's
    # own league then turns into a hard reject, and only a book that declares a
    # per-event route still fails softly on an unproven link.
    b = _m(
        "admiralbet",
        "Sarajevo",
        "Zeljeznicar",
        "Premijer Liga BiH",
        url="https://bookmaker.test/match",
        link_ok=False,
    )
    gate.normalize([a, b])
    group = _g(a)
    group.league = "serie_a"  # a mapped league that contradicts both matches
    r = gate.evaluate(b, group)
    assert r.status == "rejected"
    assert r.reasons == ["link_unverified", "league_mismatch"]


def test_evaluate_checks_group_canonical_team_fields():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2")
    gate.normalize([a, b])
    group = _g(a)
    group.canonical_home = "different_home"
    group.canonical_away = "different_away"
    r = gate.evaluate(b, group)
    assert r.status == "suggested"
    assert r.reasons == ["team_unresolved"]


def test_evaluate_checks_group_kickoff():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1")
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2")
    gate.normalize([a, b])
    group = _g(a)
    group.kickoff = K + timedelta(minutes=45)
    r = gate.evaluate(b, group)
    assert r.status == "suggested"
    assert r.reasons == ["kickoff_delta"]


def test_evaluate_swap_flag_uses_group_canonical_orientation():
    gate = CertaintyGate()
    a = _m("a", "Alpha", "Bravo", "BiH - Premier Liga", event_id="1")
    b = _m("b", "Bravo", "Alpha", "BiH - Premier Liga", event_id="2")
    gate.normalize([a, b])
    group = _g(a, league=a.league_normalized)
    group.canonical_home = a.away_team_normalized
    group.canonical_away = a.home_team_normalized

    pair_result = gate.evaluate_pair(b, a)
    group_result = gate.evaluate(b, group)
    assert pair_result.is_swapped is True
    assert group_result.status == "verified"
    assert group_result.is_swapped is False


def test_fuzzy_swap_flag_requires_both_teams_to_line_up():
    gate = CertaintyGate(alias_allowlist={"alpha united|alpha"})
    a = _m(
        "a",
        "Alpha United",
        "Bravo United",
        "League",
        home_n="alpha united",
        away_n="bravo united",
        event_id="1",
    )
    b = _m(
        "b",
        "Gamma United",
        "Alpha",
        "League",
        home_n="gamma united",
        away_n="alpha",
        event_id="2",
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.is_swapped is False
    assert r.reasons == ["team_unresolved"]


# ---------------------------------------------------------------------------
# The link gate and `config/bookmaker_deeplinks.json`
#
# The design spec's clarified link policy: a book with a per-event URL that has
# not been verified is `link_unverified`; a book that genuinely offers no
# per-event URL must SAY SO with `supports_event_id: false` and is accepted with
# a `no_event_link` evidence note. A book that has said nothing is not accepted:
# silence is not a declaration.
# ---------------------------------------------------------------------------


def _boom(*args: object, **kwargs: object) -> None:
    raise OSError("config unreadable")


def _deeplink_config() -> dict:
    return json.loads(Path("config/bookmaker_deeplinks.json").read_text(encoding="utf-8"))


def test_a_book_that_declares_no_per_event_route_is_accepted():
    gate = CertaintyGate()
    a = _m("mbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1", link_ok=False)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified", (
        "two books that both declare `supports_event_id: false` leave no link to "
        f"prove, which is the spec's accepted case; reasons were {r.reasons}"
    )
    assert r.reasons == []


def test_a_declared_no_link_book_is_accepted_even_with_a_url_and_an_event_id():
    """The state every scraped match is actually in: a feed id and a fallback URL.

    This is the shape the defect hid behind. ``wwin`` publishes a Betradar event
    id and a site URL, neither of which is a per-event route, and its own
    declaration says so. A gate that reads "there is an id" as "there is an
    unproven link" cannot tell a route from a feed id, so it refuses every book
    in the configuration except the three that declare a route.
    """
    gate = CertaintyGate()
    a = _m(
        "mbet",
        "Sarajevo",
        "Zeljeznicar",
        "BiH - Premier Liga",
        url="https://www.mbet.ba/",
        event_id="918273",
        link_ok=False,
    )
    b = _m(
        "wwin",
        "Sarajevo",
        "Zeljeznicar",
        "Premijer Liga BiH",
        url="https://wwin.ba/kladjenje/",
        event_id="4620444",
        link_ok=False,
    )
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified", f"reasons were {r.reasons}"
    assert r.reasons == []


def test_the_accepted_no_link_note_is_a_well_formed_evidence_record():
    """`verified` includes links, so the record that a link is absent is evidence.

    Not a reason and not a comment: a `MatchEvidence` row on the result, one per
    side, naming the deliberate absence.
    """
    gate = CertaintyGate()
    a = _m("mbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1", link_ok=False)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    notes = [e for e in r.evidence if e.reason == "no_event_link"]
    assert len(notes) == 2
    for note in notes:
        assert note.rule == "link_evidence"
        assert note.source == "rule"
        assert note.confidence == 1.0, (
            "a declared absence is as certain as a proven link; 0.0 would read as "
            "an unproven claim in the evidence trail"
        )


def test_a_book_that_declares_a_route_still_needs_it_proven():
    gate = CertaintyGate()
    a = _m(
        "mdshop",
        "Sarajevo",
        "Zeljeznicar",
        "BiH - Premier Liga",
        url="https://www.mdshop.ba/sport-prematch?sport=Fudbal&event=1",
        event_id="1",
        link_ok=False,
    )
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["link_unverified"]


def test_a_declared_route_book_with_no_captured_url_is_link_unverified():
    """An empty URL is a capture gap for a book that has a route, not an absence.

    Reporting it as `no_event_link` would claim the book has no per-event page,
    which its own declaration contradicts, and it would tell the next engineer
    that emptying the URL is a way to unblock a group. It is not.
    """
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", link_ok=False)
    b = _m("admiralbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["link_unverified"]


def test_a_book_with_no_declaration_fails_safe():
    """No declaration is silence, and silence is not proof of absence."""
    gate = CertaintyGate()
    a = _m("nosuchbook", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", link_ok=False)
    b = _m("alsonotabook", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["no_event_link"]
    notes = [e for e in r.evidence if e.reason == "no_event_link"]
    assert notes and all(note.confidence == 0.0 for note in notes), (
        "an undeclared book is the blocking case, so its evidence must not claim "
        "the same certainty as a declared absence"
    )


def test_an_undeclared_book_with_a_url_is_link_unverified_not_accepted():
    gate = CertaintyGate()
    a = _m(
        "nosuchbook",
        "Sarajevo",
        "Zeljeznicar",
        "BiH - Premier Liga",
        url="https://nosuchbook.test/match",
        link_ok=False,
    )
    b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["link_unverified"]


def test_a_malformed_declaration_does_not_grant_trust(monkeypatch):
    """Only an explicit boolean ``false`` is a declaration of absence.

    A missing key, a string, or a null must all fail safe. A typo in the JSON
    must never be able to grant a book the trust that ``false`` grants.
    """
    from engine import deeplinks

    monkeypatch.setattr(
        deeplinks,
        "_deeplink_cache",
        {
            "missingkey": {"template": "https://example.test/"},
            "stringy": {"supports_event_id": "false", "template": "https://x.test/"},
            "nulled": {"supports_event_id": None, "template": "https://x.test/"},
            "declared": {"supports_event_id": False, "template": "https://x.test/"},
        },
    )
    gate = CertaintyGate()
    for bookmaker, blocks in (
        ("missingkey", True),
        ("stringy", True),
        ("nulled", True),
        ("declared", False),
    ):
        a = _m(bookmaker, "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", link_ok=False)
        # The partner is one of the declared-false books, so it contributes no
        # reason of its own and every reason below comes from the book under test.
        b = _m("declared", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2",
               link_ok=False)
        gate.normalize([a, b])
        r = gate.evaluate_pair(a, b)
        if blocks:
            assert r.status == "suggested", bookmaker
            assert r.reasons == ["no_event_link"], f"{bookmaker}: {r.reasons}"
        else:
            assert r.status == "verified", f"{bookmaker} declares false: {r.reasons}"


def test_an_unreadable_deep_link_config_fails_safe(monkeypatch):
    """An unreadable config is the worst case: it must refuse, not accept."""
    from engine import deeplinks

    monkeypatch.setattr(deeplinks, "_deeplink_cache", None)
    monkeypatch.setattr(deeplinks, "open", _boom, raising=False)
    assert deeplinks._load_deeplink_config() == {}
    gate = CertaintyGate()
    a = _m("mbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", link_ok=False)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", link_ok=False)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "suggested"
    assert r.reasons == ["no_event_link"]


@pytest.mark.real_deeplinks
def test_every_declared_route_book_blocks_and_every_other_book_is_accepted():
    """Driven from the JSON, so flipping a declaration is a reviewed diff.

    This is what the six ``supports_event_id: false`` books are worth: nothing
    blocks them, so a group of them verifies on identity alone. It is
    deliberately parameterised over the config rather than pinned to a literal
    list, so an operator who flips a declaration has to see this fail.
    """
    raw = _deeplink_config()
    declared = {book for book, cfg in raw.items() if cfg.get("supports_event_id") is True}
    assert declared == {"mozzartbet", "maxbet", "formula"}, (
        "the declared-route set changed; the spec's inert-route claim and the "
        "README headline both name these books, so revisit them before trusting "
        "this test"
    )
    gate = CertaintyGate()
    for bookmaker in raw:
        a = _m(bookmaker, "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1",
              link_ok=False)
        b = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2",
               link_ok=False)
        gate.normalize([a, b])
        r = gate.evaluate_pair(a, b)
        if bookmaker in declared and raw[bookmaker].get("route_pattern_verified") is not True:
            assert r.reasons == ["link_unverified"], f"{bookmaker}: {r.reasons}"
        else:
            assert r.reasons == [], f"{bookmaker}: {r.reasons}"


def test_a_verified_link_still_wins_over_the_declaration():
    """`deep_link_verified` is the browser check; nothing may pre-empt it."""
    gate = CertaintyGate()
    a = _m("mbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1", link_ok=True)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=True)
    gate.normalize([a, b])
    r = gate.evaluate_pair(a, b)
    assert r.status == "verified"
    assert [e.reason for e in r.evidence if e.rule == "link_evidence"] == [
        "verified_link",
        "verified_link",
    ]


@pytest.mark.parametrize("bookmaker", ["mbet", "wwin", "sportplus", "betole"])
def test_evaluating_against_a_group_accepts_a_declared_no_link_book(bookmaker):
    """The path the matcher actually uses, not only `evaluate_pair`."""
    gate = CertaintyGate()
    anchor = _m("mbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1",
                link_ok=False)
    other = _m(bookmaker, "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2",
               link_ok=False)
    gate.normalize([anchor, other])
    group = _g(anchor, league=anchor.league_normalized)
    r = gate.evaluate(other, group)
    assert r.status == "verified", f"{bookmaker}: {r.reasons}"
    assert r.reasons == []


def test_same_betradar_id_verifies_despite_different_names():
    gate = CertaintyGate()
    a = _m(
        "mdshop", "Man. City", "Arsenal", "England 1",
        event_id="1", betradar_id="111", link_ok=True,
    )
    b = _m(
        "wwin", "Manchester City FC", "Arsenal London", "Premier League",
        event_id="2", betradar_id="111", link_ok=True,
    )
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "verified", result.reasons
    team = next(e for e in result.evidence if e.rule == "team_identity")
    assert team.reason == "betradar_id"
    league = next(e for e in result.evidence if e.rule == "league_identity")
    assert league.reason == "betradar_id"


def test_same_betradar_id_overrides_a_disagreeing_kickoff():
    """A provider id is per event; measured feeds differed by up to 5h40."""
    gate = CertaintyGate()
    a = _m("mdshop", "Man. City", "Arsenal", "England 1", betradar_id="111")
    b = _m(
        "wwin", "Manchester City FC", "Arsenal London", "Premier League",
        kickoff=K + timedelta(minutes=60), betradar_id="111",
    )
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "verified"
    assert "kickoff_delta" not in result.reasons
    kickoff = next(item for item in result.evidence if item.rule == "kickoff")
    assert kickoff.kickoff_delta_minutes == 60


def test_same_betradar_id_without_an_orientation_is_not_verified():
    """The id says same event, but names that tie both ways cannot orient it."""
    gate = CertaintyGate()
    a = _m("mdshop", "Aa", "Bb", "League", betradar_id="111")
    b = _m("wwin", "Cc", "Dd", "League", betradar_id="111")
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status != "verified"
    assert "orientation_unresolved" in result.reasons


def test_different_betradar_ids_reject():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", betradar_id="111")
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", betradar_id="222")
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "rejected"
    assert "betradar_mismatch" in result.reasons


def test_same_betradar_id_detects_swapped_orientation():
    gate = CertaintyGate()
    a = _m("mdshop", "Manchester City", "Arsenal", "England 1", betradar_id="111")
    b = _m(
        "wwin", "Arsenal London", "Manchester City FC", "Premier League",
        betradar_id="111",
    )
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "verified", result.reasons
    assert result.is_swapped is True


def test_same_betradar_id_refuses_an_orientation_only_noise_can_decide():
    """M8-2: a name comparison that is merely closer must not flip 1 and 2.

    The 2026-11-12 scan merged wwin's correctly oriented `Montevideo City - RC
    Montevideo` into an anchor spelled with aliases (`Torque - Racing Club`) and
    swapped it, because "swapped" won the fuzzy sum 48.1 to 38.1. wwin's one
    team normalizes to the bare city key, so that comparison says nothing.
    """
    gate = CertaintyGate()
    aliased_anchor = _m("maxbet", "Torque", "Racing Club", "Uruguay 1", betradar_id="111")
    wwin = _m("wwin", "Montevideo City", "RC Montevideo", "Uruguay 1", betradar_id="111")
    wwin.home_team_normalized = "montevideo city"
    wwin.away_team_normalized = "montevideo"  # what the normalizer really produces
    gate.normalize([aliased_anchor, wwin])

    result = gate.evaluate_pair(aliased_anchor, wwin)

    assert result.status != "verified"
    assert "orientation_unresolved" in result.reasons
    assert result.is_swapped is False, "a refused pair is never also flipped"


def test_same_betradar_id_swaps_a_decisive_reversal():
    gate = CertaintyGate()
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH Premier Liga", betradar_id="111")
    b = _m("wwin", "FK Zeljeznicar", "Sarajevo", "Premijer Liga", betradar_id="111")
    gate.normalize([a, b])

    result = gate.evaluate_pair(a, b)

    assert result.status == "verified", result.reasons
    assert result.is_swapped is True


def test_same_betradar_id_lets_ledger_aliases_settle_the_orientation(tmp_path):
    """Ledger proof orients a pair whose spellings share nothing (M8-2)."""
    from engine.mapping_evidence import Evidence, MappingLedger, team_alias_key

    ledger = MappingLedger(tmp_path / "evidence.json")
    proof = [Evidence(type="betradar_shared_id", scan="s1", books=("mdshop", "wwin"))]
    for left, right in (("Alpha", "Delta"), ("Bravo", "Charlie")):
        ledger.accept("team_alias", team_alias_key(left, right), proof, "same Betradar id")

    gate = CertaintyGate(evidence=ledger)
    a = _m("mdshop", "Alpha", "Bravo", "League", betradar_id="111")
    b = _m("wwin", "Charlie", "Delta", "League", betradar_id="111")
    gate.normalize([a, b])

    result = gate.evaluate_pair(a, b)

    assert result.status == "verified", result.reasons
    assert result.is_swapped is True, "the ledger proves the reversed orientation"


def test_one_sided_betradar_id_changes_nothing():
    gate = CertaintyGate()
    a = _m("mdshop", "Manchester City", "Arsenal", "England 1", betradar_id="111")
    b = _m("wwin", "Arsenal London", "Manchester City FC", "Premier League")
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status != "verified"
    assert "team_unresolved" in result.reasons


def test_ledger_alias_verifies_without_the_legacy_allowlist(tmp_path):
    from engine.mapping_evidence import Evidence, MappingLedger, team_alias_key

    ledger = MappingLedger(tmp_path / "evidence.json")
    key = team_alias_key("Man. Utd", "Manchester United")
    ledger.accept(
        "team_alias",
        key,
        [Evidence(type="betradar_shared_id", scan="s1", books=("mdshop", "wwin"))],
        "same Betradar id",
    )
    gate = CertaintyGate(evidence=ledger)
    a = _m("mdshop", "Como", "Manchester United", "England 1", event_id="1")
    b = _m("wwin", "Como", "Man. Utd", "England 1", event_id="2")
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "verified", result.reasons
    team = next(e for e in result.evidence if e.rule == "team_identity")
    assert team.source == "ledger"
    assert team.reason == "ledger_alias"
    assert key in team.evidence_keys


def test_ledger_league_equivalence_verifies(tmp_path):
    from engine.mapping_evidence import Evidence, MappingLedger, league_equivalence_key

    ledger = MappingLedger(tmp_path / "evidence.json")
    key = league_equivalence_key("premier_league", "championship")
    ledger.accept(
        "league_equivalence",
        key,
        [Evidence(type="exact_shared_fixture", scan="s1", books=("mdshop", "wwin"))],
        "shared fixture",
    )
    gate = CertaintyGate(evidence=ledger)
    a = _m("mdshop", "Sarajevo", "Zeljeznicar", "England 1", event_id="1")
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Championship", event_id="2")
    gate.normalize([a, b])
    assert gate.evaluate_pair(a, b).status == "verified"


def test_a_ledger_claim_does_not_leak_to_another_pair(tmp_path):
    from engine.mapping_evidence import Evidence, MappingLedger, team_alias_key

    ledger = MappingLedger(tmp_path / "evidence.json")
    ledger.accept(
        "team_alias",
        team_alias_key("Man. Utd", "Manchester United"),
        [Evidence(type="betradar_shared_id", scan="s1")],
    )
    gate = CertaintyGate(evidence=ledger)
    a = _m("mdshop", "Como", "Manchester United", "England 1", event_id="1")
    b = _m("wwin", "Como", "Man. City", "England 1", event_id="2")
    gate.normalize([a, b])
    assert "team_unresolved" in gate.evaluate_pair(a, b).reasons


def test_a_dated_route_pattern_proof_settles_the_link():
    gate = CertaintyGate()
    a = _m("maxbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="1", link_ok=False)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "verified", result.reasons
    links = [e for e in result.evidence if e.rule == "link_evidence"]
    assert any(e.reason == "route_pattern_verified" for e in links)


def test_a_route_pattern_without_an_event_id_still_blocks():
    gate = CertaintyGate()
    a = _m("maxbet", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", event_id="", link_ok=False)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status != "verified"
    assert "link_unverified" in result.reasons


def test_an_undeclared_book_with_a_url_still_blocks():
    gate = CertaintyGate()
    a = _m("undeclared_book", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga",
           event_id="1", url="https://example.test/1", link_ok=False)
    b = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", event_id="2", link_ok=False)
    gate.normalize([a, b])
    assert "link_unverified" in gate.evaluate_pair(a, b).reasons


def test_a_group_with_two_betradar_ids_is_rejected():
    gate = CertaintyGate()
    first = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga", betradar_id="111")
    second = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", betradar_id="222")
    candidate = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", betradar_id="333")
    gate.normalize([first, second, candidate])
    group = _g(first, league=first.league_normalized)
    group.matches.append(second)
    result = gate.evaluate(candidate, group)
    assert result.status == "rejected"
    assert "betradar_mismatch" in result.reasons


def test_a_different_id_is_rejected_when_the_anchor_has_none():
    gate = CertaintyGate()
    anchor = _m("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga")
    candidate = _m("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", betradar_id="222")
    other = _m("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", betradar_id="111")
    gate.normalize([anchor, candidate, other])
    group = _g(anchor, league=anchor.league_normalized)
    group.matches.append(other)
    result = gate.evaluate(candidate, group)
    assert result.status == "rejected"
    assert "betradar_mismatch" in result.reasons


# --- SR11-10: a pooled Nations League id may match one division ---------------

NL_POOLED = "Liga Nacija"
NL_A = "Liga Nacija A"
NL_B = "Liga Nacija Liga B - Grupa 2"


def _nl(bookmaker, league, home="Denmark", away="Norway", kickoff=K, event_id="", tags=None):
    return _m(bookmaker, home, away, league, kickoff=kickoff, event_id=event_id or bookmaker, tags=tags)


def test_nations_league_labels_resolve_to_the_pool_and_the_divisions():
    gate = CertaintyGate()
    pooled, a, b = _nl("mdshop", NL_POOLED), _nl("mbet", NL_A), _nl("mozzartbet", NL_B)
    gate.normalize([pooled, a, b])
    assert (pooled.league_normalized, a.league_normalized, b.league_normalized) == (
        "nations_league",
        "nations_league_a",
        "nations_league_b",
    )


@pytest.mark.parametrize("order", ["pool_first", "division_first"])
def test_pooled_vs_division_verifies_on_an_exact_fixture(order):
    gate = CertaintyGate()
    pooled = _nl("mdshop", NL_POOLED)
    division = _nl("mbet", NL_A, kickoff=K + timedelta(minutes=5))
    gate.normalize([pooled, division])
    left, right = (pooled, division) if order == "pool_first" else (division, pooled)

    result = gate.evaluate_pair(left, right)

    assert result.status == "verified", result.reasons
    league = next(item for item in result.evidence if item.rule == "league_identity")
    assert league.reason == "league_pooled_division_exact"


def test_pooled_vs_division_with_swapped_sides_still_needs_exact_teams():
    gate = CertaintyGate()
    pooled = _nl("mdshop", NL_POOLED)
    swapped = _nl("mbet", NL_A, home="Norway", away="Denmark")
    gate.normalize([pooled, swapped])
    result = gate.evaluate_pair(pooled, swapped)
    assert "league_mismatch" not in result.reasons


@pytest.mark.parametrize(
    "division",
    [
        {"home": "Denmark", "away": "Sweden"},
        {"home": "Danska", "away": "Norway"},
        {"kickoff": K + timedelta(hours=3)},
        {"tags": ["U21"]},
    ],
    ids=["other-opponent", "other-spelling", "kickoff-outside-window", "other-category"],
)
def test_pooled_vs_division_without_an_exact_fixture_rejects(division):
    gate = CertaintyGate()
    pooled = _nl("mdshop", NL_POOLED)
    other = _nl("mbet", NL_A, **division)
    gate.normalize([pooled, other])
    result = gate.evaluate_pair(pooled, other)
    assert result.status != "verified"


def test_two_divisions_never_match_each_other():
    gate = CertaintyGate()
    a, b = _nl("mbet", NL_A), _nl("mozzartbet", NL_B)
    gate.normalize([a, b])
    result = gate.evaluate_pair(a, b)
    assert result.status == "rejected"
    assert "league_mismatch" in result.reasons


def test_a_second_division_cannot_join_through_the_pool():
    gate = CertaintyGate()
    pooled, a, b = _nl("mdshop", NL_POOLED), _nl("mbet", NL_A), _nl("mozzartbet", NL_B)
    gate.normalize([pooled, a, b])
    group = _g(pooled, league="nations_league")
    group.matches.append(a)

    assert gate.evaluate(b, group).status == "rejected"
    assert "league_mismatch" in gate.evaluate(b, group).reasons
    same_division = _nl("wwin", NL_A)
    gate.normalize([same_division])
    assert gate.evaluate(same_division, group).status == "verified"


def test_other_mapped_league_mismatches_still_reject():
    gate = CertaintyGate()
    pooled = _nl("mdshop", NL_POOLED)
    other = _nl("mbet", "Premijer Liga BiH")
    gate.normalize([pooled, other])
    assert gate.evaluate_pair(pooled, other).status == "rejected"


def test_an_unapproved_pool_in_the_config_does_nothing(monkeypatch):
    from engine import certainty

    monkeypatch.setattr(certainty, "APPROVED_POOLED_LEAGUES", frozenset())
    gate = CertaintyGate()
    pooled, division = _nl("mdshop", NL_POOLED), _nl("mbet", NL_A)
    gate.normalize([pooled, division])
    assert gate.evaluate_pair(pooled, division).status == "rejected"


def test_the_matcher_groups_a_pooled_and_a_division_listing():
    from engine.matcher import MatchMatcher

    listings = [
        _nl("mdshop", NL_POOLED),
        _nl("admiralbet", NL_POOLED),
        _nl("mbet", NL_A),
        _nl("mozzartbet", NL_A),
    ]
    groups = [g for g in MatchMatcher().group_matches(listings) if g.status == "verified"]
    books = sorted(m.bookmaker for g in groups for m in g.matches if len(g.matches) > 1)
    assert len([g for g in groups if len(g.matches) > 1]) == 1
    assert books == ["admiralbet", "mbet", "mdshop", "mozzartbet"]
