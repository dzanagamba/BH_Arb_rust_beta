"""Review-queue helpers: team positions, alias entries and what-if remediation.

Split out of `server/api.py` (M9-13). Nothing here approves or applies a mapping:
every function either reads a candidate or asks a gate it is handed, and that
gate is a throwaway copy built by `what_if_gate`. The queue itself, its
suppression store and the scan-time pair walk stay in `server.api`.
"""

from __future__ import annotations

from typing import Literal

from rapidfuzz import fuzz

from engine.candidate_remediation import (
    LINK_REJECTION_REASONS,
    PROPOSAL_NOTE,
    alias_proposals,
    league_proposal,
)
from engine.certainty import CertaintyGate
from engine.mapping_evidence import MappingLedger
from engine.matcher import MatchMatcher
from engine.name_keys import raw_team_key
from models.schemas import (
    CandidateRemediation,
    CandidateReview,
    Match,
    TeamPositionPair,
)

RemediationAction = Literal["alias", "league", "alias+league", "none"]


def decision_premise(link_blocked: bool) -> str:
    """The system-owned state a human decision about a pair was taken on.

    Only state the system changes by itself belongs here. Anything the decision
    itself changes must stay out: an approval grants the team aliases, which
    clears `team_unresolved` from the next scan's reason list, so recording that
    would make every approval contradict its own record and the pair would never
    leave the queue.

    `link_blocked` is the opposite case. It moves when the per-book deep-link
    check passes, with no human involved, and it is the state a reviewer is most
    likely to have decided against — a card that said only the system check could
    clear the pair. Once the check has passed, the pair is one an approval really
    does clear, so the old decision no longer describes it.
    """
    return f"link_blocked={int(link_blocked)}"


def alias_name_key(name: str) -> str:
    """The form a name is compared in inside the reviewed allowlist.

    It is the gate's own key, so an entry the reviewer writes is compared
    exactly as the gate will compare it.
    """
    return raw_team_key(name)


def slot_agreement(left_home: str, left_away: str, right_home: str, right_away: str) -> float:
    """Score one home/away orientation of a pair on its normalized names."""
    return (
        fuzz.token_set_ratio(left_home, right_home)
        + fuzz.token_set_ratio(left_away, right_away)
    )


def team_positions(left: Match, right: Match) -> list[TeamPositionPair]:
    """Pair each team slot of the fixture with the slot the other book uses.

    A bookmaker may publish the fixture flipped, so the better-agreeing
    orientation wins. The raw spellings of both sides are kept because that is
    what a reviewed alias entry is made of; the decision is taken once, here, so
    approval never has to re-derive it.
    """
    left_home = left.home_team_normalized or left.home_team
    left_away = left.away_team_normalized or left.away_team
    right_home = right.home_team_normalized or right.home_team
    right_away = right.away_team_normalized or right.away_team
    direct = slot_agreement(left_home, left_away, right_home, right_away)
    swapped = slot_agreement(left_home, left_away, right_away, right_home)
    home_b, away_b = (right.home_team, right.away_team) if direct >= swapped else (
        right.away_team, right.home_team
    )
    return [
        TeamPositionPair(position="home", team_a=left.home_team, team_b=home_b),
        TeamPositionPair(position="away", team_a=left.away_team, team_b=away_b),
    ]


def alias_entries(positions: list[TeamPositionPair]) -> list[str]:
    """Return one allowlist entry per team slot the two books spell differently.

    Both halves of one fixture are different clubs, so a fixture can never be a
    single alias entry. A slot whose two spellings already agree needs none, and
    a slot the gate could not pair to the same club would poison the allowlist,
    so only real disagreements are written.
    """
    entries = {
        "|".join(sorted((position.team_a.strip(), position.team_b.strip())))
        for position in positions
        if alias_name_key(position.team_a) != alias_name_key(position.team_b)
        and "|" not in position.team_a
        and "|" not in position.team_b
        and position.team_a.strip()
        and position.team_b.strip()
    }
    return sorted(entries)


def alias_actionable(
    reasons: list[str],
    positions: list[TeamPositionPair],
    left: Match,
    right: Match,
    gate: CertaintyGate,
) -> bool:
    """Would the aliases this candidate implies clear every blocker a human owns?

    Asked of `gate` itself rather than of a copy of its rules, with only those
    aliases granted and with both links marked verified, which is the state the
    per-book deep-link system check produces. True means the gate answers
    ``verified`` for that state, so the human sees the same verdict the next scan
    gives. Anything short of ``verified`` — a kickoff no approval can move, a
    league mismatch, a name pair the reviewed-alias similarity cannot carry — is
    not something an approval fixes, so the candidate is not advertised as
    actionable.

    `gate` must therefore be built by `what_if_gate`, which is configured exactly
    as the gate the scan decides with — same kickoff window, same league
    equivalences. A wider window here would answer "yes" for a pair the real gate
    still refuses, and the card would promise a fix that does not exist.
    """
    if not set(reasons) <= LINK_REJECTION_REASONS | {"team_unresolved"}:
        return False
    entries = alias_entries(positions)
    if not entries:
        return False
    gate.alias_allowlist = set(entries)
    linked = [match.model_copy(update={"deep_link_verified": True}) for match in (left, right)]
    return gate.evaluate_pair(linked[0], linked[1]).status == "verified"


