//! Deterministic candidate generation and match grouping.
//!
//! Ported from `engine/matcher.py`. Confidence only ranks candidates: a group is
//! returned only after the certainty gate verifies every accepted addition and
//! the group contains at least two independent price sources.

use crate::arbitrage::flip_ah_label;
use crate::candidates::CandidateMatcher;
use crate::certainty::{
    alias_allowlist_from_config, equivalences_from_config, CertaintyGate, GateResult,
};
use crate::config::Config;
use crate::evidence::{league_equivalence_key, MappingLedger};
use crate::guards::MeasuredTwins;
use crate::models::{Match, MatchEvidence, MatchGroup};
use crate::name_identity::{self, is_python_whitespace, raw_team_key};
use crate::normalizer::{
    canonical_team_name, canonicalize_fixture, TeamNormalizer, GENERIC_LEAGUES,
    RESERVE_AGE_COMPETITIONS,
};
use crate::sports::{self, FOOTBALL, TENNIS};
use crate::time::{format_naive_iso, parse_timestamp};
use chrono::Duration;
use fancy_regex::Regex;
use rustc_hash::FxHashMap;
use serde_json::{Map, Value};
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, LazyLock};
use std::time::Instant;

/// The subset of the certainty gate used by candidate generation.
///
/// Keeping this as a trait preserves the Python test seam where `matcher.gate`
/// is replaced by a rule-driven gate. Production construction always installs
/// [`CertaintyGate`]; a replacement can narrow or refuse candidates but cannot
/// turn a fuzzy score into a verified identity by itself.
pub trait MatchGate: Send + Sync {
    /// Erased concrete gate access for diagnostics and rule-gate test doubles.
    fn as_any(&self) -> &dyn std::any::Any;
    fn evaluate(&self, match_row: &Match, group: &MatchGroup) -> GateResult;
    fn is_allowlisted(&self, left: &str, right: &str) -> bool;
    fn ledger_alias(&self, left: &str, right: &str, left_source: &str, right_source: &str) -> bool;
    fn is_mapped_league(&self, league: &str) -> bool;
    fn pooled_pair(&self, left: &str, right: &str) -> bool;
    fn pooled_partners(&self, league: &str) -> BTreeSet<String>;
    fn alias_allowlist_mut(&mut self) -> &mut BTreeSet<String>;
}

impl MatchGate for CertaintyGate {
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }

    fn evaluate(&self, match_row: &Match, group: &MatchGroup) -> GateResult {
        CertaintyGate::evaluate(self, match_row, group)
    }

    fn is_allowlisted(&self, left: &str, right: &str) -> bool {
        CertaintyGate::is_allowlisted(self, left, right)
    }

    fn ledger_alias(&self, left: &str, right: &str, left_source: &str, right_source: &str) -> bool {
        CertaintyGate::ledger_alias(self, left, right, left_source, right_source)
    }

    fn is_mapped_league(&self, league: &str) -> bool {
        CertaintyGate::is_mapped_league(self, league)
    }

    fn pooled_pair(&self, left: &str, right: &str) -> bool {
        CertaintyGate::pooled_pair(self, left, right)
    }

    fn pooled_partners(&self, league: &str) -> BTreeSet<String> {
        CertaintyGate::pooled_partners(self, league)
    }

    fn alias_allowlist_mut(&mut self) -> &mut BTreeSet<String> {
        &mut self.alias_allowlist
    }
}

static SIDE_SUFFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?: (?:U\d{2}|Youth))?(?: II)?(?: \(W\))?$")
        .expect("the side-suffix pattern is valid")
});

type SimilarityKey = [u32; 6];
type TeamReference<'a> = (
    &'a str, // group home normalized
    &'a str, // group home raw
    &'a str, // group away normalized
    &'a str, // group away raw
    &'a str, // group home source
    &'a str, // group away source
);
type LeagueKey = (String, String);
type WindowIndex = BTreeMap<LeagueKey, BTreeMap<Option<i64>, Vec<usize>>>;

/// One grouping pass's similarity memo.
///
/// The names are interned to ids first, so a cache hit is a fixed-size key
/// lookup with no allocation: the scorer asks the same name pairs hundreds of
/// thousands of times per scan.
#[derive(Default)]
struct SimilarityPass {
    memo: FxHashMap<SimilarityKey, f64>,
    interner: FxHashMap<String, u32>,
    /// Prepared identity facts per interned name. The same club is compared
    /// against many opponents, so caching the fold, marker mask, sorted set and
    /// acronym leaves only the pair walk and one fuzzy ratio to run.
    profiles: FxHashMap<u32, Arc<name_identity::IdentityProfile>>,
}

impl SimilarityPass {
    fn intern(&mut self, name: &str) -> u32 {
        if let Some(id) = self.interner.get(name) {
            return *id;
        }
        let id = self.interner.len() as u32;
        self.interner.insert(name.to_owned(), id);
        id
    }

    fn profile_of(&mut self, name: &str) -> Arc<name_identity::IdentityProfile> {
        let id = self.intern(name);
        if let Some(hit) = self.profiles.get(&id) {
            return hit.clone();
        }
        let value = Arc::new(name_identity::IdentityProfile::new(name));
        self.profiles.insert(id, value.clone());
        value
    }
}

/// Groups normalized listings into real-world events.
///
/// Construction is explicit and never reads operator runtime state:
///
/// ```ignore
/// MatchMatcher::new(config, ledger, aliases, equivalences, measured_twins)
/// ```
///
/// * `config` supplies thresholds, book ranks, sport normalization and price
///   sources. Books absent from capabilities retain their own name as source.
/// * `ledger` is optional shared machine evidence (`None` means no learned
///   aliases or league equivalences).
/// * `aliases` contains raw `left|right` allowlist entries. Canonical and
///   bare-`B` reserve forms are derived exactly as in Python.
/// * `equivalences` contains reviewed `(left, right)` league-id pairs; either
///   direction authorizes the same candidate relation.
/// * `measured_twins` is an optional book-to-price-source override map. `None`
///   uses capabilities alone. A per-call override is available through
///   [`MatchMatcher::group_matches_with_measured_twins`].
pub struct MatchMatcher {
    config: Config,
    normalizer: Arc<TeamNormalizer>,
    deeplinks: Arc<crate::deeplinks::Deeplinks>,
    ledger: Option<Arc<MappingLedger>>,
    equivalences: BTreeSet<(String, String)>,
    alias_partners: BTreeMap<String, BTreeSet<String>>,
    /// Replaceable to preserve the Python rule-gate test seam.
    pub gate: Box<dyn MatchGate>,
    measured_twins: Option<MeasuredTwins>,
    team_match_ratio: f64,
    group_min_confidence: f64,
    kickoff_window_minutes: f64,
    /// Present only for the duration of one grouping call.
    similarity_memo: RefCell<Option<SimilarityPass>>,
    /// Sub-phase clocks and work counters for the last grouping call. Run
    /// metadata only: no grouping decision reads it.
    profile: RefCell<GroupProfile>,
}

/// Where one grouping call spends its time, and how much work it does.
///
/// The durations overlap where one phase calls another (`main` contains
/// `candidate`/`score`/`gate`); the counters say how often the inner work ran.
#[derive(Debug, Default)]
struct GroupProfile {
    pub normalize_ms: f64,
    pub order_ms: f64,
    pub main_ms: f64,
    pub repair_ms: f64,
    pub merge_ms: f64,
    /// Collecting candidate group indices from the league/date/team indexes.
    pub candidate_index_ms: f64,
    /// `calculate_confidence` over the collected candidates.
    pub score_ms: f64,
    /// Every `MatchGate::evaluate` call in the three passes.
    pub gate_ms: f64,
    pub confidence_calls: u64,
    pub confidence_scored: u64,
    pub gate_calls: u64,
    pub scored_candidates: u64,
    pub similarity_hits: u64,
    pub similarity_misses: u64,
    /// Time inside the memoised similarity closure (hits and misses).
    pub similarity_ms: f64,
    pub known_offered: u64,
    pub known_verified: u64,
}

impl GroupProfile {
    fn to_value(&self) -> Value {
        serde_json::json!({
            "normalize": self.normalize_ms,
            "order": self.order_ms,
            "main": self.main_ms,
            "repair": self.repair_ms,
            "merge": self.merge_ms,
            "candidate_index": self.candidate_index_ms,
            "score": self.score_ms,
            "gate": self.gate_ms,
            "confidence_calls": self.confidence_calls,
            "confidence_scored": self.confidence_scored,
            "gate_calls": self.gate_calls,
            "scored_candidates": self.scored_candidates,
            "similarity_hits": self.similarity_hits,
            "similarity_misses": self.similarity_misses,
            "similarity": self.similarity_ms,
            "known_offered": self.known_offered,
            "known_verified": self.known_verified,
        })
    }
}

/// Below this many rows the scoped normalization threads cost more than they save.
const PARALLEL_ROW_MIN: usize = 256;

/// Normalize one listing. Pure in `(normalizer, match_row)`: the row loop is
/// the only part of normalization that can run on several threads.
fn augment_match(normalizer: &TeamNormalizer, match_row: &mut Match) {
    let normalized_sport = sports::normalize_sport(&match_row.sport);
    if !normalized_sport.is_empty() {
        match_row.sport = normalized_sport;
    } else if match_row.sport.is_empty() {
        match_row.sport = FOOTBALL.to_owned();
    }

    let source_home = if match_row.home_team_source.is_empty() {
        match_row.home_team.clone()
    } else {
        match_row.home_team_source.clone()
    };
    let source_away = if match_row.away_team_source.is_empty() {
        match_row.away_team.clone()
    } else {
        match_row.away_team_source.clone()
    };

    if match_row.sport != FOOTBALL {
        let home = sports::clean_team(&match_row.sport, &source_home);
        let away = sports::clean_team(&match_row.sport, &source_away);
        match_row.home_team_source = if home != source_home {
            source_home.clone()
        } else {
            String::new()
        };
        match_row.away_team_source = if away != source_away {
            source_away.clone()
        } else {
            String::new()
        };
        match_row.home_team = home;
        match_row.away_team = away;
        match_row.league_normalized = sports::clean_league(&match_row.sport, &match_row.league);
        match_row.country_normalized = normalizer.normalize_country(&match_row.country);
        match_row.home_team_normalized = name_identity::normalize(&match_row.home_team);
        match_row.away_team_normalized = name_identity::normalize(&match_row.away_team);
        match_row.category_tags = normalizer
            .detect_special_category(&format!("{source_home} {source_away} {}", match_row.league));
        return;
    }

    match_row.league_normalized = normalizer.normalize_league(&match_row.league);
    let fixture = canonicalize_fixture(
        &source_home,
        &source_away,
        &match_row.league,
        &match_row.bookmaker,
        RESERVE_AGE_COMPETITIONS.contains(&match_row.league_normalized.as_str()),
    );
    match_row.home_team_source = if fixture.home != source_home {
        source_home
    } else {
        String::new()
    };
    match_row.away_team_source = if fixture.away != source_away {
        source_away
    } else {
        String::new()
    };
    match_row.home_team = fixture.home;
    match_row.away_team = fixture.away;
    match_row.country_normalized = normalizer.normalize_country(&match_row.country);
    match_row.home_team_normalized = normalizer.normalize_team(&match_row.home_team);
    match_row.away_team_normalized = normalizer.normalize_team(&match_row.away_team);
    match_row.category_tags = fixture.tags;
}

