"""CertaintyGate — deterministic proofs that two matches are the same event.

The rule stage of the mapping pipeline. Produces ``verified`` only when league,
kickoff, category, team identity, orientation, and link evidence all hold.
Ambiguous pairs get ``suggested`` with explicit reasons; ``rejected`` when a
hard gate contradicts the claim.

"Link evidence holds" means one of two proven things per book, never a
presumption: a browser check opened that book's per-event URL and found the
event, or the bookmaker's own declaration in ``config/bookmaker_deeplinks.json``
says it has no per-event route, so there is no URL to open. A book that has
declared neither is not accepted — see :meth:`CertaintyGate._link_evidence`.
"""

import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from rapidfuzz import fuzz

from config.settings import VERIFIED_KICKOFF_WINDOW_MINUTES
from engine import name_identity, sports
from engine.deeplinks import settle_link
from engine.league_resolver import LeagueResolver
from engine.mapping_evidence import (
    MappingLedger,
    league_equivalence_key,
    team_alias_key,
)
from engine.name_keys import raw_team_key
from engine.normalizer import CLUB_DESIGNATORS, TeamNormalizer
from engine.timeutil import naive_utc
from models.schemas import Match, MatchEventStatus, MatchEvidence, MatchGroup

# Evidence note (not a reason) on a league accepted by `_league_settled_by_teams`.
LEAGUE_UNMAPPED_TEAMS_EXACT = "league_unmapped_teams_exact"

# SR11-10 (operator approval 2026-11-18): the only pooled league ids whose
# declared divisions (`_pooled_divisions` in config/league_mappings.json) may
# match the pool on an exact fixture. Any other pooled id needs its own approval.
APPROVED_POOLED_LEAGUES = frozenset({"nations_league"})
# Evidence note (not a reason) on a pooled-vs-division league accepted on an exact fixture.
LEAGUE_POOLED_DIVISION_EXACT = "league_pooled_division_exact"

# Club-type tokens that may be dropped without changing which club a name
# denotes. Words such as "atletico" and "deportivo" are excluded: they are part
# of a club's identity, not a designator.
_DESIGNATOR_TOKENS = frozenset(CLUB_DESIGNATORS - {"atletico", "deportivo"})

# Whole-token abbreviations that are not prefixes of the word they stand for.
_TOKEN_SYNONYMS = {"utd": "united", "st": "saint"}

# Extra tokens that can distinguish two clubs sharing a name. A one-sided
# qualifier is accepted only when the extra token is not one of these:
# "Manchester" / "Manchester City" and "Milan" / "Inter Milan" stay apart,
# while "Werder" / "Werder Bremen" and "Central Coast" / "Central Coast
# Mariners" are one club.
_GENERIC_CLUB_TOKENS = frozenset({
    "city", "united", "utd", "fc", "cf", "sc", "ac", "afc", "club",
    "real", "sporting", "atletico", "deportivo", "inter",
    "town", "rovers", "wanderers", "athletic", "county", "state", "national",
    "reserve", "reserves", "women", "womens", "ladies",
    "ii", "b", "u17", "u19", "u20", "u21", "u23", "gc",
})

# A shared name that several clubs in one city/league use. A one-sided
# qualifier is not enough to pick between "Sporting" and "Sporting CP" or
# "Manchester" and "Manchester City"; those stay unresolved.
_AMBIGUOUS_SHARED_TOKENS = frozenset({
    "sporting", "manchester", "milan", "madrid", "rome", "lisbon",
    "paris", "london", "tokyo", "seoul", "belgrade", "zagreb", "sofia",
    "bucharest", "istanbul", "athens", "cairo",
})

HARD_REJECT_REASONS = frozenset(
    {
        "league_mismatch",
        "category_mismatch",
        "betradar_mismatch",
        "leg_mismatch",
        "orientation_unresolved",
    }
)
# `sport_mismatch` is returned as an explicit `rejected` GateResult before this
# set is consulted. It is deliberately not listed here: the README's dead-entry
# audit compares this set with the reasons a football pairing can produce.

# A shared provider id proves the event, not which side is home, and a wrong
# swap turns every 1 into a 2 (M8-2). Orientation therefore needs real
# evidence: a ledger/allowlist alias pair, or a decisive name comparison. The
# comparison sums one 0-100 fuzzy ratio per team slot, so 200 is a perfect
# agreement; below either bar the pair is refused as `orientation_unresolved`
# and splits instead of being priced upside down.
ORIENTATION_MIN_SCORE = 60.0
ORIENTATION_MIN_MARGIN = 20.0


@dataclass
class GateResult:
    """The deterministic gate result for a candidate pair."""

    status: MatchEventStatus
    reasons: list[str] = field(default_factory=list)
    evidence: list[MatchEvidence] = field(default_factory=list)
    is_swapped: bool = False