def what_if_action(
    reasons: list[str],
    alias_entries: list[str],
    league_pair: tuple[str, str] | None,
    left: Match,
    right: Match,
    gate: CertaintyGate,
    *,
    alias_actionable: bool,
    base_equivalences: set[tuple[str, str]],
) -> RemediationAction:
    """Which mapping, if either, would clear the pair — as a proposal only.

    ``alias_actionable`` is the existing, conservative answer for a team-alias
    approval. A league equivalence is a second kind of mapping a human can
    supply, so it is asked the same way: grant only that mapping, mark both
    links verified (the state the system check produces), and read the gate's
    verdict. The gate instance is reused, so every evaluation resets the
    aliases and equivalences to a known base; nothing is persisted.
    """
    human = set(reasons) - LINK_REJECTION_REASONS
    if not human <= {"team_unresolved", "league_mismatch"}:
        return "none"
    if alias_actionable:
        return "alias"
    if league_pair is None or "league_mismatch" not in reasons:
        return "none"

    def verified_with(aliases: list[str], league: tuple[str, str] | None) -> bool:
        gate.alias_allowlist = set(aliases)
        gate.league_equivalences = set(base_equivalences)
        if league is not None:
            gate.league_equivalences.add(league)
        linked = [
            match.model_copy(update={"deep_link_verified": True})
            for match in (left, right)
        ]
        return gate.evaluate_pair(linked[0], linked[1]).status == "verified"

    league_ok = verified_with([], league_pair)
    both_ok = verified_with(alias_entries, league_pair)
    if both_ok and league_ok:
        return "league"
    if both_ok:
        return "alias+league"
    return "none"


def build_remediation(
    *,
    reasons: list[str],
    entries: list[str],
    league_pair: tuple[str, str] | None,
    action: RemediationAction,
    left: Match,
    right: Match,
    ledger: MappingLedger | None,
    confidence: float,
) -> CandidateRemediation:
    """Assemble the inert proposal block for one candidate.

    Everything here is read-only: the ledger is queried, the raw spellings are
    copied, and no allowlist, claim or gate verdict is written. ``action`` is
    the hypothetical verdict computed by ``what_if_action``.
    """
    proposals = (
        alias_proposals(entries, ledger, confidence) if action != "none" else []
    )
    if action != "none" and league_pair is not None:
        proposal = league_proposal(
            left.league,
            right.league,
            ledger,
            normalized_left=left.league_normalized,
            normalized_right=right.league_normalized,
            confidence=confidence,
        )
        if proposal is not None:
            proposals.append(proposal)
    notes = [PROPOSAL_NOTE]
    if action == "none":
        notes.append(
            "No team alias or league mapping clears the remaining gate reasons."
        )
    if action != "none" and league_pair is not None:
        notes.append(
            "A league equivalence is a proposal for review; it is not written by "
            "this queue and only evidence can accept it."
        )
    if set(reasons) & LINK_REJECTION_REASONS:
        notes.append(
            "The link half is a separate machine check; no alias or league "
            "proposal clears it."
        )
    return CandidateRemediation(
        action=action,
        closeable=action in {"alias", "league", "alias+league"},
        gate_reasons=list(reasons),
        proposals=proposals,
        notes=notes,
    )


def what_if_gate(matcher: MatchMatcher) -> CertaintyGate:
    """Build the gate that answers "would an approval clear this pair?".

    It has to be configured exactly as the gate the scan decides with, because
    its verdict is the one the reviewer will live with, so the kickoff window is
    left at the `CertaintyGate` default — `VERIFIED_KICKOFF_WINDOW_MINUTES`, the
    same value `MatchMatcher` takes. The wider `CANDIDATE_KICKOFF_WINDOW_MIN`
    exists to *find* near-misses and says nothing about whether a human can close
    one: nothing an approval grants can move a kickoff.

    A second instance, not the collection gate itself, for two reasons. The two
    jobs want different windows. And `alias_actionable` overwrites
    `alias_allowlist` on the gate it is handed, so a shared gate would judge the
    next pair spelling the same two clubs with the previous candidate's aliases
    already granted: its recorded reasons would lose `team_unresolved`, and once
    the deep-link check has passed it would verify itself and never reach the
    queue. Both are pinned by
    `test_a_candidate_never_inherits_another_candidate_s_approved_aliases`.
    """
    return CertaintyGate(league_equivalences=getattr(matcher, "_equivalences", set()))


def candidate_closeable(candidate: CandidateReview) -> bool:
    """Whether an alias or league mapping could still close the pair.

    Production candidates carry the assessed ``remediation`` block. A
    candidate built before this field existed falls back to the alias answer,
    which is the only human action the old queue knew about.
    """
    if candidate.remediation is not None:
        return candidate.remediation.closeable
    return candidate.alias_actionable


def name_score(candidate: CandidateReview) -> int:
    """How alike the two spellings are in the weakest team slot (0–100).

    A ranking aid for the reviewer, never a decision: approval is still a human
    act. "Slavia P." / "Slavia Prague" scores high; "Sabah" / "Dortmund" low.
    """
    scores = [
        max(
            fuzz.token_set_ratio(position.team_a.casefold(), position.team_b.casefold()),
            fuzz.partial_ratio(position.team_a.casefold(), position.team_b.casefold()),
        )
        for position in candidate.team_positions
        if position.team_a and position.team_b
    ]
    return int(min(scores)) if scores else 0