impl MatchMatcher {
    /// Build a matcher from already-loaded configuration and operator evidence.
    pub fn new(
        config: &Config,
        ledger: Option<Arc<MappingLedger>>,
        aliases: impl IntoIterator<Item = String>,
        equivalences: impl IntoIterator<Item = (String, String)>,
        measured_twins: Option<MeasuredTwins>,
    ) -> Self {
        let equivalences: BTreeSet<(String, String)> = equivalences.into_iter().collect();
        let mut allowlist = BTreeSet::new();
        let mut alias_partners: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();

        let entries = aliases.into_iter().collect::<Vec<_>>();
        // The canonical and reserve spellings are pure functions of one name,
        // and the reviewed allowlist reuses each club in several entries.
        let mut spellings: BTreeMap<&str, (String, String)> = BTreeMap::new();
        for entry in &entries {
            if entry.matches('|').count() != 1 {
                continue;
            }
            for name in entry
                .split('|')
                .map(|part| part.trim_matches(is_python_whitespace))
            {
                if name.is_empty() || spellings.contains_key(name) {
                    continue;
                }
                spellings.insert(
                    name,
                    (
                        canonical_team_name(name, false),
                        canonical_team_name(name, true),
                    ),
                );
            }
        }
        for entry in &entries {
            if entry.matches('|').count() != 1 {
                continue;
            }
            let mut parts = entry.split('|');
            let left = parts
                .next()
                .unwrap_or_default()
                .trim_matches(is_python_whitespace);
            let right = parts
                .next()
                .unwrap_or_default()
                .trim_matches(is_python_whitespace);
            if left.is_empty() || right.is_empty() {
                continue;
            }

            let raw = (left.to_owned(), right.to_owned());
            allowlist.insert(format!("{left}|{right}"));
            let canonical = match (spellings.get(left), spellings.get(right)) {
                (Some(left), Some(right)) => (left.0.clone(), right.0.clone()),
                _ => (
                    canonical_team_name(left, false),
                    canonical_team_name(right, false),
                ),
            };
            if !canonical.0.is_empty() && !canonical.1.is_empty() && canonical != raw {
                allowlist.insert(format!("{}|{}", canonical.0, canonical.1));
            }
            let reserve = (
                spellings
                    .get(left)
                    .map_or_else(|| canonical_team_name(left, true), |item| item.1.clone()),
                spellings
                    .get(right)
                    .map_or_else(|| canonical_team_name(right, true), |item| item.1.clone()),
            );
            if !reserve.0.is_empty()
                && !reserve.1.is_empty()
                && reserve != canonical
                && reserve != raw
            {
                allowlist.insert(format!("{}|{}", reserve.0, reserve.1));
            }
            if canonical == raw {
                alias_partners
                    .entry(raw_team_key(left))
                    .or_default()
                    .insert(right.to_owned());
                alias_partners
                    .entry(raw_team_key(right))
                    .or_default()
                    .insert(left.to_owned());
            }
        }

        // One normalizer and one deep-link declaration set for the whole scan:
        // the matcher, its gate and the review-candidate gates all read them.
        let normalizer = Arc::new(TeamNormalizer::new(config));
        let deeplinks = Arc::new(crate::deeplinks::Deeplinks::new(config));
        let gate = CertaintyGate::new_with_shared(
            config,
            normalizer.clone(),
            deeplinks.clone(),
            allowlist,
            equivalences.clone(),
            ledger.clone(),
            config.capabilities.thresholds.verified_kickoff_minutes,
        );
        Self {
            config: config.clone(),
            normalizer,
            deeplinks,
            ledger,
            equivalences,
            alias_partners,
            gate: Box::new(gate),
            measured_twins,
            team_match_ratio: config.capabilities.thresholds.team_match_min_percent / 100.0,
            group_min_confidence: config.capabilities.thresholds.group_min_confidence_percent
                / 100.0,
            kickoff_window_minutes: config.capabilities.thresholds.kickoff_window_minutes,
            similarity_memo: RefCell::new(None),
            profile: RefCell::new(GroupProfile::default()),
        }
    }

    /// The sub-phase split of the last [`MatchMatcher::group_matches`] call.
    pub fn group_profile(&self) -> Value {
        self.profile.borrow().to_value()
    }

    /// Gate one candidate, accumulating its duration in the group profile.
    fn gate_evaluate(&self, match_row: &Match, group: &MatchGroup) -> GateResult {
        let started = Instant::now();
        let result = self.gate.evaluate(match_row, group);
        let mut profile = self.profile.borrow_mut();
        profile.gate_ms += started.elapsed().as_secs_f64() * 1000.0;
        profile.gate_calls += 1;
        result
    }

    /// Load the shipped alias/equivalence declarations from `config`. A map
    /// supplies measured price-source overrides; an empty map or `None` uses
    /// capabilities alone.
    pub fn from_config(
        config: &Config,
        ledger: Option<Arc<MappingLedger>>,
        measured_twins: impl Into<Option<MeasuredTwins>>,
    ) -> Self {
        Self::new(
            config,
            ledger,
            alias_allowlist_from_config(config),
            equivalences_from_config(config),
            measured_twins.into(),
        )
    }

    /// The read-only machine ledger used by candidate diagnostics.
    ///
    /// The current `CandidateMatcher` trait keeps the ledger as an explicit
    /// collector argument; this accessor serves pipeline callers without
    /// granting candidate discovery any inherited trust.
    pub fn candidate_ledger(&self) -> Option<&MappingLedger> {
        self.ledger.as_deref()
    }

    /// Enrich every listing in place. Running this twice is idempotent.
    ///
    /// Rows are independent and the normalizer is read-only, so a large scan
    /// splits the row loop across scoped threads. The alias side-suffix pass
    /// still runs once, after the rows are enriched.
    pub fn normalize_matches(&mut self, matches: &mut [Match]) {
        let normalizer = self.normalizer.clone();
        let threads = std::thread::available_parallelism().map_or(1, |value| value.get());
        if threads > 1 && matches.len() >= PARALLEL_ROW_MIN {
            let chunk_size = matches.len().div_ceil(threads);
            std::thread::scope(|scope| {
                for chunk in matches.chunks_mut(chunk_size) {
                    let normalizer = &normalizer;
                    scope.spawn(move || {
                        for match_row in chunk {
                            augment_match(normalizer, match_row);
                        }
                    });
                }
            });
        } else {
            for match_row in &mut *matches {
                augment_match(&normalizer, match_row);
            }
        }
        self.extend_aliases_to_sides(matches);
    }

    fn extend_aliases_to_sides(&mut self, matches: &[Match]) {
        if self.alias_partners.is_empty() {
            return;
        }
        for match_row in matches {
            for name in [&match_row.home_team, &match_row.away_team] {
                let Some(hit) = SIDE_SUFFIX
                    .find(name)
                    .expect("the side-suffix pattern is valid")
                else {
                    continue;
                };
                let suffix = hit.as_str();
                if suffix.is_empty() || hit.start() == 0 {
                    continue;
                }
                let base = &name[..hit.start()];
                if let Some(partners) = self.alias_partners.get(&raw_team_key(base)) {
                    for partner in partners {
                        self.gate
                            .alias_allowlist_mut()
                            .insert(format!("{base}{suffix}|{partner}{suffix}"));
                    }
                }
            }
        }
    }

    /// Group listings and return only verified, independently priced groups.
    pub fn group_matches(&mut self, matches: &mut [Match]) -> Vec<MatchGroup> {
        self.group_matches_with_measured_twins(matches, None)
    }

    /// Group with a per-call price-source override. `None` uses the constructor's
    /// measured-twins map; `Some` replaces it for this call only.
    pub fn group_matches_with_measured_twins(
        &mut self,
        matches: &mut [Match],
        measured_twins: Option<MeasuredTwins>,
    ) -> Vec<MatchGroup> {
        if matches.is_empty() {
            return Vec::new();
        }
        *self.profile.borrow_mut() = GroupProfile::default();
        *self.similarity_memo.borrow_mut() = Some(SimilarityPass::default());
        let result = self.group_matches_inner(matches, measured_twins.as_ref());
        *self.similarity_memo.borrow_mut() = None;
        result
    }

    fn group_matches_inner(
        &mut self,
        matches: &mut [Match],
        measured_twins: Option<&MeasuredTwins>,
    ) -> Vec<MatchGroup> {
        let started = Instant::now();
        self.normalize_matches(matches);
        self.profile.borrow_mut().normalize_ms = started.elapsed().as_secs_f64() * 1000.0;
        let started = Instant::now();
        let mut ordered: Vec<(bool, ProcessingOrderKey, Match)> = matches
            .iter()
            .cloned()
            .map(|match_row| {
                let open = self.is_open(&match_row);
                let key = self.processing_order_key(&match_row);
                (open, key, match_row)
            })
            .collect();
        ordered.sort_by(|left, right| left.0.cmp(&right.0).then_with(|| left.1.cmp(&right.1)));
        self.profile.borrow_mut().order_ms = started.elapsed().as_secs_f64() * 1000.0;
        let started = Instant::now();

        let mut state = GroupingState::default();
        for (_, _, match_row) in ordered {
            let known = state.known_candidate_for(&match_row);
            let known_index = known.map(|candidate| candidate.group_index);
            let mut accepted = false;
            if let Some(candidate) = known {
                self.profile.borrow_mut().known_offered += 1;
                let gate_result =
                    self.gate_evaluate(&match_row, &state.groups[candidate.group_index]);
                if gate_result.status == crate::certainty::VERIFIED {
                    self.profile.borrow_mut().known_verified += 1;
                    state.accept_into_group(
                        self,
                        &match_row,
                        candidate.group_index,
                        candidate.confidence,
                        gate_result,
                    );
                    accepted = true;
                }
            }
            if !accepted {
                // The known group was gated above; this is the rest, best first.
                for candidate in state.candidate_groups_for(self, &match_row, false) {
                    if Some(candidate.group_index) == known_index {
                        continue;
                    }
                    let gate_result =
                        self.gate_evaluate(&match_row, &state.groups[candidate.group_index]);
                    if gate_result.status == crate::certainty::VERIFIED {
                        state.accept_into_group(
                            self,
                            &match_row,
                            candidate.group_index,
                            candidate.confidence,
                            gate_result,
                        );
                        accepted = true;
                        break;
                    }
                }
            }
            if !accepted {
                state.register_group(self, match_row);
            }
        }
        self.profile.borrow_mut().main_ms = started.elapsed().as_secs_f64() * 1000.0;
        let started = Instant::now();

        // One repair pass over the listings that were alone before their proof
        // arrived. The snapshot is intentional: there is no fixed-point loop.
        let lone_groups: Vec<usize> = state
            .groups
            .iter()
            .enumerate()
            .filter_map(|(index, group)| (group.matches.len() == 1).then_some(index))
            .collect();
        for lone in lone_groups {
            let match_row = state.groups[lone].matches[0].clone();
            for candidate in state.candidate_groups_for(self, &match_row, true) {
                let target = candidate.group_index;
                if target == lone || state.groups[target].matches.len() < 2 {
                    continue;
                }
                let gate_result = self.gate_evaluate(&match_row, &state.groups[target]);
                if gate_result.status == crate::certainty::VERIFIED {
                    state.groups[lone].matches.clear();
                    state.accept_into_group(
                        self,
                        &match_row,
                        target,
                        candidate.confidence,
                        gate_result,
                    );
                    break;
                }
            }
        }
        self.profile.borrow_mut().repair_ms = started.elapsed().as_secs_f64() * 1000.0;
        let started = Instant::now();

        // One whole-group merge pass, smallest groups first. Every listing must
        // verify before any listing moves, and each is gated again as it is added.
        let book_count = matches
            .iter()
            .map(|match_row| match_row.bookmaker.as_str())
            .collect::<BTreeSet<_>>()
            .len();
        let max_small = book_count / 2;
        let mut small_groups: Vec<usize> = state
            .groups
            .iter()
            .enumerate()
            .filter_map(|(index, group)| {
                (2 <= group.matches.len() && group.matches.len() <= max_small).then_some(index)
            })
            .collect();
        small_groups.sort_by(|left, right| {
            state.groups[*left]
                .matches
                .len()
                .cmp(&state.groups[*right].matches.len())
                .then_with(|| left.cmp(right))
        });

        for small in small_groups {
            let small_len = state.groups[small].matches.len();
            if !(2 <= small_len && small_len <= max_small) {
                continue;
            }
            let small_books = state.group_books.get(&small).cloned().unwrap_or_default();
            let mut targets = Vec::new();
            let mut seen_targets = BTreeSet::from([small]);
            for member in &state.groups[small].matches {
                for candidate in state.candidate_groups_for(self, member, true) {
                    let target = candidate.group_index;
                    if !seen_targets.insert(target) {
                        continue;
                    }
                    let target_group = &state.groups[target];
                    let target_books = state.group_books.get(&target).cloned().unwrap_or_default();
                    if target_group.matches.len() >= small_len
                        && target_group.status == crate::certainty::VERIFIED
                        && small_books.is_disjoint(&target_books)
                    {
                        targets.push(target);
                    }
                }
            }

            for target in targets {
                let members = state.groups[small].matches.clone();
                if !members.iter().all(|member| {
                    self.gate_evaluate(member, &state.groups[target]).status
                        == crate::certainty::VERIFIED
                }) {
                    continue;
                }
                let mut remaining = Vec::new();
                for member in members {
                    let gate_result = self.gate_evaluate(&member, &state.groups[target]);
                    if gate_result.status == crate::certainty::VERIFIED {
                        state.accept_into_group(self, &member, target, 1.0, gate_result);
                    } else {
                        remaining.push(member);
                    }
                }
                state.groups[small].matches = remaining;
                let remaining_books: BTreeSet<String> = state.groups[small]
                    .matches
                    .iter()
                    .map(|member| member.bookmaker.clone())
                    .collect();
                if remaining_books.len() < 2 {
                    state.groups[small].status = crate::certainty::SUGGESTED.to_owned();
                }
                state.group_books.insert(small, remaining_books);
                break;
            }
        }
        self.profile.borrow_mut().merge_ms = started.elapsed().as_secs_f64() * 1000.0;

        let effective_twins = measured_twins.or(self.measured_twins.as_ref());
        state
            .groups
            .into_iter()
            .filter(|group| {
                group.status == crate::certainty::VERIFIED
                    && !group.matches.is_empty()
                    && self.distinct_price_sources(group, effective_twins) >= 2
            })
            .collect()
    }