class CertaintyGate:
    """Evaluate candidate same-event pairs against hard, deterministic gates."""

    def __init__(
        self,
        kickoff_window_minutes: int = VERIFIED_KICKOFF_WINDOW_MINUTES,
        alias_allowlist: set[str] | None = None,
        league_equivalences: set[tuple[str, str]] | None = None,
        evidence: MappingLedger | None = None,
    ) -> None:
        self.normalizer = TeamNormalizer()
        self.kickoff_window_minutes = kickoff_window_minutes
        self.alias_allowlist = alias_allowlist or set()
        self.league_equivalences = league_equivalences or set()
        # Machine evidence. A claim authorizes only while it is accepted and
        # inside its TTL; the ledger is checked before the legacy files.
        self.evidence = evidence
        self.league_resolver = LeagueResolver(evidence) if evidence is not None else None
        self._canonical_leagues = set(self.normalizer.league_reverse_map.values())
        self._pool_of_division = self._load_pooled_divisions()

    def _load_pooled_divisions(self) -> dict[str, str]:
        """Division id -> its pooled id, for approved pools only (SR11-10).

        Fails safe: a malformed declaration, an unapproved pool or a division
        that is not a mapped league id contributes nothing.
        """
        declared = (self.normalizer.league_mappings or {}).get("_pooled_divisions")
        result: dict[str, str] = {}
        if not isinstance(declared, dict):
            return result
        for pool, divisions in declared.items():
            if pool not in APPROVED_POOLED_LEAGUES or pool not in self._canonical_leagues:
                continue
            if not isinstance(divisions, list):
                continue
            for division in divisions:
                if isinstance(division, str) and division in self._canonical_leagues and division != pool:
                    result[division] = pool
        return result

    def _pooled_pair(self, a_league: str, b_league: str) -> bool:
        """One side is an approved pool and the other one of its divisions."""
        return bool(
            (self._pool_of_division.get(a_league) == b_league)
            or (self._pool_of_division.get(b_league) == a_league)
        )

    def pooled_partners(self, league: str) -> set[str]:
        """The leagues an approved pool/division pairing may offer ``league`` (SR11-10)."""
        pool = self._pool_of_division.get(league)
        if pool is not None:
            return {pool}
        return {division for division, owner in self._pool_of_division.items() if owner == league}

    def _pooled_division_fixture(self, a: Match, b: Match) -> bool:
        """SR11-10: a pooled id matches one of its divisions on an exact fixture.

        Football only, same categories, kickoff inside the verified window and
        both teams equal in raw spelling and canonical form. National teams
        cannot meet twice at the same minute, so the fixture is the identity.
        Two divisions of one pool never match each other here.
        """
        if a.sport != sports.FOOTBALL or b.sport != sports.FOOTBALL:
            return False
        if not self._pooled_pair(a.league_normalized or "", b.league_normalized or ""):
            return False
        if set(a.category_tags or []) != set(b.category_tags or []):
            return False
        delta = self._kickoff_delta_minutes(a, b)
        if delta is None or delta > self.kickoff_window_minutes:
            return False
        return self._exact_raw_teams(a, b)

    def normalize(self, matches: list[Match]) -> list[Match]:
        """Populate normalized fields for matches that do not already have them."""
        for m in matches:
            m.league_normalized = m.league_normalized or self.normalizer.normalize_league(m.league)
            m.home_team_normalized = m.home_team_normalized or self.normalizer.normalize_team(
                m.home_team
            )
            m.away_team_normalized = m.away_team_normalized or self.normalizer.normalize_team(
                m.away_team
            )
            m.category_tags = m.category_tags or self.normalizer.detect_special_category(
                f"{m.home_team} {m.away_team} {m.league}"
            )
        return matches

    def _is_mapped_league(self, league: str) -> bool:
        return league in self._canonical_leagues

    def _league_settled_by_teams(self, a: Match, b: Match) -> bool:
        """Accept differently-named leagues when the fixture itself is unambiguous.

        Bookmakers name competitions inconsistently ("Liga Two", "ENGLAND 2",
        "OBOS Liga"), and a name no mapping covers normalizes to itself, so it
        could never equal anything. When at least one side's league is such an
        unmapped name, the pair is accepted on league only if everything else
        that identifies a fixture already agrees: both teams match exactly
        (raw spellings, no alias), the kickoff is inside the verified window and
        the categories are equal. Two *mapped* leagues that differ are a real
        contradiction and still reject.

        A non-football competition has no reviewed mapping file at all, so its
        league name is always an unproven label: "Evroliga", "Euroleague" and
        "Košarka EuroLeague" are one competition, and "Estonsko letonska liga"
        is another book's "Latvia-Estonian League". The team pair is the
        identity proof there; league still has to agree with the category and
        the verified kickoff, but a different spelling cannot veto a fixture
        whose two sides are proven and playing at the same minute.
        """
        a_league, b_league = a.league_normalized or "", b.league_normalized or ""
        if a.sport != b.sport:
            return False
        if a.sport == sports.FOOTBALL:
            if set(a.category_tags or []) != set(b.category_tags or []):
                return False
            if not a_league or not b_league:
                return False
            if self._is_mapped_league(a_league) and self._is_mapped_league(b_league):
                return False
        delta = self._kickoff_delta_minutes(a, b)
        if delta is None or delta > self.kickoff_window_minutes:
            return False
        if a.sport != sports.FOOTBALL:
            teams_ok, _, _ = self._teams_match_details(a, b)
            return teams_ok
        return self._exact_raw_teams(a, b)

    def _exact_raw_teams(self, a: Match, b: Match) -> bool:
        """Both teams agree on raw spelling and canonical form, in either orientation."""
        ah, aa = a.home_team_normalized, a.away_team_normalized
        bh, ba = b.home_team_normalized, b.away_team_normalized
        if not (ah and aa and bh and ba):
            return False
        key = self._raw_team_key
        same = self._same_canonical
        direct = (
            key(a.home_team) == key(b.home_team)
            and key(a.away_team) == key(b.away_team)
            and same(ah, bh)
            and same(aa, ba)
        )
        swapped = (
            key(a.home_team) == key(b.away_team)
            and key(a.away_team) == key(b.home_team)
            and same(ah, ba)
            and same(aa, bh)
        )
        return direct or swapped

    def _league_ok(self, a_league: str, b_league: str, sport: str = sports.FOOTBALL) -> bool:
        """Return whether two normalized league IDs are the same or equivalent.

        Football keeps its exact/declared-equivalence rule. A non-football
        competition has no reviewed mapping file yet, so a token-containment
        match inside the same sport is the only extra licence: ``NBA`` and
        ``SAD NBA`` are one competition, ``NBA`` and ``WNBA`` are not. The sport
        boundary is checked separately and can never be crossed here.
        """
        if not a_league or not b_league:
            return False
        if a_league == b_league:
            return True
        if sport != sports.FOOTBALL and sports.league_tokens_compatible(a_league, b_league):
            return True
        if self.evidence is not None and self.evidence.is_accepted(
            "league_equivalence", league_equivalence_key(a_league, b_league)
        ):
            return True
        return (
            (a_league, b_league) in self.league_equivalences
            or (b_league, a_league) in self.league_equivalences
        )

    @staticmethod
    def _as_naive_utc(dt: datetime) -> datetime:
        """Represent both aware and naive kickoffs in a common naive UTC form."""
        return naive_utc(dt)

    def _kickoff_delta_minutes(self, a: Match, b: Match) -> float | None:
        """Return the absolute kickoff difference, or ``None`` if either is missing."""
        if not a.kickoff or not b.kickoff:
            return None
        return abs(
            (self._as_naive_utc(a.kickoff) - self._as_naive_utc(b.kickoff)).total_seconds()
        ) / 60.0

    @staticmethod
    def _raw_team_key(name: str) -> str:
        """Make only lossless superficial raw-name comparisons.

        The implementation is shared with the evidence ledger and the review
        diagnostics in :mod:`engine.name_keys`; it deliberately does not call
        the normalizer's fuzzy fallback.
        """
        return raw_team_key(name)

    @classmethod
    def _canonical_team_key(cls, name: str) -> str:
        """Canonical ids compared losslessly, including underscores."""
        return cls._raw_team_key(name.replace("_", " "))

    @classmethod
    def _same_canonical(cls, left: str, right: str) -> bool:
        """Two canonical ids of one raw spelling are one club (SR12-1).

        The normalizer deletes an apostrophe ("O'Higgins" → "ohiggins") where
        the raw key reads it as a space ("o higgins"), so two raw-equal names
        can carry canonical ids that differ only by spacing.
        """
        left_key = cls._canonical_team_key(left)
        right_key = cls._canonical_team_key(right)
        return left_key == right_key or left_key.replace(" ", "") == right_key.replace(" ", "")

    def _ledger_alias(
        self,
        left_raw: str,
        right_raw: str,
        left_source: str = "",
        right_source: str = "",
    ) -> bool:
        """An accepted ledger alias for this pair, under either spelling.

        The learner records a claim under each book's own spelling
        (``home_team_source``: "Adelaide Utd Ž"); the gate compares the
        canonical one ("Adelaide Utd (W)"). Both name the same observed pair,
        so both keys are asked (SR12-1: 1,660 of 6,683 accepted claims were
        stored only under the book's spelling).
        """
        if self.evidence is None:
            return False
        if self.evidence.is_accepted("team_alias", team_alias_key(left_raw, right_raw)):
            return True
        left_source = left_source or left_raw
        right_source = right_source or right_raw
        if (left_source, right_source) == (left_raw, right_raw):
            return False
        return self.evidence.is_accepted(
            "team_alias", team_alias_key(left_source, right_source)
        )

    @classmethod
    def _club_designator_key(cls, name: str) -> str:
        """Drop leading/trailing club-type tokens, keeping the club name."""
        words = cls._raw_team_key(name).split()
        while len(words) > 1 and words[0] in _DESIGNATOR_TOKENS:
            words = words[1:]
        while len(words) > 1 and words[-1] in _DESIGNATOR_TOKENS:
            words = words[:-1]
        return " ".join(words)

    @staticmethod
    def _token_abbreviation_match(left_raw: str, right_raw: str) -> bool:
        """Same tokens, each differing token an initial or ≥3-char prefix.

        ``Man Utd`` / ``Manchester Utd`` and ``Dynamo D`` / ``Dynamo Dresden``
        pass. ``Manchester Utd`` / ``Manchester City`` do not: the second
        token is neither an initial nor a prefix. A different token count is
        never accepted here (``Central Coast`` / ``Central Coast Mariners``).
        """
        left = name_identity.tokens(left_raw)
        right = name_identity.tokens(right_raw)
        if not left or len(left) != len(right):
            return False
        for a, b in zip(left, right, strict=True):
            a = _TOKEN_SYNONYMS.get(a, a)
            b = _TOKEN_SYNONYMS.get(b, b)
            if a == b:
                continue
            shorter = min(len(a), len(b))
            if not (a.startswith(b) or b.startswith(a)):
                return False
            if shorter != 1 and shorter < 3:
                return False
        return True

    @staticmethod
    def _one_sided_qualifier_match(left_raw: str, right_raw: str) -> bool:
        """Same club name plus a qualifier on one side only.

        ``Werder`` / ``Werder Bremen`` and ``Central Coast`` / ``Central Coast
        Mariners`` pass. The extra tokens must not be generic club words:
        ``Manchester`` / ``Manchester City`` and ``Milan`` / ``Inter Milan``
        are different clubs. Token order alone is also accepted
        (``Slatina CSM`` / ``CSM Slatina``).
        """
        left = name_identity.tokens(left_raw)
        right = name_identity.tokens(right_raw)
        if not left or not right or left == right:
            return False
        if sorted(left) == sorted(right):
            return True

        shorter, longer = (left, right) if len(left) < len(right) else (right, left)
        if any(token in _AMBIGUOUS_SHARED_TOKENS for token in shorter):
            return False
        index = 0
        extras: list[str] = []
        for token in longer:
            if index < len(shorter) and token == shorter[index]:
                index += 1
            else:
                extras.append(token)
        if index != len(shorter) or not extras:
            return False
        return not any(token in _GENERIC_CLUB_TOKENS for token in extras)

    @staticmethod
    def _surface_team_key(name: str) -> str:
        """Normalize lossless spelling differences for an allowlisted score."""
        key = " ".join(name.strip().casefold().split()).rstrip(".")
        decomposed = unicodedata.normalize("NFKD", key)
        return "".join(char for char in decomposed if not unicodedata.combining(char))

    def _team_pair_details(
        self,
        left_raw: str,
        left_normalized: str,
        right_raw: str,
        right_normalized: str,
        sport: str = sports.FOOTBALL,
        left_source: str = "",
        right_source: str = "",
    ) -> tuple[bool, str]:
        """Return ``(ok, alias_source)`` for one raw/canonical team pair.

        ``alias_source`` is ``""`` for an exact match, ``"ledger"`` for a
        machine-proven claim, and ``"allowlist"`` for a legacy allowlisted fuzzy
        pair. (The deprecated human reviewed file went with M11-6; its data stays
        in ``config/team_alias_reviewed.json`` for the operator.)
        """
        if not (left_raw and left_normalized and right_raw and right_normalized):
            return False, ""

        left_key = self._raw_team_key(left_raw)
        right_key = self._raw_team_key(right_raw)
        if left_key and left_key == right_key:
            # Raw equality is lossless. Canonical ids may still differ only by
            # punctuation the normalizer kept ("shimizu s-pulse" vs
            # "shimizu s pulse"); that is not an identity difference.
            return self._same_canonical(left_normalized, right_normalized), ""

        if self._ledger_alias(left_raw, right_raw, left_source, right_source):
            return True, "ledger"

        if sport != sports.FOOTBALL:
            # Football's designator/allowlist rules were learned from clubs. A
            # non-football side uses only rules that preserve a distinctive
            # token: machine ledger evidence, tennis surname+initial, an
            # initial/prefix abbreviation, or a non-generic one-sided qualifier.
            if sport == sports.TENNIS and sports.tennis_name_match(
                left_raw, right_raw, name_identity.tokens(left_raw), name_identity.tokens(right_raw)
            ):
                return True, "tennis_name"
            if self._token_abbreviation_match(left_raw, right_raw):
                return True, "abbreviation"
            if self._one_sided_qualifier_match(left_raw, right_raw):
                return True, "qualifier"
            return False, ""

        # A canonical collision alone is never enough. If the raw forms differ,
        # the pair is an alias candidate and must be explicitly proven.
        allowlisted = self._is_allowlisted(left_raw, right_raw) or self._is_allowlisted(
            left_normalized, right_normalized
        )
        if allowlisted:
            left_surface = self._surface_team_key(left_raw)
            right_surface = self._surface_team_key(right_raw)
            fuzzy_score = max(
                fuzz.token_set_ratio(left_surface, right_surface),
                fuzz.partial_ratio(left_surface, right_surface),
            )
            if fuzzy_score >= 90:
                return True, "allowlist"

        # A club-type designator is not an identity difference: "FC Liefering"
        # and "Liefering" name one club, and the normalizer already maps both to
        # the same canonical id. Requiring an alias first deadlocks the pair —
        # it can never group, so the learner can never see it. Only leading or
        # trailing designators are dropped, and the remaining spelling and
        # canonical id must be identical. This runs after the reviewed and
        # allowlisted forms so an explicit alias keeps its own evidence.
        if (
            left_normalized == right_normalized
            and self._club_designator_key(left_raw) == self._club_designator_key(right_raw)
        ):
            return True, "designator"

        # A token that is only an initial or a long prefix is an abbreviation,
        # not a different club: "Man Utd" / "Manchester Utd", "Dynamo D" /
        # "Dynamo Dresden". The same-token-count requirement is what keeps
        # "Manchester Utd" / "Manchester City" and "Central Coast" /
        # "Central Coast Mariners" out.
        if self._token_abbreviation_match(left_raw, right_raw):
            return True, "abbreviation"
        if self._one_sided_qualifier_match(left_raw, right_raw):
            return True, "qualifier"
        return False, ""

    def _teams_match_details(self, a: Match, b: Match) -> tuple[bool, bool, str]:
        """Return ``(ok, is_swapped, alias_source)`` for raw/canonical teams."""
        if a.sport != b.sport:
            return False, False, ""
        ah, aa = a.home_team_normalized, a.away_team_normalized
        bh, ba = b.home_team_normalized, b.away_team_normalized
        if not (ah and aa and bh and ba):
            return False, False, ""

        same = self._same_canonical
        if (
            self._raw_team_key(a.home_team) == self._raw_team_key(b.home_team)
            and self._raw_team_key(a.away_team) == self._raw_team_key(b.away_team)
            and same(ah, bh)
            and same(aa, ba)
        ):
            return True, False, ""
        if (
            self._raw_team_key(a.home_team) == self._raw_team_key(b.away_team)
            and self._raw_team_key(a.away_team) == self._raw_team_key(b.home_team)
            and same(ah, ba)
            and same(aa, bh)
        ):
            return True, True, ""

        a_home_src, a_away_src = a.home_team_source, a.away_team_source
        b_home_src, b_away_src = b.home_team_source, b.away_team_source
        direct_home_ok, direct_home_source = self._team_pair_details(
            a.home_team, ah, b.home_team, bh, a.sport, a_home_src, b_home_src
        )
        direct_away_ok, direct_away_source = self._team_pair_details(
            a.away_team, aa, b.away_team, ba, a.sport, a_away_src, b_away_src
        )
        if direct_home_ok and direct_away_ok:
            return True, False, direct_home_source or direct_away_source

        swapped_home_ok, swapped_home_source = self._team_pair_details(
            a.home_team, ah, b.away_team, ba, a.sport, a_home_src, b_away_src
        )
        swapped_away_ok, swapped_away_source = self._team_pair_details(
            a.away_team, aa, b.home_team, bh, a.sport, a_away_src, b_home_src
        )
        if swapped_home_ok and swapped_away_ok:
            return True, True, swapped_home_source or swapped_away_source

        return False, False, ""

    def _teams_ok(self, a: Match, b: Match) -> tuple[bool, bool, str]:
        """Return ``(ok, is_swapped, reason)`` for normalized team identities.

        A fuzzy alias is accepted only as part of a complete home/away
        orientation. In particular, a single cross-side fuzzy hit is not enough
        to claim a swap.
        """
        ok, is_swapped, _ = self._teams_match_details(a, b)
        return ok, is_swapped, "" if ok else "team_unresolved"

    def _teams_alias_source(self, a: Match, b: Match) -> str:
        """Return the source that carried a non-exact team match, if any."""
        _, _, alias_source = self._teams_match_details(a, b)
        return alias_source

    def _is_allowlisted(self, left: str, right: str) -> bool:
        """Return whether the unordered raw/canonical pair is explicitly allowlisted."""
        if not self.alias_allowlist:
            return False
        pair = frozenset((self._raw_team_key(left), self._raw_team_key(right)))
        return pair in self._allowlist_index()

    def _allowlist_index(self) -> dict[frozenset[str], tuple[str, ...]]:
        """Map each normalized unordered pair to the entries that name it.

        Grouping asks this for every candidate pair; re-parsing a thousand-entry
        allowlist on each call made a scan's grouping several times slower.
        The change check is the set's identity and size, not a copy of it:
        copying the allowlist (thousands of entries once the matcher adds the
        canonical forms) on every call cost more than the lookup it guards.
        Callers replace the set (``gate.alias_allowlist = set(...)``) or add to
        it; either one changes the key.

        The values keep the ORIGINAL entry strings, so a `team_identity` record
        can name the exact entry that proved a pairing. Persisting the whole
        allowlist in every allowlisted record made a real cache 218 MB, almost
        all of it duplicate alias text (F1/P0-1).
        """
        snapshot = (id(self.alias_allowlist), len(self.alias_allowlist))
        cached = getattr(self, "_allowlist_cache", None)
        if cached is None or cached[0] != snapshot:
            pairs: dict[frozenset[str], list[str]] = {}
            for entry in self.alias_allowlist:
                parts = {
                    self._raw_team_key(part)
                    for part in entry.split("|")
                    if part.strip()
                }
                if len(parts) == 2:
                    pairs.setdefault(frozenset(parts), []).append(entry)
            index = {
                pair: tuple(sorted(entries)) for pair, entries in pairs.items()
            }
            cached = (snapshot, index)
            self._allowlist_cache = cached
        return cached[1]

    def _allowlist_entries_for_pair(
        self,
        left_raw: str,
        left_normalized: str,
        right_raw: str,
        right_normalized: str,
    ) -> list[str]:
        """Return only the configured entries that name this team pair.

        The gate consults both the raw and the canonical spelling, so both are
        looked up. De-duplication keeps the configured order stable when the
        same entry is reachable through both forms.
        """
        if not self.alias_allowlist:
            return []
        index = self._allowlist_index()
        entries: list[str] = []
        for left, right in (
            (left_raw, right_raw),
            (left_normalized, right_normalized),
        ):
            pair = frozenset((self._raw_team_key(left), self._raw_team_key(right)))
            entries.extend(index.get(pair, ()))
        return list(dict.fromkeys(entries))

    def _proving_allowlist_entries(
        self, a: Match, b: Match, is_swapped: bool
    ) -> list[str]:
        """Return the allowlist entries that proved this pair's two team slots."""
        if not self.alias_allowlist:
            return []
        if is_swapped:
            pairs = (
                (a.home_team, a.home_team_normalized, b.away_team, b.away_team_normalized),
                (a.away_team, a.away_team_normalized, b.home_team, b.home_team_normalized),
            )
        else:
            pairs = (
                (a.home_team, a.home_team_normalized, b.home_team, b.home_team_normalized),
                (a.away_team, a.away_team_normalized, b.away_team, b.away_team_normalized),
            )
        entries: list[str] = []
        for left_raw, left_normalized, right_raw, right_normalized in pairs:
            entries.extend(
                self._allowlist_entries_for_pair(
                    left_raw, left_normalized, right_raw, right_normalized
                )
            )
        return list(dict.fromkeys(entries))

    @staticmethod
    def _link_evidence(m: Match) -> tuple[MatchEvidence, bool]:
        """Return this match's link evidence record and whether it settles the link.

        ``engine.deeplinks.settle_link`` owns the decision, so this method cannot
        disagree with the cache restore or the dashboard counter about whether a
        leg's link is settled. Here the proof input is the match's
        ``deep_link_verified`` flag, which `_apply_deep_link_verifications` set
        from the deep-link store; every other branch is the declaration store's.

        The four cases, in the predicate's order:

        1. ``deep_link_verified`` — a browser check proved the URL opens the
           intended event. Settled; nothing here can pre-empt it.
        2. A dated ``route_pattern_verified`` plus an event id — a path-based
           route the browser proved for sampled events. The feed supplies the id
           for every listing, so the route is deterministic; a book with no
           event id still fails.
        3. The book declares ``supports_event_id: false`` in
           ``config/bookmaker_deeplinks.json`` — it has no per-event route, so
           there is no link to prove. The declaration IS the proof.
        4. The book declares a route it has not proven, or captured a URL or id
           — ``link_unverified``, and it blocks. An empty URL for such a book is
           a capture gap, not an absence. Complete silence is
           ``no_event_link`` and also blocks: an absent declaration is silence,
           and silence is not proof of absence.
        """
        settlement = settle_link(
            m.bookmaker,
            event_id=m.event_id,
            url=m.url,
            proof=m.deep_link_verified,
        )
        return (
            MatchEvidence(
                rule="link_evidence",
                source="rule",
                confidence=1.0 if settlement.settled else 0.0,
                reason=settlement.reason,
            ),
            settlement.settled,
        )

    def evaluate_pair(self, a: Match, b: Match) -> GateResult:
        """Evaluate a pair and return a deterministic status plus evidence."""
        reasons: list[str] = []
        evidence: list[MatchEvidence] = []

        # Sport identity is the outermost hard gate. It is checked before every
        # other proof so no provider id, name or league can ever merge a
        # basketball listing into football (or vice versa).
        if a.sport != b.sport:
            return GateResult(
                status="rejected",
                reasons=["sport_mismatch"],
                evidence=[
                    MatchEvidence(
                        rule="sport_identity",
                        source="rule",
                        confidence=0.0,
                        reason="sport_mismatch",
                    )
                ],
            )

        # Betradar identity. A provider match id is shared across books, so two
        # listings that carry the same non-empty id are the same real match
        # whatever their team or league names say. Two different ids are two
        # different matches and reject outright.
        a_betradar, b_betradar = a.betradar_id or "", b.betradar_id or ""
        same_id = bool(a_betradar and b_betradar and a_betradar == b_betradar)
        different_id = bool(a_betradar and b_betradar and a_betradar != b_betradar)

        # A doubleheader/rematch can have identical names and a shared kickoff.
        # A feed-declared leg is the only safe separator; it is never inferred.
        a_leg, b_leg = (a.leg or "").strip(), (b.leg or "").strip()
        leg_mismatch = bool(a_leg and b_leg and a_leg != b_leg)

        # League identity.
        a_league, b_league = a.league_normalized or "", b.league_normalized or ""
        league_ok = self._league_ok(a_league, b_league, a.sport)
        league_reason = ""
        if same_id:
            league_ok = True
            league_reason = "betradar_id"
        elif not league_ok and self._league_settled_by_teams(a, b):
            league_ok = True
            league_reason = LEAGUE_UNMAPPED_TEAMS_EXACT
        elif not league_ok and self._pooled_division_fixture(a, b):
            league_ok = True
            league_reason = LEAGUE_POOLED_DIVISION_EXACT
        elif (
            not league_ok
            and self.league_resolver is not None
            and self.league_resolver.same_competition(
                a_league,
                b_league,
                a.home_team_source or a.home_team,
                a.away_team_source or a.away_team,
            )
        ):
            league_ok = True
            league_reason = "league_fingerprint"
        if not league_ok:
            reasons.append("league_mismatch")
        evidence.append(
            MatchEvidence(
                rule="league_identity",
                source="rule",
                confidence=1.0 if league_ok else 0.0,
                reason=league_reason,
                league_pair=[a_league, b_league],
            )
        )

        # Kickoff. A shared provider id proves the event even when the two
        # feeds disagree about the clock: measured 2026-11-04, SportPlus and
        # NSoft differed by up to 5h40 on the same Betradar id, and MaxBet's
        # tennis rows were 20 minutes late. The id is issued per event, so the
        # clock cannot make two different matches share it.
        delta = self._kickoff_delta_minutes(a, b)
        kickoff_ok = delta is not None and delta <= self.kickoff_window_minutes
        if same_id:
            kickoff_ok = True
        elif delta is None:
            reasons.append("kickoff_missing")
        elif not kickoff_ok:
            reasons.append("kickoff_delta")
        evidence.append(
            MatchEvidence(
                rule="kickoff",
                source="rule",
                confidence=(
                    1.0
                    if delta is not None and delta <= 5
                    else (0.8 if delta is not None else 0.0)
                ),
                kickoff_delta_minutes=delta,
            )
        )

        # Category identity. SportPlus names a women's EuroCup game only by its
        # group ("GRUPA C"), while NSoft says "Evrokup Ž" and MaxBet says
        # "EuroCup Women"; the shared provider id settles that the event is the
        # same one, so a missing category on one side cannot overrule it.
        a_tags, b_tags = set(a.category_tags or []), set(b.category_tags or [])
        category_ok = a_tags == b_tags
        if same_id:
            category_ok = True
        elif (
            a.sport == sports.TENNIS
            and a_tags != b_tags
            and (a_tags in (set(), {"Women"}) and b_tags in (set(), {"Women"}))
        ):
            # MBet omits the women's marker on ITF events ("ITF Heraklion")
            # while NSoft/MaxBet say "Iraklion Ž" / "ITF W50 Heraklion". Two
            # identical player names at the same minute are one match; unlike
            # a club, a player cannot field a men's and a women's side.
            tennis_teams_ok, _, _ = self._teams_match_details(a, b)
            category_ok = (
                tennis_teams_ok
                and delta is not None
                and delta <= self.kickoff_window_minutes
            )
        if not category_ok:
            reasons.append("category_mismatch")

        # Team identity and orientation.
        teams_ok, is_swapped, team_reason = self._teams_ok(a, b)
        alias_source = self._teams_alias_source(a, b) if teams_ok else ""
        if same_id:
            # The provider id proves the clubs; the names only decide which way
            # round the listing is. A swap inverts 1 and 2, so only real
            # evidence may do it (M8-2):
            #
            #   1. a ledger/allowlist alias pair that proves both team slots in
            #      one orientation — the same proof the non-id path uses;
            #   2. otherwise the whole-fixture name comparison, and only when it
            #      is decisive both in absolute terms and by its margin.
            #
            # Anything else is refused: a split loses one group, while a
            # flipped member prices a 1 as a 2 and invents an arbitrage. The
            # old code refused only on an exact tie, which fuzzy ratios
            # essentially never produce.
            aliased, alias_swapped, _ = self._teams_match_details(a, b)
            if aliased:
                teams_ok = True
                team_reason = "betradar_id"
                is_swapped = alias_swapped
                alias_source = ""
            else:
                direct = fuzz.token_set_ratio(
                    a.home_team_normalized, b.home_team_normalized
                ) + fuzz.token_set_ratio(a.away_team_normalized, b.away_team_normalized)
                swapped = fuzz.token_set_ratio(
                    a.home_team_normalized, b.away_team_normalized
                ) + fuzz.token_set_ratio(a.away_team_normalized, b.home_team_normalized)
                if (
                    max(direct, swapped) < ORIENTATION_MIN_SCORE
                    or abs(direct - swapped) < ORIENTATION_MIN_MARGIN
                ):
                    # The id says "same event", but the names cannot say which
                    # side is home. Pricing a flipped orientation would turn a
                    # 1 into a 2; refuse instead of guessing.
                    teams_ok = False
                    team_reason = "orientation_unresolved"
                    alias_source = ""
                else:
                    teams_ok = True
                    team_reason = "betradar_id"
                    is_swapped = swapped > direct
                    alias_source = ""
        if alias_source and not (league_ok and kickoff_ok and category_ok):
            teams_ok = False
            team_reason = "team_unresolved"

        exact_teams = (
            a.home_team_normalized == b.home_team_normalized
            and a.away_team_normalized == b.away_team_normalized
        )
        if not teams_ok:
            team_source: Literal["rule", "allowlist", "ledger"] = "rule"
            team_confidence = 0.0
            team_evidence_reason = team_reason or "team_unresolved"
        elif same_id:
            team_source = "rule"
            team_confidence = 1.0
            team_evidence_reason = "betradar_id"
        elif alias_source == "ledger":
            team_source = "ledger"
            team_confidence = 1.0
            team_evidence_reason = "swapped" if is_swapped else "ledger_alias"
        elif alias_source == "designator":
            team_source = "rule"
            team_confidence = 1.0
            team_evidence_reason = "swapped" if is_swapped else "club_designator"
        elif alias_source == "abbreviation":
            team_source = "rule"
            team_confidence = 1.0
            team_evidence_reason = "swapped" if is_swapped else "token_abbreviation"
        elif alias_source == "qualifier":
            team_source = "rule"
            team_confidence = 1.0
            team_evidence_reason = "swapped" if is_swapped else "one_sided_qualifier"
        elif alias_source:
            team_source = "allowlist"
            team_confidence = 1.0
            team_evidence_reason = "swapped" if is_swapped else "allowlisted_alias"
        elif exact_teams:
            team_source = "rule"
            team_confidence = 1.0
            team_evidence_reason = "exact"
        else:
            team_source = "rule"
            team_confidence = 1.0
            team_evidence_reason = "swapped" if is_swapped else "exact"

        if not teams_ok:
            reasons.append(team_evidence_reason)
        evidence.append(
            MatchEvidence(
                rule="team_identity",
                source=team_source,
                confidence=team_confidence,
                reason=team_evidence_reason,
                allowlist_entries=(
                    self._proving_allowlist_entries(a, b, is_swapped)
                    if team_source == "allowlist"
                    else []
                ),
                evidence_keys=(
                    [
                        team_alias_key(a.home_team, b.away_team),
                        team_alias_key(a.away_team, b.home_team),
                    ]
                    if team_source == "ledger" and is_swapped
                    else (
                        [
                            team_alias_key(a.home_team, b.home_team),
                            team_alias_key(a.away_team, b.away_team),
                        ]
                        if team_source == "ledger"
                        else []
                    )
                ),
            )
        )

        # Link evidence. A pair is verified only when both sides are settled.
        link_reasons: set[str] = set()
        for m in (a, b):
            link_evidence, settled = self._link_evidence(m)
            # The record is appended either way: a verified group's evidence
            # trail is where a reviewer reads that a link was deliberately
            # absent, so dropping it for the accepted case would erase the only
            # statement of it.
            evidence.append(link_evidence)
            if settled:
                continue
            if link_evidence.reason == "link_unverified":
                link_reasons.add("link_unverified")
            else:
                link_reasons.add("no_event_link")
        reasons.extend(sorted(link_reasons))

        # A pair of different provider ids is a contradiction, not a gap: no
        # name, league or kickoff evidence can make two ids the same event.
        if different_id:
            reasons.append("betradar_mismatch")
        if leg_mismatch:
            reasons.append("leg_mismatch")

        if reasons:
            hard = [reason for reason in reasons if reason in HARD_REJECT_REASONS]
            status: MatchEventStatus = "rejected" if hard else "suggested"
        else:
            status = "verified"
        return GateResult(
            status=status,
            reasons=reasons,
            evidence=evidence,
            is_swapped=is_swapped,
        )

    def _group_team_reference(
        self,
        group_value: str,
        anchor_home_raw: str,
        anchor_home_normalized: str,
        anchor_away_raw: str,
        anchor_away_normalized: str,
    ) -> tuple[str, str]:
        """Resolve a group field to a raw/canonical reference without fuzzy trust."""
        if group_value == anchor_home_normalized:
            return anchor_home_raw, group_value
        if group_value == anchor_away_normalized:
            return anchor_away_raw, group_value
        return group_value, self.normalizer.normalize_team(group_value)

    def _group_team_orientation(
        self,
        match: Match,
        group: MatchGroup,
        anchor: Match,
    ) -> tuple[bool, bool] | None:
        """Check a candidate against the group's canonical team fields."""
        if not group.canonical_home or not group.canonical_away:
            return None

        group_home_raw, group_home_normalized = self._group_team_reference(
            group.canonical_home,
            anchor.home_team,
            anchor.home_team_normalized,
            anchor.away_team,
            anchor.away_team_normalized,
        )
        group_away_raw, group_away_normalized = self._group_team_reference(
            group.canonical_away,
            anchor.home_team,
            anchor.home_team_normalized,
            anchor.away_team,
            anchor.away_team_normalized,
        )

        direct_home_ok, _ = self._team_pair_details(
            match.home_team,
            match.home_team_normalized,
            group_home_raw,
            group_home_normalized,
            match.sport,
        )
        direct_away_ok, _ = self._team_pair_details(
            match.away_team,
            match.away_team_normalized,
            group_away_raw,
            group_away_normalized,
            match.sport,
        )
        if direct_home_ok and direct_away_ok:
            return True, False

        swapped_home_ok, _ = self._team_pair_details(
            match.home_team,
            match.home_team_normalized,
            group_away_raw,
            group_away_normalized,
            match.sport,
        )
        swapped_away_ok, _ = self._team_pair_details(
            match.away_team,
            match.away_team_normalized,
            group_home_raw,
            group_home_normalized,
            match.sport,
        )
        if swapped_home_ok and swapped_away_ok:
            return True, True

        # The canonical reference is resolved through the anchor, so an anchor
        # spelling the candidate cannot be proven against (Betole's "A.
        # Salzburg" beside "Austria Salzburg") must not hide the same proof
        # held by another member. Every accepted member is already in the
        # group's orientation, so any member may prove it — but only while a
        # member actually supports the canonical fields. A canonical value no
        # member holds stays authoritative and keeps the candidate unresolved.
        canonical_supported = any(
            member.home_team_normalized == group.canonical_home
            and member.away_team_normalized == group.canonical_away
            for member in group.matches
        )
        if not canonical_supported:
            return False, False
        orientations: set[bool] = set()
        for member in group.matches:
            direct = self._team_pair_details(
                match.home_team,
                match.home_team_normalized,
                member.home_team,
                member.home_team_normalized,
                match.sport,
                match.home_team_source,
                member.home_team_source,
            )[0] and self._team_pair_details(
                match.away_team,
                match.away_team_normalized,
                member.away_team,
                member.away_team_normalized,
                match.sport,
                match.away_team_source,
                member.away_team_source,
            )[0]
            if direct:
                orientations.add(False)
                continue
            swapped = self._team_pair_details(
                match.home_team,
                match.home_team_normalized,
                member.away_team,
                member.away_team_normalized,
                match.sport,
                match.home_team_source,
                member.away_team_source,
            )[0] and self._team_pair_details(
                match.away_team,
                match.away_team_normalized,
                member.home_team,
                member.home_team_normalized,
                match.sport,
                match.away_team_source,
                member.home_team_source,
            )[0]
            if swapped:
                orientations.add(True)
        if len(orientations) == 1:
            return True, orientations.pop()
        return False, False

    def _group_kickoff_reason(self, match: Match, group: MatchGroup) -> str | None:
        """Return an additional kickoff reason for the group's canonical time.

        The canonical time is the first member's clock, and feeds disagree by a
        few minutes. A candidate that agrees with any already-verified member
        is the same event even when that first clock is slightly further away;
        otherwise a group could reject a listing its own newest member proves.
        """
        if match.kickoff is None:
            return "kickoff_missing" if group.kickoff is not None else None
        if match.sport == sports.FOOTBALL:
            # Football keeps the canonical clock as the single reference.
            if group.kickoff is None:
                return None
            delta = abs(
                (
                    self._as_naive_utc(match.kickoff)
                    - self._as_naive_utc(group.kickoff)
                ).total_seconds()
            ) / 60.0
            return "kickoff_delta" if delta > self.kickoff_window_minutes else None
        deltas = [
            abs(
                (
                    self._as_naive_utc(match.kickoff)
                    - self._as_naive_utc(member.kickoff)
                ).total_seconds()
            ) / 60.0
            for member in group.matches
            if member.kickoff is not None
        ]
        if not deltas:
            if group.kickoff is None:
                return None
            deltas = [
                abs(
                    (
                        self._as_naive_utc(match.kickoff)
                        - self._as_naive_utc(group.kickoff)
                    ).total_seconds()
                ) / 60.0
            ]
        if min(deltas) > self.kickoff_window_minutes:
            return "kickoff_delta"
        return None

    def evaluate(self, match: Match, group: MatchGroup) -> GateResult:
        """Evaluate a match against the canonical fields of an existing group."""
        if not group.matches:
            return GateResult(status="rejected", reasons=["team_unresolved"])

        # Once more at the group boundary: a corrupted or restored group must
        # not accept a listing from another sport.
        group_sports = {member.sport for member in group.matches}
        if match.sport not in group_sports or group.sport != match.sport or len(group_sports) > 1:
            return GateResult(
                status="rejected",
                reasons=["sport_mismatch"],
                evidence=[
                    MatchEvidence(
                        rule="sport_identity",
                        source="rule",
                        confidence=0.0,
                        reason="sport_mismatch",
                    )
                ],
            )

        # A group may hold a member with no provider id, so comparing only to
        # the anchor can miss a conflict between two other members. Check every
        # non-empty id in the group before anything else.
        group_ids = {member.betradar_id for member in group.matches if member.betradar_id}
        if len(group_ids) > 1 or (match.betradar_id and group_ids and match.betradar_id not in group_ids):
            return GateResult(
                status="rejected",
                reasons=["betradar_mismatch"],
                evidence=[
                    MatchEvidence(
                        rule="betradar_identity",
                        source="rule",
                        confidence=0.0,
                        reason="betradar_mismatch",
                    )
                ],
            )

        if match.betradar_id:
            anchor = next(
                (
                    member
                    for member in group.matches
                    if member.betradar_id == match.betradar_id
                ),
                group.matches[0],
            )
        elif match.sport != sports.FOOTBALL:
            # The anchor is one book's spelling, not the group's identity.
            # Pick the member whose clock and league are closest to the
            # candidate, so a split feed clock on the first member cannot
            # reject a listing another member already proves.
            def _distance(member: Match) -> tuple[float, int, int]:
                delta = self._kickoff_delta_minutes(match, member)
                return (
                    delta if delta is not None else float("inf"),
                    0 if member.league_normalized == match.league_normalized else 1,
                    0 if member.category_tags == match.category_tags else 1,
                )

            anchor = min(group.matches, key=_distance)
        else:
            anchor = group.matches[0]
        result = self.evaluate_pair(match, anchor)

        team_proved_by_id = any(
            item.rule == "team_identity" and item.reason == "betradar_id"
            for item in result.evidence
        )

        group_teams = (
            None
            if team_proved_by_id
            else self._group_team_orientation(match, group, anchor)
        )
        if group_teams is not None:
            group_teams_ok, group_is_swapped = group_teams
            # The group orientation is the single reference frame consumed by
            # the matcher when it decides whether to flip a candidate.
            result.is_swapped = group_is_swapped if group_teams_ok else False
            if not group_teams_ok and "team_unresolved" not in result.reasons:
                result.reasons.append("team_unresolved")
            elif group_teams_ok and "orientation_unresolved" in result.reasons:
                # The anchor could not tell the sides apart, but another
                # member of the same provider id can. Use the group frame.
                result.reasons.remove("orientation_unresolved")
                for item in result.evidence:
                    if item.rule == "team_identity":
                        item.confidence = 1.0
                        item.reason = "group_canonical_teams"
                        break
            if group_teams_ok and match.sport != sports.FOOTBALL:
                # A non-football group proves the fixture by its teams. A
                # competition spelling that differs from the anchor's cannot
                # contradict that proof ("WTA 125K Luanda, Doubles" beside
                # "Luanda, dublovi Ž").
                if "league_mismatch" in result.reasons:
                    result.reasons.remove("league_mismatch")
                    for item in result.evidence:
                        if item.rule == "league_identity" and item.confidence < 1.0:
                            item.confidence = 1.0
                            item.reason = "group_canonical_teams"
                            break

        # The canonical group kickoff is one book's clock. A shared provider id
        # already proved the event against the anchor, so a different clock in
        # the group cannot re-open the kickoff gate.
        same_provider = bool(match.betradar_id and match.betradar_id in group_ids)
        if not same_provider:
            group_kickoff_reason = self._group_kickoff_reason(match, group)
            if group_kickoff_reason and group_kickoff_reason not in result.reasons:
                result.reasons.append(group_kickoff_reason)
            elif group_kickoff_reason is None and "kickoff_delta" in result.reasons:
                # The anchor's clock was outside the window, but another
                # already-verified member's clock is inside it. The group's own
                # proof wins over the anchor alone.
                result.reasons.remove("kickoff_delta")
                for item in result.evidence:
                    if item.rule == "kickoff" and item.confidence < 1.0:
                        item.confidence = 1.0
                        item.reason = "group_member_kickoff"
                        break

        # The anchor is one book's spelling, not the group's identity. A group
        # can hold "germany, bundesliga" from one book and "bundesliga" from
        # seven others; the canonical league is the group's answer. When the
        # candidate agrees with that canonical league, an anchor-only mismatch
        # must not survive as a hard reject: doing so dropped valid listings
        # from groups that already carried the same competition.
        match_league = match.league_normalized or ""
        group_league = group.league or ""
        # Compare with every member's league, not only the canonical one: a
        # group can be anchored by a book whose league spelling never became
        # canonical (Betole's "germany, bundesliga" beside seven "bundesliga"
        # listings). Matching any member is the same evidence the group itself
        # rests on.
        group_leagues = {
            member.league_normalized
            for member in group.matches
            if member.league_normalized
        }
        # The canonical field is authoritative only while a member actually
        # supports it. A test or a corrupted group can set a canonical league
        # no member holds; that must not become a licence to accept every
        # member's league spelling.
        canonical_league_supported = bool(
            group_league
            and (
                group_league in group_leagues
                or any(self._league_ok(group_league, league, match.sport) for league in group_leagues)
            )
        )
        league_references = (
            group_leagues if canonical_league_supported else ({group_league} if group_league else set())
        )
        group_league_settles = bool(
            match_league
            and any(
                match_league == league or self._league_ok(match_league, league, match.sport)
                for league in league_references
            )
        )
        if group_league_settles:
            for item in result.evidence:
                if item.rule == "league_identity" and item.confidence < 1.0:
                    item.confidence = 1.0
                    item.reason = "group_canonical_league"
                    item.league_pair = [match_league, group_league]
                    break
            if "league_mismatch" in result.reasons:
                result.reasons.remove("league_mismatch")

        # A team spelling can fail against the anchor for the same reason: the
        # anchor says "RB Leipzig", the candidate says "Leipzig", and the pair
        # check refuses because the anchor's league already failed. The group's
        # canonical teams are the stronger reference, so an orientation proved
        # against them clears that derived failure.
        if group_teams is not None and group_teams[0] and "team_unresolved" in result.reasons:
            result.reasons.remove("team_unresolved")
            for item in result.evidence:
                if item.rule == "team_identity" and item.confidence < 1.0:
                    item.confidence = 1.0
                    item.reason = "group_canonical_teams"
                    break

        league_settled = group_league_settles or team_proved_by_id or any(
            item.rule == "league_identity"
            and item.reason in (LEAGUE_UNMAPPED_TEAMS_EXACT, LEAGUE_POOLED_DIVISION_EXACT)
            for item in result.evidence
        )
        # SR11-10: a pooled id may bridge to one division, never to two. A
        # candidate whose division differs from a division already in the group
        # is a contradiction, whatever the anchor said.
        match_pool = self._pool_of_division.get(match_league)
        if match_pool is not None and any(
            self._pool_of_division.get(league) == match_pool and league != match_league
            for league in group_leagues
        ):
            if "league_mismatch" not in result.reasons:
                result.reasons.append("league_mismatch")
        if group.league and not league_settled:
            if (
                match_league
                and match_league != group.league
                and not self._league_ok(match_league, group.league, match.sport)
                and (self._is_mapped_league(match_league) and self._is_mapped_league(group.league))
            ):
                if "league_mismatch" not in result.reasons:
                    result.reasons.append("league_mismatch")

        hard = [reason for reason in result.reasons if reason in HARD_REJECT_REASONS]
        if hard:
            result.status = "rejected"
        elif result.reasons:
            result.status = "suggested"
        else:
            result.status = "verified"
        return result