    fn distinct_price_sources(
        &self,
        group: &MatchGroup,
        measured_twins: Option<&MeasuredTwins>,
    ) -> usize {
        group
            .matches
            .iter()
            .map(|member| {
                measured_twins
                    .and_then(|twins| twins.get(&member.bookmaker))
                    .cloned()
                    .unwrap_or_else(|| self.config.capabilities.price_source(&member.bookmaker))
            })
            .collect::<BTreeSet<_>>()
            .len()
    }

    fn is_open(&self, match_row: &Match) -> bool {
        self.open_name(if match_row.league_normalized.is_empty() {
            &match_row.league
        } else {
            &match_row.league_normalized
        })
    }

    fn open_name(&self, league: &str) -> bool {
        GENERIC_LEAGUES.contains(&league) || !self.gate.is_mapped_league(league)
    }

    fn processing_order_key(&self, match_row: &Match) -> ProcessingOrderKey {
        let kickoff = match_row
            .kickoff
            .as_deref()
            .and_then(parse_timestamp)
            .map(format_naive_iso);
        ProcessingOrderKey {
            sport: match_row.sport.clone(),
            missing_provider: u8::from(
                match_row.sport != FOOTBALL && match_row.betradar_id.is_empty(),
            ),
            league_normalized: match_row.league_normalized.clone(),
            kickoff_missing: kickoff.is_none(),
            kickoff: kickoff.unwrap_or_default(),
            book_rank: self.config.capabilities.book_rank(&match_row.bookmaker),
            bookmaker: match_row.bookmaker.clone(),
            home_team_normalized: match_row.home_team_normalized.clone(),
            away_team_normalized: match_row.away_team_normalized.clone(),
            event_id: match_row.event_id.clone(),
            home_team: match_row.home_team.clone(),
            away_team: match_row.away_team.clone(),
            league: match_row.league.clone(),
            url: match_row.url.clone(),
        }
    }

    /// One memoisable name-pair score: the reviewed-allowlist / ledger proof
    /// first, then the identity ratio on the effective spellings.
    #[allow(clippy::too_many_arguments)]
    fn similarity_value(
        &self,
        pass: Option<&mut SimilarityPass>,
        raw: &str,
        normalized: &str,
        group_normalized: &str,
        group_raw: &str,
        source: &str,
        group_source: &str,
    ) -> f64 {
        if !group_raw.is_empty()
            && (self.gate.is_allowlisted(raw, group_raw)
                || self.gate.is_allowlisted(normalized, group_normalized)
                || self.gate.ledger_alias(raw, group_raw, source, group_source))
        {
            return 1.0;
        }
        let left = if raw.is_empty() { normalized } else { raw };
        let right = if group_raw.is_empty() {
            group_normalized
        } else {
            group_raw
        };
        match pass {
            Some(pass) => {
                let left_profile = pass.profile_of(left);
                let right_profile = pass.profile_of(right);
                name_identity::similarity_profiles(&left_profile, &right_profile)
            }
            None => name_identity::similarity(left, right),
        }
    }

    /// Confidence (0..1) that a listing belongs to a group, plus the scorer's
    /// suggested orientation. This never verifies identity; the gate still does.
    pub fn calculate_confidence(&self, match_row: &Match, group: &MatchGroup) -> (f64, bool) {
        let started = Instant::now();
        let result = self.calculate_confidence_inner(match_row, group);
        let mut profile = self.profile.borrow_mut();
        profile.confidence_calls += 1;
        profile.score_ms += started.elapsed().as_secs_f64() * 1000.0;
        result
    }

    fn calculate_confidence_inner(&self, match_row: &Match, group: &MatchGroup) -> (f64, bool) {
        if match_row.sport != group.sport
            || group
                .matches
                .iter()
                .any(|member| member.sport != match_row.sport)
        {
            return (0.0, false);
        }

        let match_league = match_row.league_normalized.as_str();
        let group_league = group.league.as_str();
        let match_tags = category_set(match_row);
        let group_tags = group.matches.first().map(category_set).unwrap_or_default();
        if match_tags != group_tags {
            let tennis_women_gap = match_row.sport == TENNIS
                && (match_tags.is_empty() || match_tags == BTreeSet::from(["Women"]))
                && (group_tags.is_empty() || group_tags == BTreeSet::from(["Women"]));
            if !tennis_women_gap {
                return (0.0, false);
            }
        }

        let leagues_known = !self.open_name(match_league) && !self.open_name(group_league);
        if !match_league.is_empty()
            && !group_league.is_empty()
            && leagues_known
            && match_league != group_league
            && !self
                .equivalences
                .contains(&(match_league.to_owned(), group_league.to_owned()))
            && !self
                .equivalences
                .contains(&(group_league.to_owned(), match_league.to_owned()))
            && !self.ledger.as_ref().is_some_and(|ledger| {
                ledger.is_accepted(
                    "league_equivalence",
                    &league_equivalence_key(match_league, group_league),
                )
            })
            && !self.gate.pooled_pair(match_league, group_league)
        {
            return (0.0, false);
        }

        let match_country = match_row
            .country_normalized
            .trim_matches(is_python_whitespace)
            .to_lowercase();
        let group_country = group
            .matches
            .first()
            .map(|member| {
                member
                    .country_normalized
                    .trim_matches(is_python_whitespace)
                    .to_lowercase()
            })
            .unwrap_or_default();
        if !match_country.is_empty()
            && !group_country.is_empty()
            && match_country != group_country
            && !leagues_known
        {
            return (0.0, false);
        }

        let match_time = match_row.kickoff.as_deref().and_then(parse_timestamp);
        let group_time = group.kickoff.as_deref().and_then(parse_timestamp);
        let mut time_score = 1.0;
        if let (Some(match_time), Some(group_time)) = (match_time, group_time) {
            let difference = (match_time - group_time).abs() / 60.0;
            if difference > self.kickoff_window_minutes {
                return (0.0, false);
            }
            time_score = if difference <= 5.0 {
                1.0
            } else if difference <= 30.0 {
                0.8
            } else {
                0.5
            };
        } else if match_time.is_some() || group_time.is_some() {
            time_score = 0.65;
        }

        let anchor = group.matches.first();
        let mut memo_guard = self.similarity_memo.borrow_mut();
        let mut memo = memo_guard.as_mut();
        let mut similarity = |raw: &str,
                              normalized: &str,
                              group_normalized: &str,
                              group_raw: &str,
                              source: &str,
                              group_source: &str|
         -> f64 {
            let started = Instant::now();
            let value = match memo.as_mut() {
                None => self.similarity_value(
                    None,
                    raw,
                    normalized,
                    group_normalized,
                    group_raw,
                    source,
                    group_source,
                ),
                Some(pass) => {
                    let key: SimilarityKey = [
                        pass.intern(raw),
                        pass.intern(normalized),
                        pass.intern(group_normalized),
                        pass.intern(group_raw),
                        pass.intern(source),
                        pass.intern(group_source),
                    ];
                    match pass.memo.get(&key).copied() {
                        Some(cached) => {
                            self.profile.borrow_mut().similarity_hits += 1;
                            cached
                        }
                        None => {
                            self.profile.borrow_mut().similarity_misses += 1;
                            let value = self.similarity_value(
                                Some(pass),
                                raw,
                                normalized,
                                group_normalized,
                                group_raw,
                                source,
                                group_source,
                            );
                            pass.memo.insert(key, value);
                            value
                        }
                    }
                }
            };
            self.profile.borrow_mut().similarity_ms += started.elapsed().as_secs_f64() * 1000.0;
            value
        };

        let anchor_home = anchor.map(|member| member.home_team.as_str()).unwrap_or("");
        let anchor_away = anchor.map(|member| member.away_team.as_str()).unwrap_or("");
        let anchor_home_source = anchor
            .map(|member| member.home_team_source.as_str())
            .unwrap_or("");
        let anchor_away_source = anchor
            .map(|member| member.away_team_source.as_str())
            .unwrap_or("");
        let mut references: Vec<TeamReference> = Vec::new();
        if match_row.sport == FOOTBALL || group.matches.is_empty() {
            references.push((
                &group.canonical_home,
                anchor_home,
                &group.canonical_away,
                anchor_away,
                anchor_home_source,
                anchor_away_source,
            ));
        }
        for member in &group.matches {
            let reference = (
                member.home_team_normalized.as_str(),
                member.home_team.as_str(),
                member.away_team_normalized.as_str(),
                member.away_team.as_str(),
                member.home_team_source.as_str(),
                member.away_team_source.as_str(),
            );
            if !references.contains(&reference) {
                references.push(reference);
            }
        }

        let mut direct_confidence = 0.0_f64;
        let mut swapped_confidence = 0.0_f64;
        self.profile.borrow_mut().confidence_scored += 1;
        for (
            group_home,
            group_home_raw,
            group_away,
            group_away_raw,
            group_home_source,
            group_away_source,
        ) in references
        {
            let direct_home = similarity(
                &match_row.home_team,
                &match_row.home_team_normalized,
                group_home,
                group_home_raw,
                &match_row.home_team_source,
                group_home_source,
            );
            // A side below the surface floor can never contribute: the paired
            // score is only read inside the conjunction, so a failing first leg
            // skips scoring the second. Same values, fewer lookups.
            if direct_home >= self.team_match_ratio {
                let direct_away = similarity(
                    &match_row.away_team,
                    &match_row.away_team_normalized,
                    group_away,
                    group_away_raw,
                    &match_row.away_team_source,
                    group_away_source,
                );
                if direct_away >= self.team_match_ratio {
                    direct_confidence = direct_confidence
                        .max(((direct_home + direct_away) / 2.0) * 0.80 + time_score * 0.20);
                }
            }
            let swapped_home = similarity(
                &match_row.home_team,
                &match_row.home_team_normalized,
                group_away,
                group_away_raw,
                &match_row.home_team_source,
                group_away_source,
            );
            if swapped_home >= self.team_match_ratio {
                let swapped_away = similarity(
                    &match_row.away_team,
                    &match_row.away_team_normalized,
                    group_home,
                    group_home_raw,
                    &match_row.away_team_source,
                    group_home_source,
                );
                if swapped_away >= self.team_match_ratio {
                    swapped_confidence = swapped_confidence
                        .max(((swapped_home + swapped_away) / 2.0) * 0.80 + time_score * 0.20);
                }
            }
        }

        if direct_confidence >= swapped_confidence && direct_confidence >= self.group_min_confidence
        {
            (direct_confidence, false)
        } else if swapped_confidence > direct_confidence
            && swapped_confidence >= self.group_min_confidence
        {
            (swapped_confidence, true)
        } else {
            (direct_confidence.max(swapped_confidence), false)
        }
    }

    /// Python-compatible spelling of [`MatchMatcher::calculate_confidence`].
    pub fn _calculate_confidence(&self, match_row: &Match, group: &MatchGroup) -> (f64, bool) {
        self.calculate_confidence(match_row, group)
    }

    /// Generate the exact diagnostic report shape used by the Python service.
    pub fn get_match_report(&self, groups: &[MatchGroup]) -> Value {
        let mut report = Vec::with_capacity(groups.len());
        for (index, group) in groups.iter().enumerate() {
            let bookmakers: Vec<Value> = group
                .matches
                .iter()
                .map(|match_row| {
                    let mut item = Map::new();
                    item.insert(
                        "bookmaker".to_owned(),
                        Value::String(match_row.bookmaker.clone()),
                    );
                    item.insert(
                        "event_id".to_owned(),
                        Value::String(match_row.event_id.clone()),
                    );
                    item.insert(
                        "home_team_raw".to_owned(),
                        Value::String(match_row.home_team.clone()),
                    );
                    item.insert(
                        "away_team_raw".to_owned(),
                        Value::String(match_row.away_team.clone()),
                    );
                    item.insert(
                        "home_normalized".to_owned(),
                        Value::String(match_row.home_team_normalized.clone()),
                    );
                    item.insert(
                        "away_normalized".to_owned(),
                        Value::String(match_row.away_team_normalized.clone()),
                    );
                    item.insert(
                        "league_raw".to_owned(),
                        Value::String(match_row.league.clone()),
                    );
                    item.insert(
                        "league_normalized".to_owned(),
                        Value::String(match_row.league_normalized.clone()),
                    );
                    item.insert(
                        "num_markets".to_owned(),
                        Value::from(match_row.markets.len()),
                    );
                    Value::Object(item)
                })
                .collect();
            let evidence: Vec<Value> = group
                .evidence
                .iter()
                .map(|item| serde_json::to_value(item).expect("evidence serializes"))
                .collect();
            let mut entry = Map::new();
            entry.insert("group_id".to_owned(), Value::from(index + 1));
            entry.insert("sport".to_owned(), Value::String(group.sport.clone()));
            entry.insert(
                "canonical_match".to_owned(),
                Value::String(format!(
                    "{} vs {}",
                    group.canonical_home, group.canonical_away
                )),
            );
            entry.insert("league".to_owned(), Value::String(group.league.clone()));
            entry.insert(
                "kickoff".to_owned(),
                Value::String(
                    group
                        .kickoff
                        .as_deref()
                        .map(python_datetime_iso)
                        .unwrap_or_else(|| "unknown".to_owned()),
                ),
            );
            entry.insert("status".to_owned(), Value::String(group.status.clone()));
            entry.insert("bookmakers".to_owned(), Value::Array(bookmakers));
            entry.insert("evidence".to_owned(), Value::Array(evidence));
            report.push(Value::Object(entry));
        }
        Value::Array(report)
    }
}

impl CandidateMatcher for MatchMatcher {
    fn candidate_config(&self) -> &Config {
        &self.config
    }

    fn candidate_equivalences(&self) -> &BTreeSet<(String, String)> {
        &self.equivalences
    }

    fn candidate_shared(&self) -> Option<crate::candidates::SharedGateResources> {
        Some(crate::candidates::SharedGateResources {
            normalizer: self.normalizer.clone(),
            deeplinks: self.deeplinks.clone(),
        })
    }
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
struct ProcessingOrderKey {
    sport: String,
    missing_provider: u8,
    league_normalized: String,
    kickoff_missing: bool,
    kickoff: String,
    book_rank: usize,
    bookmaker: String,
    home_team_normalized: String,
    away_team_normalized: String,
    event_id: String,
    home_team: String,
    away_team: String,
    league: String,
    url: String,
}

#[derive(Debug, Clone, Copy)]
struct Candidate {
    confidence: f64,
    group_index: usize,
}

#[derive(Default)]
struct GroupingState {
    groups: Vec<MatchGroup>,
    groups_by_league: WindowIndex,
    group_league_key: BTreeMap<usize, LeagueKey>,
    groups_by_team: BTreeMap<LeagueKey, Vec<usize>>,
    groups_by_betradar: BTreeMap<LeagueKey, usize>,
    groups_by_sport_date: WindowIndex,
    group_date_keys: BTreeMap<usize, Vec<LeagueKey>>,
    football_groups: Vec<usize>,
    football_by_window: BTreeMap<i64, Vec<usize>>,
    football_no_kickoff: BTreeMap<usize, usize>,
    group_books: BTreeMap<usize, BTreeSet<String>>,
}

impl GroupingState {
    fn register_group(&mut self, matcher: &MatchMatcher, match_row: Match) {
        let group = MatchGroup {
            canonical_home: if match_row.home_team_normalized.is_empty() {
                match_row.home_team.clone()
            } else {
                match_row.home_team_normalized.clone()
            },
            canonical_away: if match_row.away_team_normalized.is_empty() {
                match_row.away_team.clone()
            } else {
                match_row.away_team_normalized.clone()
            },
            sport: match_row.sport.clone(),
            league: if match_row.sport != FOOTBALL {
                match_row.league_normalized.clone()
            } else if match_row.league_normalized.is_empty() {
                match_row.league.clone()
            } else {
                match_row.league_normalized.clone()
            },
            kickoff: match_row.kickoff.clone(),
            matches: vec![match_row.clone()],
            status: crate::certainty::SUGGESTED.to_owned(),
            evidence: vec![MatchEvidence {
                rule: "rule_stage".to_owned(),
                source: "rule".to_owned(),
                confidence: 0.0,
                reason: "new_group".to_owned(),
                league_pair: Vec::new(),
                kickoff_delta_minutes: None,
                allowlist_entries: Vec::new(),
                evidence_keys: Vec::new(),
            }],
        };
        let group_index = self.groups.len();
        self.groups.push(group);
        self.group_books
            .insert(group_index, BTreeSet::from([match_row.bookmaker.clone()]));

        if match_row.sport == FOOTBALL {
            self.football_groups.push(group_index);
            let bucket = kickoff_window(
                self.groups[group_index].kickoff.as_deref(),
                matcher.kickoff_window_minutes,
            );
            self.index_football_kickoff(group_index, bucket);
        }
        if !match_row.betradar_id.is_empty() {
            self.groups_by_betradar
                .entry((match_row.sport.clone(), match_row.betradar_id.clone()))
                .or_insert(group_index);
        }
        for team_name in [&match_row.home_team, &match_row.away_team] {
            for team_key in team_index_keys(team_name) {
                let bucket = self
                    .groups_by_team
                    .entry((match_row.sport.clone(), team_key))
                    .or_default();
                if !bucket.contains(&group_index) {
                    bucket.push(group_index);
                }
            }
        }
        let bucket_key = if match_row.sport != FOOTBALL || matcher.is_open(&match_row) {
            (match_row.sport.clone(), String::new())
        } else {
            (
                match_row.sport.clone(),
                self.groups[group_index].league.clone(),
            )
        };
        register_in_windows(
            &mut self.groups_by_league,
            bucket_key.clone(),
            group_index,
            self.groups[group_index].kickoff.as_deref(),
            matcher.kickoff_window_minutes,
        );
        self.group_league_key.insert(group_index, bucket_key);
        if match_row.sport != FOOTBALL {
            let date_keys: Vec<LeagueKey> = sport_date_keys(&match_row)
                .into_iter()
                .map(|date| (match_row.sport.clone(), date))
                .collect();
            for key in &date_keys {
                register_in_windows(
                    &mut self.groups_by_sport_date,
                    key.clone(),
                    group_index,
                    self.groups[group_index].kickoff.as_deref(),
                    matcher.kickoff_window_minutes,
                );
            }
            self.group_date_keys.insert(group_index, date_keys);
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn accept_into_group(
        &mut self,
        matcher: &MatchMatcher,
        match_row: &Match,
        best_group: usize,
        _best_confidence: f64,
        gate_result: GateResult,
    ) {
        let match_to_add = if gate_result.is_swapped {
            swap_match_teams_and_odds(match_row)
        } else {
            match_row.clone()
        };
        self.groups[best_group].matches.push(match_to_add);
        self.group_books
            .entry(best_group)
            .or_default()
            .insert(match_row.bookmaker.clone());
        self.groups[best_group]
            .evidence
            .extend(gate_result.evidence);
        if !match_row.betradar_id.is_empty() {
            self.groups_by_betradar
                .entry((match_row.sport.clone(), match_row.betradar_id.clone()))
                .or_insert(best_group);
        }
        for team_name in [&match_row.home_team, &match_row.away_team] {
            for team_key in team_index_keys(team_name) {
                let bucket = self
                    .groups_by_team
                    .entry((match_row.sport.clone(), team_key))
                    .or_default();
                if !bucket.contains(&best_group) {
                    bucket.push(best_group);
                }
            }
        }
        if self
            .group_books
            .get(&best_group)
            .is_some_and(|books| books.len() >= 2)
        {
            self.groups[best_group].status = crate::certainty::VERIFIED.to_owned();
        }

        if self.groups[best_group].sport != FOOTBALL
            && self.groups[best_group].league.is_empty()
            && !match_row.league_normalized.is_empty()
        {
            self.groups[best_group].league = match_row.league_normalized.clone();
        }
        if self.groups[best_group].sport == FOOTBALL
            && (GENERIC_LEAGUES.contains(&self.groups[best_group].league.as_str())
                || !matcher
                    .gate
                    .is_mapped_league(&self.groups[best_group].league))
            && !matcher.is_open(match_row)
        {
            let old_key = self
                .group_league_key
                .get(&best_group)
                .cloned()
                .unwrap_or_else(|| (self.groups[best_group].sport.clone(), String::new()));
            self.groups[best_group].league = match_row.league_normalized.clone();
            let old_bucket = kickoff_window(
                self.groups[best_group].kickoff.as_deref(),
                matcher.kickoff_window_minutes,
            );
            if let Some(per_key) = self.groups_by_league.get_mut(&old_key) {
                remove_from_bucket(per_key, old_bucket, best_group);
            }
            let new_key = (
                self.groups[best_group].sport.clone(),
                self.groups[best_group].league.clone(),
            );
            register_in_windows(
                &mut self.groups_by_league,
                new_key.clone(),
                best_group,
                self.groups[best_group].kickoff.as_deref(),
                matcher.kickoff_window_minutes,
            );
            self.group_league_key.insert(best_group, new_key);
        }

        if self.groups[best_group].kickoff.is_none() && match_row.kickoff.is_some() {
            self.groups[best_group].kickoff = match_row.kickoff.clone();
            if self.groups[best_group].sport == FOOTBALL {
                let bucket = kickoff_window(
                    self.groups[best_group].kickoff.as_deref(),
                    matcher.kickoff_window_minutes,
                );
                self.index_football_kickoff(best_group, bucket);
                let key = self
                    .group_league_key
                    .get(&best_group)
                    .cloned()
                    .unwrap_or_else(|| (self.groups[best_group].sport.clone(), String::new()));
                move_window_bucket(
                    &mut self.groups_by_league,
                    &key,
                    best_group,
                    self.groups[best_group].kickoff.as_deref(),
                    matcher.kickoff_window_minutes,
                );
            } else if let Some(keys) = self.group_date_keys.get(&best_group).cloned() {
                for key in keys {
                    move_window_bucket(
                        &mut self.groups_by_sport_date,
                        &key,
                        best_group,
                        self.groups[best_group].kickoff.as_deref(),
                        matcher.kickoff_window_minutes,
                    );
                }
            }
        }
    }

    fn known_candidate_for(&self, match_row: &Match) -> Option<Candidate> {
        if match_row.betradar_id.is_empty() {
            return None;
        }
        self.groups_by_betradar
            .get(&(match_row.sport.clone(), match_row.betradar_id.clone()))
            .copied()
            .filter(|group| {
                !self
                    .group_books
                    .get(group)
                    .is_some_and(|books| books.contains(&match_row.bookmaker))
            })
            .map(|group_index| Candidate {
                confidence: 1.0,
                group_index,
            })
    }

    /// Scored, ordered candidates for one listing.
    ///
    /// `include_known` prepends the Betradar-known group at confidence 1.0, the
    /// order the repair and merge passes consume. The main loop gates that group
    /// itself first, so it asks for the rest only.
    fn candidate_groups_for(
        &self,
        matcher: &MatchMatcher,
        match_row: &Match,
        include_known: bool,
    ) -> Vec<Candidate> {
        let index_started = Instant::now();
        let known_group = self
            .known_candidate_for(match_row)
            .map(|candidate| candidate.group_index);
        let mut scored = Vec::new();
        if include_known {
            if let Some(known_group) = known_group {
                scored.push(Candidate {
                    confidence: 1.0,
                    group_index: known_group,
                });
            }
        }

        let match_league = if match_row.league_normalized.is_empty() {
            match_row.league.as_str()
        } else {
            match_row.league_normalized.as_str()
        };
        let bucket = kickoff_window(match_row.kickoff.as_deref(), matcher.kickoff_window_minutes);
        let mut candidate_groups = Vec::new();
        let mut seen = BTreeSet::new();
        if match_row.sport != FOOTBALL {
            for date in sport_date_keys(match_row) {
                window_candidates(
                    &self.groups_by_sport_date,
                    &(match_row.sport.clone(), date),
                    bucket,
                    &mut seen,
                    &mut candidate_groups,
                );
            }
        } else if matcher.is_open(match_row) {
            candidate_groups = self.open_football_candidates(match_row, matcher);
            seen = candidate_groups.iter().copied().collect();
        } else {
            let mut league_keys = vec![match_league.to_owned(), String::new()];
            for partner in matcher.gate.pooled_partners(match_league) {
                if !league_keys.contains(&partner) {
                    league_keys.push(partner);
                }
            }
            for (left, right) in &matcher.equivalences {
                if left == match_league && !league_keys.contains(right) {
                    league_keys.push(right.clone());
                } else if right == match_league && !league_keys.contains(left) {
                    league_keys.push(left.clone());
                }
            }
            for league_key in league_keys {
                window_candidates(
                    &self.groups_by_league,
                    &(match_row.sport.clone(), league_key),
                    bucket,
                    &mut seen,
                    &mut candidate_groups,
                );
            }
        }

        for team_name in [&match_row.home_team, &match_row.away_team] {
            for team_key in team_index_keys(team_name) {
                if let Some(groups) = self
                    .groups_by_team
                    .get(&(match_row.sport.clone(), team_key))
                {
                    for group in groups {
                        if seen.insert(*group) {
                            candidate_groups.push(*group);
                        }
                    }
                }
            }
        }

        {
            let mut profile = matcher.profile.borrow_mut();
            profile.candidate_index_ms += index_started.elapsed().as_secs_f64() * 1000.0;
        }
        for group_index in candidate_groups {
            if self
                .group_books
                .get(&group_index)
                .is_some_and(|books| books.contains(&match_row.bookmaker))
                || Some(group_index) == known_group
            {
                continue;
            }
            let (confidence, _) =
                matcher.calculate_confidence(match_row, &self.groups[group_index]);
            if confidence >= matcher.group_min_confidence {
                scored.push(Candidate {
                    confidence,
                    group_index,
                });
            }
        }
        matcher.profile.borrow_mut().scored_candidates += scored.len() as u64;
        scored.sort_by(|left, right| {
            right
                .confidence
                .total_cmp(&left.confidence)
                .then_with(|| left.group_index.cmp(&right.group_index))
        });
        scored
    }

    fn open_football_candidates(&self, match_row: &Match, matcher: &MatchMatcher) -> Vec<usize> {
        let Some(bucket) =
            kickoff_window(match_row.kickoff.as_deref(), matcher.kickoff_window_minutes)
        else {
            return self.football_groups.clone();
        };
        let mut found: Vec<usize> = self.football_no_kickoff.values().copied().collect();
        for offset in -1_i64..=1 {
            if let Some(groups) = self.football_by_window.get(&bucket.saturating_add(offset)) {
                found.extend(groups.iter().copied());
            }
        }
        found
    }

    fn index_football_kickoff(&mut self, group: usize, bucket: Option<i64>) {
        if let Some(bucket) = bucket {
            self.football_no_kickoff.remove(&group);
            self.football_by_window
                .entry(bucket)
                .or_default()
                .push(group);
        } else {
            self.football_no_kickoff.insert(group, group);
        }
    }
}

fn category_set(match_row: &Match) -> BTreeSet<&str> {
    match_row.category_tags.iter().map(String::as_str).collect()
}

fn team_index_keys(name: &str) -> BTreeSet<String> {
    let raw = raw_team_key(name);
    let normalized = name_identity::normalize(name);
    [raw, normalized]
        .into_iter()
        .filter(|key| !key.is_empty())
        .collect()
}

fn register_in_windows(
    windows: &mut WindowIndex,
    key: LeagueKey,
    group: usize,
    kickoff: Option<&str>,
    window: f64,
) {
    let bucket = kickoff_window(kickoff, window);
    windows
        .entry(key)
        .or_default()
        .entry(bucket)
        .or_default()
        .push(group);
}

fn remove_from_bucket(
    per_key: &mut BTreeMap<Option<i64>, Vec<usize>>,
    bucket: Option<i64>,
    group: usize,
) {
    let remove_bucket = if let Some(groups) = per_key.get_mut(&bucket) {
        groups.retain(|item| *item != group);
        groups.is_empty()
    } else {
        false
    };
    if remove_bucket {
        per_key.remove(&bucket);
    }
}

fn move_window_bucket(
    windows: &mut WindowIndex,
    key: &LeagueKey,
    group: usize,
    kickoff: Option<&str>,
    window: f64,
) {
    let Some(per_key) = windows.get_mut(key) else {
        return;
    };
    let bucket = kickoff_window(kickoff, window);
    remove_from_bucket(per_key, None, group);
    if let Some(bucket) = bucket {
        per_key.entry(Some(bucket)).or_default().push(group);
    }
}

fn window_candidates(
    windows: &WindowIndex,
    key: &LeagueKey,
    bucket: Option<i64>,
    seen: &mut BTreeSet<usize>,
    out: &mut Vec<usize>,
) {
    let Some(per_key) = windows.get(key) else {
        return;
    };
    if bucket.is_none() {
        for groups in per_key.values() {
            for group in groups {
                if seen.insert(*group) {
                    out.push(*group);
                }
            }
        }
        return;
    }
    for group in per_key.get(&None).into_iter().flatten() {
        if seen.insert(*group) {
            out.push(*group);
        }
    }
    let bucket = bucket.expect("checked above");
    for offset in -1_i64..=1 {
        for group in per_key
            .get(&Some(bucket.saturating_add(offset)))
            .into_iter()
            .flatten()
        {
            if seen.insert(*group) {
                out.push(*group);
            }
        }
    }
}

/// The kickoff-window bucket used by the candidate indexes.
pub fn kickoff_window(kickoff: Option<&str>, window: f64) -> Option<i64> {
    if window <= 0.0 {
        return None;
    }
    let epoch = parse_timestamp(kickoff?)?;
    Some((epoch / 60.0 / window).floor() as i64)
}

/// Python-compatible private spelling retained for parity tests and tooling.
pub fn _kickoff_window(kickoff: Option<&str>, window: f64) -> Option<i64> {
    kickoff_window(kickoff, window)
}

fn sport_date_keys(match_row: &Match) -> Vec<String> {
    let Some(epoch) = match_row.kickoff.as_deref().and_then(parse_timestamp) else {
        return vec![String::new()];
    };
    let date = crate::time::datetime_utc(epoch).naive_utc().date();
    [-1_i64, 0, 1]
        .into_iter()
        .filter_map(|offset| date.checked_add_signed(Duration::days(offset)))
        .map(|date| date.format("%Y-%m-%d").to_string())
        .collect()
}

fn flip_label(market_type: &str, label: &str) -> String {
    if matches!(market_type, "asian_handicap" | "handicap") {
        return flip_ah_label(label);
    }
    match label {
        "1" => "2".to_owned(),
        "2" => "1".to_owned(),
        "1X" => "X2".to_owned(),
        "X2" => "1X".to_owned(),
        _ => label.to_owned(),
    }
}

/// Return a deep, orientation-flipped copy of a listing.
///
/// Team/source/normalized fields move together. Every odds label and its
/// book-owned outcome id use the same market-specific flip rule, while all
/// provenance (timestamps, stale flags, source ids/context, settlement and
/// period) is preserved.
pub fn swap_match_teams_and_odds(match_row: &Match) -> Match {
    let mut swapped = match_row.clone();
    swapped.home_team = match_row.away_team.clone();
    swapped.away_team = match_row.home_team.clone();
    swapped.home_team_source = match_row.away_team_source.clone();
    swapped.away_team_source = match_row.home_team_source.clone();
    swapped.home_team_normalized = match_row.away_team_normalized.clone();
    swapped.away_team_normalized = match_row.home_team_normalized.clone();
    swapped.is_swapped = true;

    swapped.markets = match_row
        .markets
        .iter()
        .map(|market| {
            let mut copied = market.clone();
            copied.odds = market
                .odds
                .iter()
                .map(|odd| {
                    let mut odd = odd.clone();
                    odd.label = flip_label(&market.market_type, &odd.label);
                    odd
                })
                .collect();
            copied.outcome_ids = market
                .outcome_ids
                .iter()
                .map(|(label, outcome_id)| {
                    (flip_label(&market.market_type, label), outcome_id.clone())
                })
                .collect();
            copied
        })
        .collect();
    swapped
}

fn python_datetime_iso(value: &str) -> String {
    let text = value.trim();
    let normalized = if let Some(without_z) = text.strip_suffix('Z') {
        format!("{without_z}+00:00")
    } else {
        text.to_owned()
    };
    if let Ok(parsed) = chrono::DateTime::parse_from_rfc3339(&normalized) {
        let mut rendered = parsed.format("%Y-%m-%dT%H:%M:%S").to_string();
        let micros = parsed.timestamp_subsec_micros();
        if micros != 0 {
            rendered.push_str(&format!(".{micros:06}"));
        }
        rendered.push_str(&parsed.format("%:z").to_string());
        return rendered;
    }
    parse_timestamp(text)
        .map(format_naive_iso)
        .unwrap_or_else(|| value.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::certainty::{equivalences_from_config, VERIFIED};
    use crate::evidence::{team_alias_key, Evidence};
    use crate::models::{Market, OddsValue};
    use crate::time::datetime_utc;
    use serde_json::json;
    use std::sync::OnceLock;

    const K: &str = "2026-09-25T18:00:00";

    fn config() -> &'static Config {
        static CONFIG: OnceLock<Config> = OnceLock::new();
        CONFIG.get_or_init(|| Config::load(env!("CARGO_MANIFEST_DIR")).unwrap())
    }

    fn matcher() -> MatchMatcher {
        MatchMatcher::from_config(config(), None, BTreeMap::new())
    }

    fn matcher_with_aliases(aliases: &[&str]) -> MatchMatcher {
        MatchMatcher::new(
            config(),
            None,
            aliases.iter().map(|entry| (*entry).to_owned()),
            equivalences_from_config(config()),
            None,
        )
    }

    fn market(market_type: &str, rows: &[(&str, f64)]) -> Market {
        Market {
            market_type: market_type.to_owned(),
            odds: rows
                .iter()
                .map(|(label, value)| OddsValue {
                    label: (*label).to_owned(),
                    value: *value,
                    source_updated_at: None,
                    stale_price: false,
                    stale_reason: String::new(),
                })
                .collect(),
            source_id: String::new(),
            source_context: BTreeMap::new(),
            outcome_ids: BTreeMap::new(),
            settlement: "full_time".to_owned(),
            period: "full_time".to_owned(),
            source_updated_at: None,
            stale_price: false,
            stale_reason: String::new(),
        }
    }

    fn listing(bookmaker: &str, home: &str, away: &str, league: &str, kickoff: &str) -> Match {
        Match {
            bookmaker: bookmaker.to_owned(),
            sport: FOOTBALL.to_owned(),
            home_team: home.to_owned(),
            away_team: away.to_owned(),
            home_team_normalized: String::new(),
            away_team_normalized: String::new(),
            home_team_source: String::new(),
            away_team_source: String::new(),
            league: league.to_owned(),
            league_normalized: String::new(),
            country: String::new(),
            country_normalized: String::new(),
            kickoff: Some(kickoff.to_owned()),
            markets: vec![market(
                "match_result",
                &[("1", 2.0), ("X", 3.0), ("2", 4.0)],
            )],
            url: format!("https://example.test/{bookmaker}/{home}/{away}"),
            match_code: String::new(),
            event_id: format!("{bookmaker}:{home}:{away}:{kickoff}"),
            betradar_id: String::new(),
            leg: String::new(),
            source_context: BTreeMap::new(),
            deep_link_verified: true,
            category_tags: Vec::new(),
            is_swapped: false,
            is_live: false,
            fetched_at: None,
            source_updated_at: None,
        }
    }

    fn group_of(match_row: &Match) -> MatchGroup {
        MatchGroup {
            canonical_home: match_row.home_team_normalized.clone(),
            canonical_away: match_row.away_team_normalized.clone(),
            sport: match_row.sport.clone(),
            league: match_row.league_normalized.clone(),
            kickoff: match_row.kickoff.clone(),
            matches: vec![match_row.clone()],
            status: crate::certainty::SUGGESTED.to_owned(),
            evidence: Vec::new(),
        }
    }

    fn member_ids(groups: &[MatchGroup]) -> Vec<BTreeSet<(String, String)>> {
        groups
            .iter()
            .map(|group| {
                group
                    .matches
                    .iter()
                    .map(|member| (member.bookmaker.clone(), member.event_id.clone()))
                    .collect()
            })
            .collect()
    }

    fn odds(match_row: &Match, market_type: &str) -> BTreeMap<String, f64> {
        match_row
            .markets
            .iter()
            .find(|market| market.market_type == market_type)
            .unwrap()
            .odds
            .iter()
            .map(|odd| (odd.label.clone(), odd.value))
            .collect()
    }

    #[test]
    fn same_fixture_groups_but_hard_league_time_and_category_gates_refuse() {
        let mut first = listing("mdshop", "Željezničar", "Sarajevo", "BiH - Premier Liga", K);
        let mut second = listing("mbet", "Zeljeznicar", "FK Sarajevo", "Premijer Liga BiH", K);
        let groups = matcher().group_matches(&mut [first.clone(), second.clone()]);
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0].status, VERIFIED);
        assert_eq!(groups[0].matches.len(), 2);

        second.league = "Engleska - Premier liga".to_owned();
        assert!(matcher()
            .group_matches(&mut [first.clone(), second.clone()])
            .is_empty());

        second.league = "Premijer Liga BiH".to_owned();
        second.kickoff = Some("2026-09-25T21:00:00".to_owned());
        assert!(matcher()
            .group_matches(&mut [first.clone(), second.clone()])
            .is_empty());

        second.kickoff = Some(K.to_owned());
        first.home_team = "Sarajevo U21".to_owned();
        first.away_team = "Željezničar U21".to_owned();
        assert!(matcher().group_matches(&mut [first, second]).is_empty());
    }

    #[test]
    fn swap_relabels_odds_and_outcome_ids_without_losing_provenance() {
        let anchor = listing("mdshop", "Sarajevo", "Željezničar", "BiH - Premier Liga", K);
        let mut reversed = listing("mbet", "Željezničar", "Sarajevo", "Premijer Liga BiH", K);
        let mut result = market("match_result", &[("1", 2.0), ("X", 3.0), ("2", 4.0)]);
        result.outcome_ids = [
            ("1".to_owned(), "home-id".to_owned()),
            ("X".to_owned(), "draw-id".to_owned()),
            ("2".to_owned(), "away-id".to_owned()),
        ]
        .into_iter()
        .collect();
        result.source_id = "source-7".to_owned();
        result.source_context = [("region".to_owned(), "ba".to_owned())]
            .into_iter()
            .collect();
        result.source_updated_at = Some("2026-09-25T17:59:00".to_owned());
        result.stale_price = true;
        result.stale_reason = "kept-for-test".to_owned();
        result.odds[0].source_updated_at = Some("2026-09-25T17:58:00".to_owned());
        result.odds[0].stale_price = true;
        result.odds[0].stale_reason = "row-note".to_owned();

        let mut double_chance = market("double_chance", &[("1X", 1.8), ("X2", 2.2)]);
        double_chance.outcome_ids = [
            ("1X".to_owned(), "1x-id".to_owned()),
            ("X2".to_owned(), "x2-id".to_owned()),
        ]
        .into_iter()
        .collect();
        let mut handicap = market("asian_handicap", &[("1 -0.5", 1.9), ("2 +0.5", 2.1)]);
        handicap.outcome_ids = [
            ("1 -0.5".to_owned(), "ah-home".to_owned()),
            ("2 +0.5".to_owned(), "ah-away".to_owned()),
        ]
        .into_iter()
        .collect();
        let total = market("total", &[("Over 2.5", 1.7), ("Under 2.5", 2.3)]);
        reversed.markets = vec![result, double_chance, handicap, total];
        let mut provenance = reversed.clone();
        provenance.home_team_source = "book-home".to_owned();
        provenance.away_team_source = "book-away".to_owned();
        provenance.home_team_normalized = "home-normalized".to_owned();
        provenance.away_team_normalized = "away-normalized".to_owned();
        let direct_swap = swap_match_teams_and_odds(&provenance);
        assert_eq!(direct_swap.home_team_source, "book-away");
        assert_eq!(direct_swap.away_team_source, "book-home");
        assert_eq!(direct_swap.home_team_normalized, "away-normalized");
        assert_eq!(direct_swap.away_team_normalized, "home-normalized");

        let original = reversed.clone();
        let groups = matcher().group_matches(&mut [anchor, reversed]);
        assert_eq!(groups.len(), 1);
        let swapped = groups[0]
            .matches
            .iter()
            .find(|member| member.bookmaker == "mbet")
            .unwrap();
        assert!(swapped.is_swapped);
        assert_eq!(swapped.home_team, original.away_team);
        assert_eq!(swapped.away_team, original.home_team);
        assert_eq!(swapped.home_team_source, original.away_team_source);
        assert_eq!(swapped.away_team_source, original.home_team_source);
        assert_eq!(swapped.home_team_normalized, groups[0].canonical_home);
        assert_eq!(swapped.away_team_normalized, groups[0].canonical_away);
        assert_eq!(
            odds(swapped, "match_result"),
            BTreeMap::from([
                ("1".to_owned(), 4.0),
                ("2".to_owned(), 2.0),
                ("X".to_owned(), 3.0),
            ])
        );
        assert_eq!(
            swapped.markets[0].outcome_ids,
            BTreeMap::from([
                ("1".to_owned(), "away-id".to_owned()),
                ("2".to_owned(), "home-id".to_owned()),
                ("X".to_owned(), "draw-id".to_owned()),
            ])
        );
        assert_eq!(
            swapped.markets[1].outcome_ids,
            BTreeMap::from([
                ("1X".to_owned(), "x2-id".to_owned()),
                ("X2".to_owned(), "1x-id".to_owned()),
            ])
        );
        assert_eq!(
            swapped.markets[2].outcome_ids,
            BTreeMap::from([
                ("1 +0.5".to_owned(), "ah-away".to_owned()),
                ("2 -0.5".to_owned(), "ah-home".to_owned()),
            ])
        );
        assert_eq!(
            swapped.markets[3]
                .odds
                .iter()
                .map(|odd| odd.label.as_str())
                .collect::<Vec<_>>(),
            ["Over 2.5", "Under 2.5"]
        );
        assert_eq!(swapped.markets[0].source_id, original.markets[0].source_id);
        assert_eq!(
            swapped.markets[0].source_context,
            original.markets[0].source_context
        );
        assert_eq!(
            swapped.markets[0].source_updated_at,
            original.markets[0].source_updated_at
        );
        assert!(swapped.markets[0].stale_price);
        assert_eq!(
            swapped.markets[0].stale_reason,
            original.markets[0].stale_reason
        );
        assert_eq!(
            swapped.markets[0].odds[0].source_updated_at,
            original.markets[0].odds[0].source_updated_at
        );
        assert!(swapped.markets[0].odds[0].stale_price);
        assert_eq!(swapped.markets[0].odds[0].stale_reason, "row-note");
    }

    #[test]
    fn output_requires_two_price_sources_and_honors_measured_twins() {
        let first = listing("mdshop", "Sarajevo", "Željezničar", "BiH - Premier Liga", K);
        let second = listing(
            "admiralbet",
            "Sarajevo",
            "Zeljeznicar",
            "Premijer Liga BiH",
            K,
        );
        assert!(matcher()
            .group_matches(&mut [first.clone(), second.clone()])
            .is_empty());
        let third = listing("wwin", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH", K);
        let groups = matcher().group_matches(&mut [first.clone(), second, third.clone()]);
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0].matches.len(), 3);

        let twins = BTreeMap::from([("wwin".to_owned(), "nsoft".to_owned())]);
        let mut configured = MatchMatcher::from_config(config(), None, twins.clone());
        assert!(configured
            .group_matches(&mut [first.clone(), third.clone()])
            .is_empty());
        assert!(matcher()
            .group_matches_with_measured_twins(&mut [first.clone(), third.clone()], Some(twins))
            .is_empty());
        assert_eq!(matcher().group_matches(&mut [first, third]).len(), 1);
    }

    #[test]
    fn approved_and_ledger_aliases_reach_the_gate_below_the_surface_floor() {
        let first = listing(
            "mbet",
            "Kashiwa Reysol",
            "Urawa Red Diamonds",
            "Japan - J.Liga",
            K,
        );
        let second = listing("wwin", "Kashiwa", "Urawa Reds", "JAPAN - 1.LIGA", K);
        assert!(crate::fuzzy::token_set_ratio("Urawa Red Diamonds", "Urawa Reds") < 70.0);
        assert_eq!(
            matcher()
                .group_matches(&mut [first.clone(), second.clone()])
                .len(),
            1
        );
        assert!(matcher_with_aliases(&[])
            .group_matches(&mut [first.clone(), second.clone()])
            .is_empty());

        let mut ledger = MappingLedger::new("unused-matcher-test.json");
        ledger
            .accept(
                "team_alias",
                &team_alias_key("Manchester United", "Man. Utd"),
                &[Evidence::new("betradar_shared_id").with_scan("s1")],
                "proven",
            )
            .unwrap();
        let first = listing("mbet", "Como", "Manchester United", "England 1", K);
        let second = listing("wwin", "Como", "Man. Utd", "England 1", K);
        let mut matcher = MatchMatcher::new(
            config(),
            Some(Arc::new(ledger)),
            Vec::new(),
            equivalences_from_config(config()),
            None,
        );
        let groups = matcher.group_matches(&mut [first, second]);
        assert_eq!(groups.len(), 1);
        assert!(groups[0]
            .evidence
            .iter()
            .any(|item| item.rule == "team_identity" && item.source == "ledger"));
    }

    #[test]
    fn fuzzy_score_alone_never_verifies_a_false_merge() {
        let mut first = listing("mdshop", "Sarajevo", "Thun", "Liga Evrope", K);
        let mut second = listing("mbet", "Sarjevo", "Thun", "Liga Evrope", K);
        let mut matcher = matcher_with_aliases(&[]);
        matcher.normalize_matches(std::slice::from_mut(&mut first));
        matcher.normalize_matches(std::slice::from_mut(&mut second));
        assert_eq!(first.home_team_normalized, second.home_team_normalized);
        let group = group_of(&first);
        let (confidence, _) = matcher.calculate_confidence(&second, &group);
        assert!(confidence >= matcher.group_min_confidence);
        assert_ne!(matcher.gate.evaluate(&second, &group).status, VERIFIED);
        assert!(matcher.group_matches(&mut [first, second]).is_empty());
    }

    fn order_scan() -> Vec<Match> {
        let mut rows = vec![
            listing("mdshop", "Sarajevo", "Željezničar", "BiH - Premier Liga", K),
            listing("mbet", "Zeljeznicar", "FK Sarajevo", "Premijer Liga BiH", K),
            listing(
                "sportplus",
                "Sarajevo",
                "Željezničar",
                "BiH - Premier Liga",
                "2026-09-25T18:05:00",
            ),
            listing(
                "wwin",
                "Sarajevo",
                "Željezničar",
                "BiH - Premier Liga",
                "2026-09-25T21:00:00",
            ),
            listing(
                "admiralbet",
                "Sarajevo U21",
                "Željezničar U21",
                "BiH - Premier Liga",
                K,
            ),
            listing("mdshop", "Midtjylland", "Rijeka", "Liga Evrope", K),
            listing("mbet", "Midtjylland", "Rijeka", "Liga Konferencija", K),
            listing(
                "sportplus",
                "Midtjylland",
                "Rijeka",
                "Liga Evrope",
                "2026-09-25T18:10:00",
            ),
            listing(
                "wwin",
                "Velez",
                "Borac",
                "Prijateljske utakmice",
                "2026-09-25T14:00:00",
            ),
            listing(
                "admiralbet",
                "Velez",
                "Borac",
                "Prijateljske utakmice",
                "2026-09-25T14:00:00",
            ),
            listing(
                "mdshop",
                "Alpha FC",
                "Beta United",
                "BiH - Premier Liga",
                "2026-09-25T19:00:00",
            ),
            listing(
                "mbet",
                "Gamma SC",
                "Delta Club",
                "Premijer Liga BiH",
                "2026-09-25T19:00:00",
            ),
        ];
        let mut unproven = listing(
            "undeclared_book",
            "Sarajevo",
            "Željezničar",
            "BiH - Premier Liga",
            K,
        );
        unproven.deep_link_verified = false;
        unproven.event_id = "un-1".to_owned();
        rows.insert(0, unproven);
        for (index, row) in rows.iter_mut().enumerate() {
            row.event_id = format!("event-{index}");
        }
        rows
    }

    fn signature(matches: &[Match]) -> BTreeSet<BTreeSet<(String, String, String)>> {
        let groups = matcher().group_matches(&mut matches.to_vec());
        assert!(groups.iter().all(|group| group.status == VERIFIED));
        groups
            .iter()
            .map(|group| {
                group
                    .matches
                    .iter()
                    .map(|member| {
                        (
                            member.bookmaker.clone(),
                            member.event_id.clone(),
                            member.home_team_normalized.clone(),
                        )
                    })
                    .collect()
            })
            .collect()
    }

    #[test]
    fn processing_order_is_independent_of_input_order() {
        let rows = order_scan();
        let reference = signature(&rows);
        assert_eq!(reference.len(), 3);
        for group in &reference {
            assert_eq!(
                group
                    .iter()
                    .map(|(_, _, home)| home)
                    .collect::<BTreeSet<_>>()
                    .len(),
                1
            );
        }
        let mut reversed = rows.clone();
        reversed.reverse();
        assert_eq!(signature(&reversed), reference);
        for seed in 0..8_u64 {
            let mut shuffled = rows.clone();
            let mut state = seed + 1;
            for index in (1..shuffled.len()).rev() {
                state = state
                    .wrapping_mul(6_364_136_223_846_793_005)
                    .wrapping_add(1);
                let other = (state % (index as u64 + 1)) as usize;
                shuffled.swap(index, other);
            }
            assert_eq!(signature(&shuffled), reference, "seed {seed}");
        }
    }

    #[test]
    fn a_refused_best_candidate_falls_through_to_the_next_verified_group() {
        let mut mbet = listing(
            "mbet",
            "Sarajevo",
            "Željezničar",
            "BiH - Premier Liga",
            "2026-09-25T17:50:00",
        );
        let mut blocked = listing(
            "mozzartbet",
            "Sarajevo",
            "Željezničar",
            "BiH - Premier Liga",
            K,
        );
        blocked.deep_link_verified = false;
        blocked.event_id.clear();
        let mut sportplus = listing(
            "sportplus",
            "Sarajevo",
            "Željezničar",
            "BiH - Premier Liga",
            K,
        );
        mbet.event_id = "mb".to_owned();
        sportplus.event_id = "sp".to_owned();
        {
            let mut matcher = matcher();
            matcher.normalize_matches(std::slice::from_mut(&mut mbet));
            matcher.normalize_matches(std::slice::from_mut(&mut blocked));
            matcher.normalize_matches(std::slice::from_mut(&mut sportplus));
            let (mbet_confidence, _) = matcher.calculate_confidence(&sportplus, &group_of(&mbet));
            let (blocked_confidence, _) =
                matcher.calculate_confidence(&sportplus, &group_of(&blocked));
            assert!(blocked_confidence > mbet_confidence);
            assert_ne!(
                matcher
                    .gate
                    .evaluate(&sportplus, &group_of(&blocked))
                    .status,
                VERIFIED
            );
            let verdict = matcher.gate.evaluate(&sportplus, &group_of(&mbet));
            assert_eq!(verdict.status, VERIFIED, "{verdict:?}");
        }
        let groups = matcher().group_matches(&mut [mbet, blocked, sportplus]);
        assert_eq!(groups.len(), 1);
        assert_eq!(
            groups[0]
                .matches
                .iter()
                .map(|member| (member.bookmaker.as_str(), member.event_id.as_str()))
                .collect::<BTreeSet<_>>(),
            BTreeSet::from([("mbet", "mb"), ("sportplus", "sp")])
        );
    }

    #[test]
    fn confidence_uses_the_exact_formula_thresholds_and_orientation_tie_break() {
        let mut matcher = matcher();
        let mut anchor = listing("mdshop", "Sarajevo", "Željezničar", "BiH - Premier Liga", K);
        matcher.normalize_matches(std::slice::from_mut(&mut anchor));
        let group = group_of(&anchor);
        let mut same = anchor.clone();
        same.bookmaker = "mbet".to_owned();
        assert_eq!(matcher.calculate_confidence(&same, &group), (1.0, false));
        assert_eq!(matcher._calculate_confidence(&same, &group), (1.0, false));

        let mut swapped = anchor.clone();
        std::mem::swap(&mut swapped.home_team, &mut swapped.away_team);
        std::mem::swap(
            &mut swapped.home_team_normalized,
            &mut swapped.away_team_normalized,
        );
        assert_eq!(matcher.calculate_confidence(&swapped, &group), (1.0, true));

        let mut ten_minutes = anchor.clone();
        ten_minutes.kickoff = Some("2026-09-25T18:10:00".to_owned());
        assert!((matcher.calculate_confidence(&ten_minutes, &group).0 - 0.96).abs() < 1e-12);
        let mut forty_five = anchor.clone();
        forty_five.kickoff = Some("2026-09-25T18:45:00".to_owned());
        assert!((matcher.calculate_confidence(&forty_five, &group).0 - 0.90).abs() < 1e-12);
        let mut outside = anchor.clone();
        outside.kickoff = Some("2026-09-25T20:01:00".to_owned());
        assert_eq!(matcher.calculate_confidence(&outside, &group).0, 0.0);
        let mut missing = anchor.clone();
        missing.kickoff = None;
        assert!((matcher.calculate_confidence(&missing, &group).0 - 0.93).abs() < 1e-12);
        let mut other_sport = anchor.clone();
        other_sport.sport = "basketball".to_owned();
        assert_eq!(matcher.calculate_confidence(&other_sport, &group).0, 0.0);
    }

    #[test]
    fn football_scorer_reads_every_member_not_only_the_anchor() {
        let mut matcher = matcher();
        let mut anchor = listing("mdshop", "Kashiwa Reysol", "Chiba", "Japan 1", K);
        let mut member = listing("wwin", "Kashiwa Reysol", "JEF United", "Japan 1", K);
        let mut candidate = listing("mozzartbet", "Kashiwa Reysol", "JEF United", "Japan 1", K);
        matcher.normalize_matches(std::slice::from_mut(&mut anchor));
        matcher.normalize_matches(std::slice::from_mut(&mut member));
        matcher.normalize_matches(std::slice::from_mut(&mut candidate));
        let mut group = group_of(&anchor);
        let (alone, _) = matcher.calculate_confidence(&candidate, &group);
        group.matches.push(member);
        let (with_member, swapped) = matcher.calculate_confidence(&candidate, &group);
        assert!(alone < 0.80);
        assert!(with_member >= 0.80);
        assert!(!swapped);
    }

    #[test]
    fn allowlisted_club_aliases_extend_to_listed_sides() {
        let first = listing("mbet", "AEK U19", "Opponent U19", "Youth Cup U19", K);
        let second = listing("wwin", "AEK Atena U19", "Opponent U19", "Youth Cup U19", K);
        assert_eq!(
            matcher_with_aliases(&["AEK|AEK Atena"])
                .group_matches(&mut [first.clone(), second.clone()])
                .len(),
            1
        );
        let mut matcher = matcher_with_aliases(&["AEK|AEK Atena"]);
        matcher.normalize_matches(&mut [first, second]);
        assert!(matcher.gate.is_allowlisted("AEK U19", "AEK Atena U19"));
    }

    #[test]
    fn normalization_is_idempotent_and_retains_the_books_spelling() {
        let mut matcher = matcher();
        let mut football = listing(
            "mbet",
            "U21/Millwall",
            "Sheffield Utd.",
            "PREMIER LIGA KUP U21",
            K,
        );
        football.sport = "NOGOMET".to_owned();
        let mut tennis = listing("wwin", "(SRB) Zverev A.", "Thiem D.", "ATP - Paris", K);
        tennis.sport = "tenis".to_owned();
        let mut rows = [football, tennis];
        matcher.normalize_matches(&mut rows);
        let once = rows.clone();
        matcher.normalize_matches(&mut rows);
        assert_eq!(rows, once);
        assert_eq!(rows[0].sport, FOOTBALL);
        assert_eq!(rows[0].home_team, "Millwall U21");
        assert_eq!(rows[0].home_team_source, "U21/Millwall");
        assert_eq!(rows[0].category_tags, ["U21"]);
        assert_eq!(rows[1].sport, TENNIS);
        assert_eq!(rows[1].home_team, "Zverev A");
        assert_eq!(rows[1].home_team_source, "(SRB) Zverev A.");
    }

    #[test]
    fn kickoff_window_pruning_keeps_neighbouring_edges_and_no_kickoff_semantics() {
        let window = config().capabilities.thresholds.kickoff_window_minutes;
        let base_bucket = kickoff_window(Some("2030-01-01T00:00:00"), window).unwrap();
        let edge = datetime_utc((base_bucket + 1) as f64 * window * 60.0);
        let before = (edge - chrono::Duration::minutes(1))
            .format("%Y-%m-%dT%H:%M:%S")
            .to_string();
        let after = (edge + chrono::Duration::minutes(1))
            .format("%Y-%m-%dT%H:%M:%S")
            .to_string();
        assert_ne!(
            kickoff_window(Some(&before), window),
            kickoff_window(Some(&after), window)
        );
        let groups = matcher().group_matches(&mut [
            listing(
                "mbet",
                "Zzyzx Rovers",
                "Qwerty Athletic",
                "Some Unmapped Cup 7",
                &before,
            ),
            listing(
                "wwin",
                "Zzyzx Rovers",
                "Qwerty Athletic",
                "Some Unmapped Cup 7",
                &after,
            ),
        ]);
        assert_eq!(groups.len(), 1);
        assert_eq!(kickoff_window(None, window), None);
        assert_eq!(kickoff_window(Some(K), 0.0), None);

        let edge = edge.format("%Y-%m-%dT%H:%M:%S").to_string();
        let mut missing = listing(
            "wwin",
            "Zzyzx Rovers",
            "Qwerty Athletic",
            "Some Unmapped Cup 7",
            &edge,
        );
        missing.kickoff = None;
        assert!(matcher()
            .group_matches(&mut [
                listing(
                    "mbet",
                    "Zzyzx Rovers",
                    "Qwerty Athletic",
                    "Some Unmapped Cup 7",
                    &edge
                ),
                missing,
            ])
            .is_empty());
        let far = datetime_utc(parse_timestamp(&edge).unwrap() + window * 180.0)
            .format("%Y-%m-%dT%H:%M:%S")
            .to_string();
        assert!(matcher()
            .group_matches(&mut [
                listing(
                    "mbet",
                    "Zzyzx Rovers",
                    "Qwerty Athletic",
                    "Some Unmapped Cup 7",
                    &edge
                ),
                listing(
                    "wwin",
                    "Zzyzx Rovers",
                    "Qwerty Athletic",
                    "Some Unmapped Cup 7",
                    &far
                ),
            ])
            .is_empty());
    }

    #[test]
    fn betradar_identity_crosses_league_spellings_but_never_sports() {
        let mut first = listing("mdshop", "Man. City", "Arsenal", "England 1", K);
        first.betradar_id = "111".to_owned();
        let mut second = listing(
            "wwin",
            "Manchester City FC",
            "Arsenal London",
            "Premier League",
            K,
        );
        second.betradar_id = "111".to_owned();
        let groups = matcher().group_matches(&mut [first.clone(), second.clone()]);
        assert_eq!(groups.len(), 1);
        assert!(groups[0]
            .evidence
            .iter()
            .any(|item| item.rule == "team_identity" && item.reason == "betradar_id"));

        second.sport = "basketball".to_owned();
        assert!(matcher().group_matches(&mut [first, second]).is_empty());
    }

    #[test]
    fn nonfootball_date_index_accepts_a_midnight_boundary_fixture() {
        let mut first = listing(
            "mbet",
            "Zverev A",
            "Thiem D",
            "ATP Paris",
            "2026-09-25T23:59:00",
        );
        first.sport = TENNIS.to_owned();
        let mut second = listing(
            "wwin",
            "Zverev A",
            "Thiem D",
            "Paris",
            "2026-09-26T00:01:00",
        );
        second.sport = TENNIS.to_owned();
        let groups = matcher().group_matches(&mut [first, second]);
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0].sport, TENNIS);
        assert_eq!(groups[0].matches.len(), 2);
    }

    #[test]
    fn unmapped_league_does_not_anchor_before_the_specific_league() {
        let mut ledger = MappingLedger::new("unused-matcher-fingerprint.json");
        let mut detail = Map::new();
        detail.insert(
            "teams".to_owned(),
            Value::Array(
                ["Stuttgart", "Werder", "Werder Bremen", "Mainz"]
                    .into_iter()
                    .map(|team| Value::String(team.to_owned()))
                    .collect(),
            ),
        );
        for league in ["bundesliga", "germany, bundesliga"] {
            ledger
                .accept(
                    "league_fingerprint",
                    league,
                    &[Evidence::new("league_fingerprint").with_detail(detail.clone())],
                    "teams",
                )
                .unwrap();
        }
        let mut matcher = MatchMatcher::new(
            config(),
            Some(Arc::new(ledger)),
            alias_allowlist_from_config(config()),
            equivalences_from_config(config()),
            None,
        );
        let mut betole = listing(
            "betole",
            "Stuttgart",
            "Werder Bremen",
            "Germany, Bundesliga",
            K,
        );
        let mut mozzart = listing("mozzartbet", "Stuttgart", "Werder", "Bundesliga", K);
        let mut mdshop = listing("mdshop", "Stuttgart", "Werder Bremen", "Bundesliga", K);
        betole.event_id = "betole".to_owned();
        mozzart.event_id = "mozzart".to_owned();
        mdshop.event_id = "mdshop".to_owned();
        let groups = matcher.group_matches(&mut [betole, mozzart, mdshop]);
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0].league, "bundesliga");
        assert_eq!(
            groups[0]
                .matches
                .iter()
                .map(|member| member.bookmaker.as_str())
                .collect::<BTreeSet<_>>(),
            BTreeSet::from(["betole", "mdshop", "mozzartbet"])
        );
    }

    #[test]
    fn league_fingerprint_uses_set_subset_not_lexicographic_order() {
        // The smaller team set sorts after the larger one lexicographically
        // ("stuttgart" > "bayern"), but Python's set `<` still proves that the
        // fixture belongs to the more specific competition.
        let mut small = Map::new();
        small.insert(
            "teams".to_owned(),
            Value::Array(
                ["Stuttgart", "Werder", "Zurich"]
                    .into_iter()
                    .map(|team| Value::String(team.to_owned()))
                    .collect(),
            ),
        );
        let mut large = Map::new();
        large.insert(
            "teams".to_owned(),
            Value::Array(
                ["Bayern", "Stuttgart", "Werder", "Zurich"]
                    .into_iter()
                    .map(|team| Value::String(team.to_owned()))
                    .collect(),
            ),
        );
        let mut ledger = MappingLedger::new("unused-matcher-subset.json");
        for (league, detail) in [("bundesliga", small), ("bundesliga_2", large)] {
            ledger
                .accept(
                    "league_fingerprint",
                    league,
                    &[Evidence::new("league_fingerprint").with_detail(detail)],
                    "teams",
                )
                .unwrap();
        }
        let mut matcher = MatchMatcher::new(
            config(),
            Some(Arc::new(ledger)),
            Vec::new(),
            Vec::new(),
            None,
        );
        let mut rows = [
            listing("mdshop", "Stuttgart", "Werder", "Bundesliga", K),
            listing("mbet", "Stuttgart", "Werder", "2. Bundesliga", K),
        ];
        matcher.normalize_matches(&mut rows);
        assert_eq!(rows[0].league_normalized, "bundesliga");
        assert_eq!(rows[1].league_normalized, "bundesliga_2");

        let gate = matcher
            .gate
            .as_any()
            .downcast_ref::<CertaintyGate>()
            .unwrap();
        let result = gate.evaluate_pair(&rows[0], &rows[1]);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(result
            .evidence
            .iter()
            .any(|item| item.reason == "league_fingerprint"));
    }

    #[test]
    fn report_has_the_exact_json_shape_and_event_ids() {
        let matcher = matcher();
        let mut member = listing("mbet", "Alpha", "Beta", "Raw League", K);
        member.event_id = "event-42".to_owned();
        member.markets = vec![market(
            "match_result",
            &[("1", 2.0), ("X", 3.0), ("2", 4.0)],
        )];
        let group = MatchGroup {
            canonical_home: "alpha".to_owned(),
            canonical_away: "beta".to_owned(),
            sport: FOOTBALL.to_owned(),
            league: "league".to_owned(),
            kickoff: Some("2026-09-25T18:00:00+02:00".to_owned()),
            matches: vec![member],
            status: VERIFIED.to_owned(),
            evidence: vec![MatchEvidence {
                rule: "team_identity".to_owned(),
                source: "rule".to_owned(),
                confidence: 0.75,
                reason: "exact".to_owned(),
                league_pair: vec!["a".to_owned(), "b".to_owned()],
                kickoff_delta_minutes: Some(0.0),
                allowlist_entries: vec!["alias".to_owned()],
                evidence_keys: vec!["key".to_owned()],
            }],
        };
        assert_eq!(
            matcher.get_match_report(std::slice::from_ref(&group)),
            json!([{
                "group_id": 1,
                "sport": "football",
                "canonical_match": "alpha vs beta",
                "league": "league",
                "kickoff": "2026-09-25T18:00:00+02:00",
                "status": "verified",
                "bookmakers": [{
                    "bookmaker": "mbet",
                    "event_id": "event-42",
                    "home_team_raw": "Alpha",
                    "away_team_raw": "Beta",
                    "home_normalized": "",
                    "away_normalized": "",
                    "league_raw": "Raw League",
                    "league_normalized": "",
                    "num_markets": 1
                }],
                "evidence": [{
                    "rule": "team_identity",
                    "source": "rule",
                    "confidence": 0.75,
                    "reason": "exact",
                    "league_pair": ["a", "b"],
                    "kickoff_delta_minutes": 0.0,
                    "allowlist_entries": ["alias"],
                    "evidence_keys": ["key"]
                }]
            }])
        );
        assert_eq!(matcher.get_match_report(&[]), json!([]));
        let mut fractional = group.clone();
        fractional.kickoff = Some("2026-09-25T18:00:00.120000Z".to_owned());
        assert_eq!(
            matcher.get_match_report(&[fractional.clone()])[0]["kickoff"],
            "2026-09-25T18:00:00.120000+00:00"
        );
        fractional.kickoff = None;
        assert_eq!(
            matcher.get_match_report(&[fractional])[0]["kickoff"],
            "unknown"
        );
    }

    #[test]
    fn matcher_can_move_to_the_post_scrape_worker_thread() {
        fn assert_send<T: Send>() {}
        assert_send::<MatchMatcher>();
    }

    #[test]
    fn candidate_adapter_exposes_the_scans_config_equivalences_and_ledger() {
        let ledger = Arc::new(MappingLedger::new("unused-candidate-adapter.json"));
        let equivalences = BTreeSet::from([("left_league".to_owned(), "right_league".to_owned())]);
        let configured = MatchMatcher::new(
            config(),
            Some(ledger.clone()),
            Vec::new(),
            equivalences.clone(),
            None,
        );
        assert_eq!(configured.candidate_config().root, config().root);
        assert_eq!(configured.candidate_equivalences(), &equivalences);
        assert!(std::ptr::eq(
            configured.candidate_ledger().unwrap(),
            ledger.as_ref()
        ));
        assert!(!matcher().candidate_equivalences().is_empty());
    }

    struct RuleGate {
        inner: CertaintyGate,
        rule: Box<dyn Fn(&Match, &MatchGroup) -> String + Send + Sync>,
        calls: std::sync::Mutex<Vec<(String, Vec<String>)>>,
    }

    impl MatchGate for RuleGate {
        fn as_any(&self) -> &dyn std::any::Any {
            self
        }

        fn evaluate(&self, match_row: &Match, group: &MatchGroup) -> GateResult {
            self.calls.lock().unwrap().push((
                match_row.event_id.clone(),
                group
                    .matches
                    .iter()
                    .map(|member| member.event_id.clone())
                    .collect(),
            ));
            match (self.rule)(match_row, group).as_str() {
                "verified_swapped" => GateResult {
                    status: VERIFIED.to_owned(),
                    reasons: Vec::new(),
                    evidence: Vec::new(),
                    is_swapped: true,
                },
                "verified" => GateResult {
                    status: VERIFIED.to_owned(),
                    reasons: Vec::new(),
                    evidence: Vec::new(),
                    is_swapped: false,
                },
                _ => GateResult {
                    status: crate::certainty::SUGGESTED.to_owned(),
                    reasons: vec!["team_unresolved:x".to_owned()],
                    evidence: Vec::new(),
                    is_swapped: false,
                },
            }
        }

        fn is_allowlisted(&self, left: &str, right: &str) -> bool {
            self.inner.is_allowlisted(left, right)
        }

        fn ledger_alias(
            &self,
            left: &str,
            right: &str,
            left_source: &str,
            right_source: &str,
        ) -> bool {
            self.inner
                .ledger_alias(left, right, left_source, right_source)
        }

        fn is_mapped_league(&self, league: &str) -> bool {
            self.inner.is_mapped_league(league)
        }

        fn pooled_pair(&self, left: &str, right: &str) -> bool {
            self.inner.pooled_pair(left, right)
        }

        fn pooled_partners(&self, league: &str) -> BTreeSet<String> {
            self.inner.pooled_partners(league)
        }

        fn alias_allowlist_mut(&mut self) -> &mut BTreeSet<String> {
            &mut self.inner.alias_allowlist
        }
    }

    fn matcher_with_rule(
        rule: impl Fn(&Match, &MatchGroup) -> String + Send + Sync + 'static,
    ) -> MatchMatcher {
        let mut matcher = MatchMatcher::new(config(), None, Vec::new(), Vec::new(), None);
        matcher.gate = Box::new(RuleGate {
            inner: CertaintyGate::new(
                config(),
                BTreeSet::new(),
                BTreeSet::new(),
                None,
                config().capabilities.thresholds.verified_kickoff_minutes,
            ),
            rule: Box::new(rule),
            calls: std::sync::Mutex::new(Vec::new()),
        });
        matcher
    }

    fn synthetic_listing(book: &str, home: &str, away: &str, league: &str, event: &str) -> Match {
        let mut row = listing(book, home, away, league, K);
        row.event_id = event.to_owned();
        row
    }

    #[test]
    fn second_pass_joins_a_lone_listing_once_its_proof_arrives() {
        let a = synthetic_listing("mdshop", "Sarajevo", "Zeljeznicar", "same", "a");
        let b = synthetic_listing("mbet", "FK Sarajevo", "Zeljeznicar", "same", "b");
        let c = synthetic_listing("betole", "Sarajevo", "Zeljeznicar", "same", "c");
        let mut matcher = matcher_with_rule(|match_row, group| {
            let ids: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect();
            match match_row.event_id.as_str() {
                "a" if ids.contains("b") && ids.contains("c") => "verified",
                "b" if ids == BTreeSet::from(["c"]) => "verified",
                "c" if ids == BTreeSet::from(["b"]) => "verified",
                _ => "suggested",
            }
            .to_owned()
        });
        let groups = matcher.group_matches(&mut [a, c, b]);
        assert_eq!(groups.len(), 1);
        assert_eq!(member_ids(&groups)[0].len(), 3);
    }

    #[test]
    fn second_pass_keeps_a_refused_lone_listing_out_and_runs_only_once() {
        let a = synthetic_listing("mdshop", "Sarajevo", "Zeljeznicar", "same", "a");
        let b = synthetic_listing("mbet", "FK Sarajevo", "Zeljeznicar", "same", "b");
        let c = synthetic_listing("betole", "Sarajevo", "Zeljeznicar", "same", "c");
        let mut matcher = matcher_with_rule(|match_row, group| {
            let ids: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect();
            match match_row.event_id.as_str() {
                "b" | "c" if ids.iter().any(|id| matches!(*id, "b" | "c")) => "verified",
                _ => "suggested",
            }
            .to_owned()
        });
        let groups = matcher.group_matches(&mut [a, b, c]);
        assert_eq!(groups.len(), 1);
        assert_eq!(
            groups[0]
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect::<BTreeSet<_>>(),
            BTreeSet::from(["b", "c"])
        );
        let calls = matcher
            .gate
            .as_any()
            .downcast_ref::<RuleGate>()
            .unwrap()
            .calls
            .lock()
            .unwrap();
        assert!(calls.iter().all(|(_, members)| !members.is_empty()));
    }

    #[test]
    fn second_pass_honors_a_swapped_verdict_for_teams_and_prices() {
        let a = synthetic_listing("mdshop", "Sarajevo", "Zeljeznicar", "same", "a");
        let b = synthetic_listing("mbet", "Sarajevo", "Zeljeznicar", "same", "b");
        let c = synthetic_listing("betole", "Zeljeznicar", "Sarajevo", "same", "c");
        let mut matcher = matcher_with_rule(|match_row, group| {
            let ids: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect();
            match match_row.event_id.as_str() {
                "a" if ids.contains("c") => "verified_swapped",
                "c" if ids == BTreeSet::from(["b"]) => "verified",
                "b" if ids == BTreeSet::from(["c"]) => "verified",
                _ => "suggested",
            }
            .to_owned()
        });
        let groups = matcher.group_matches(&mut [a, c, b]);
        let swapped = groups[0]
            .matches
            .iter()
            .find(|member| member.event_id == "a")
            .unwrap();
        assert_eq!(swapped.home_team, "Zeljeznicar");
        assert_eq!(swapped.away_team, "Sarajevo");
        assert_eq!(swapped.markets[0].odds[0].label, "2");
    }

    fn split_fixture() -> Vec<Match> {
        [
            synthetic_listing("mdshop", "Sarajevo", "Zeljeznicar", "a", "a"),
            synthetic_listing("mbet", "Sarajevo", "Zeljeznicar", "b", "b"),
            synthetic_listing("betole", "Sarajevo", "Zeljeznicar", "c", "c"),
            synthetic_listing("maxbet", "Sarajevo", "Zeljeznicar", "d", "d"),
        ]
        .into_iter()
        .collect()
    }

    #[test]
    fn merge_pass_moves_a_whole_split_group_only_when_every_member_verifies() {
        let mut matcher = matcher_with_rule(|match_row, group| {
            let ids: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect();
            let own = if matches!(match_row.event_id.as_str(), "a" | "b") {
                ids.is_subset(&BTreeSet::from(["a", "b"]))
            } else {
                ids.is_subset(&BTreeSet::from(["c", "d"]))
            };
            let finished_other = if matches!(match_row.event_id.as_str(), "a" | "b") {
                BTreeSet::from(["c", "d"]).is_subset(&ids)
            } else {
                BTreeSet::from(["a", "b"]).is_subset(&ids)
            };
            if own || finished_other {
                "verified"
            } else {
                "suggested"
            }
            .to_owned()
        });
        let groups = matcher.group_matches(&mut split_fixture());
        assert_eq!(groups.len(), 1);
        assert_eq!(member_ids(&groups)[0].len(), 4);
    }

    #[test]
    fn merge_pass_leaves_a_group_whole_when_one_member_refuses() {
        let mut matcher = matcher_with_rule(|match_row, group| {
            let ids: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect();
            let verified = match match_row.event_id.as_str() {
                "a" => {
                    ids.is_subset(&BTreeSet::from(["a", "b"]))
                        || BTreeSet::from(["c", "d"]).is_subset(&ids)
                }
                "b" => ids.is_subset(&BTreeSet::from(["a", "b"])),
                _ => ids.is_subset(&BTreeSet::from(["c", "d"])),
            };
            if verified { "verified" } else { "suggested" }.to_owned()
        });
        let groups = matcher.group_matches(&mut split_fixture());
        assert_eq!(groups.len(), 2);
        let mut sizes: Vec<usize> = member_ids(&groups).iter().map(BTreeSet::len).collect();
        sizes.sort();
        assert_eq!(sizes, [2, 2]);
    }

    #[test]
    fn merge_pass_never_merges_groups_sharing_a_bookmaker() {
        let mut rows = split_fixture();
        rows[2].bookmaker = "mdshop".to_owned();
        rows.push(synthetic_listing(
            "betole",
            "Sarajevo",
            "Zeljeznicar",
            "e",
            "e",
        ));
        let mut matcher = matcher_with_rule(|match_row, group| {
            let ids: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.event_id.as_str())
                .collect();
            let verified = if matches!(match_row.event_id.as_str(), "a" | "b") {
                ids.is_subset(&BTreeSet::from(["a", "b"]))
                    || BTreeSet::from(["c", "d", "e"]).is_subset(&ids)
            } else {
                ids.is_subset(&BTreeSet::from(["c", "d", "e"]))
            };
            if verified { "verified" } else { "suggested" }.to_owned()
        });
        let groups = matcher.group_matches(&mut rows);
        assert_eq!(groups.len(), 2);
        for group in groups {
            let books: BTreeSet<&str> = group
                .matches
                .iter()
                .map(|member| member.bookmaker.as_str())
                .collect();
            assert_eq!(books.len(), group.matches.len());
        }
    }
}
