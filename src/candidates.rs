//! Review-candidate diagnostics. Ported from `server/candidate_*.py`.
//!
//! This module only describes pairs the certainty gate refused. It never
//! approves or applies a mapping, changes a candidate's status, or upgrades a
//! pairing. Hypothetical mappings live on throwaway gates constructed without
//! the matcher's alias allowlist or evidence ledger.

use crate::capabilities::Capabilities;
use crate::certainty::{CertaintyGate, VERIFIED};
use crate::config::Config;
use crate::deeplinks::Deeplinks;
use crate::evidence::{league_equivalence_key, team_alias_key, MappingLedger};
use crate::fuzzy::{partial_ratio, token_set_ratio};
use crate::models::{
    CandidateRemediation, CandidateReview, Match, MatchGroup, PairSide, RemediationProposal,
    TeamPositionPair,
};
use crate::name_identity::{is_python_whitespace, raw_team_key};
use crate::normalizer::TeamNormalizer;
use crate::time::{format_naive_iso, parse_timestamp, py_round};
use hex::encode;
use indexmap::IndexMap;
use rustc_hash::{FxHashMap, FxHashSet};
use serde_json::{Map, Value};
use sha1::{Digest, Sha1};
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use unicode_casefold::UnicodeCaseFold;

pub const CANDIDATE_BUCKET_SECONDS: i64 = 1_800;
pub const CANDIDATE_TEAM_SIM_MIN: f64 = 70.0;
pub const CANDIDATE_TRIM_FACTOR: usize = 4;
/// Below this many bucket pairs the scoped threads cost more than they save.
pub const PARALLEL_PAIR_MIN: usize = 8_192;
pub const LINK_REJECTION_REASONS: [&str; 2] = ["link_unverified", "no_event_link"];
pub const PROPOSAL_NOTE: &str =
    "Proposal only: nothing here writes an alias, the ledger or a gate verdict.";

/// The small, read-only part of `MatchMatcher` candidate diagnostics needs.
///
/// The ledger is an explicit collector argument. This adapter exposes only the
/// scan's configuration and declared league equivalences; it deliberately has
/// no alias-allowlist or evidence access, so candidate discovery cannot inherit
/// either as trust.
pub trait CandidateMatcher {
    fn candidate_config(&self) -> &Config;
    fn candidate_equivalences(&self) -> &BTreeSet<(String, String)>;
    /// The scan's immutable normalizer and link declarations, when the caller
    /// owns them. Candidate gates only read them; a `None` default keeps the
    /// narrow test seams building their own.
    fn candidate_shared(&self) -> Option<SharedGateResources> {
        None
    }
}

/// One scan's read-only gate inputs, shared by every gate it builds.
#[derive(Clone)]
pub struct SharedGateResources {
    pub normalizer: Arc<TeamNormalizer>,
    pub deeplinks: Arc<Deeplinks>,
}

impl SharedGateResources {
    pub fn load(config: &Config) -> Self {
        Self {
            normalizer: Arc::new(TeamNormalizer::new(config)),
            deeplinks: Arc::new(Deeplinks::new(config)),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct CandidateResult {
    pub candidates: IndexMap<String, CandidateReview>,
    pub totals: Value,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TeamTokens {
    pub home: String,
    pub away: String,
    pub home_tokens: BTreeSet<String>,
    pub away_tokens: BTreeSet<String>,
    pub all_tokens: BTreeSet<String>,
    pub home_bigrams: BTreeSet<String>,
    pub away_bigrams: BTreeSet<String>,
    pub all_bigrams: BTreeSet<String>,
}

impl TeamTokens {
    pub fn of(match_row: &Match) -> Self {
        let home = if match_row.home_team_normalized.is_empty() {
            match_row.home_team.as_str()
        } else {
            match_row.home_team_normalized.as_str()
        };
        let away = if match_row.away_team_normalized.is_empty() {
            match_row.away_team.as_str()
        } else {
            match_row.away_team_normalized.as_str()
        };
        let home_tokens = python_tokens(home);
        let away_tokens = python_tokens(away);
        let home_bigrams = bigrams(home);
        let away_bigrams = bigrams(away);
        Self {
            home: home.to_owned(),
            away: away.to_owned(),
            all_tokens: home_tokens
                .union(&away_tokens)
                .cloned()
                .collect::<BTreeSet<_>>(),
            all_bigrams: home_bigrams
                .union(&away_bigrams)
                .cloned()
                .collect::<BTreeSet<_>>(),
            home_tokens,
            away_tokens,
            home_bigrams,
            away_bigrams,
        }
    }
}

/// A queued candidate plus the evidence used to rank it.
#[derive(Debug, Clone, PartialEq)]
pub struct FoundPair {
    pub candidate: CandidateReview,
    pub alias_actionable: bool,
    pub closeable: bool,
    pub human_blockers: usize,
    pub kickoff_delta_minutes: f64,
    pub team_similarity: f64,
}

/// The Python `pair_priority` tuple, with a total order for floating-point
/// kickoff and similarity values.
#[derive(Debug, Clone, PartialEq)]
pub struct PairPriority {
    pub not_closeable: bool,
    pub not_alias_actionable: bool,
    pub human_blockers: usize,
    pub kickoff_delta_minutes: f64,
    pub negative_team_similarity: f64,
    pub candidate_id: String,
}

impl PairPriority {
    pub fn of(pair: &FoundPair) -> Self {
        Self {
            not_closeable: !pair.closeable,
            not_alias_actionable: !pair.alias_actionable,
            human_blockers: pair.human_blockers,
            kickoff_delta_minutes: pair.kickoff_delta_minutes,
            negative_team_similarity: -pair.team_similarity,
            candidate_id: pair.candidate.id.clone(),
        }
    }

    fn cmp(&self, other: &Self) -> Ordering {
        self.not_closeable
            .cmp(&other.not_closeable)
            .then_with(|| self.not_alias_actionable.cmp(&other.not_alias_actionable))
            .then_with(|| self.human_blockers.cmp(&other.human_blockers))
            .then_with(|| {
                self.kickoff_delta_minutes
                    .total_cmp(&other.kickoff_delta_minutes)
            })
            .then_with(|| {
                self.negative_team_similarity
                    .total_cmp(&other.negative_team_similarity)
            })
            .then_with(|| self.candidate_id.cmp(&other.candidate_id))
    }
}

impl Ord for PairPriority {
    fn cmp(&self, other: &Self) -> Ordering {
        PairPriority::cmp(self, other)
    }
}

impl PartialOrd for PairPriority {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(Ord::cmp(self, other))
    }
}

impl Eq for PairPriority {}

pub fn pair_priority(pair: &FoundPair) -> PairPriority {
    PairPriority::of(pair)
}

fn compare_found_pairs(left: &FoundPair, right: &FoundPair) -> Ordering {
    (!left.closeable)
        .cmp(&(!right.closeable))
        .then_with(|| (!left.alias_actionable).cmp(&(!right.alias_actionable)))
        .then_with(|| left.human_blockers.cmp(&right.human_blockers))
        .then_with(|| {
            left.kickoff_delta_minutes
                .total_cmp(&right.kickoff_delta_minutes)
        })
        .then_with(|| right.team_similarity.total_cmp(&left.team_similarity))
        .then_with(|| left.candidate.id.cmp(&right.candidate.id))
}

fn python_tokens(text: &str) -> BTreeSet<String> {
    text.split(is_python_whitespace)
        .filter(|token| !token.is_empty())
        .map(str::to_owned)
        .collect()
}

/// Return the character bigrams of a team string, including Python's padding.
pub fn bigrams(text: &str) -> BTreeSet<String> {
    let padded = format!(" {text} ");
    let chars: Vec<char> = padded.chars().collect();
    chars
        .windows(2)
        .map(|window| window.iter().collect())
        .collect()
}

/// Cheap "this pair is not hopeless" test, run before the fuzzy scorer.
pub fn shares_any_signal(left: &TeamTokens, right: &TeamTokens) -> bool {
    !(left.all_tokens.is_disjoint(&right.all_tokens)
        && left.all_bigrams.is_disjoint(&right.all_bigrams)
        && !token_run_shared(left, right))
}

fn token_run_shared(left: &TeamTokens, right: &TeamTokens) -> bool {
    left.home.contains(&right.home)
        || right.home.contains(&left.home)
        || left.home.contains(&right.away)
        || right.away.contains(&left.home)
        || left.away.contains(&right.home)
        || right.home.contains(&left.away)
        || left.away.contains(&right.away)
        || right.away.contains(&left.away)
}

fn slot_shares_signal(
    first: &str,
    second: &str,
    first_tokens: &BTreeSet<String>,
    second_tokens: &BTreeSet<String>,
    first_bigrams: &BTreeSet<String>,
    second_bigrams: &BTreeSet<String>,
) -> bool {
    !first_tokens.is_disjoint(second_tokens)
        || !first_bigrams.is_disjoint(second_bigrams)
        || first.contains(second)
        || second.contains(first)
}

/// A ratio function for one walk. The scan scores the same two team spellings
/// once per book pair, so the walk uses the memoizing implementation while a
/// standalone call keeps the plain, allocation-free one.
trait RatioScorer {
    fn score(&mut self, left: &str, right: &str) -> f64;
}

struct PlainScorer;

impl RatioScorer for PlainScorer {
    fn score(&mut self, left: &str, right: &str) -> f64 {
        token_set_ratio(left, right)
    }
}

/// Interning ids make the memo key cheap: one scan has far fewer distinct team
/// spellings than match pairs.
struct MemoScorer<'a> {
    ids: &'a FxHashMap<String, u32>,
    values: &'a mut FxHashMap<(u32, u32), f64>,
}

impl RatioScorer for MemoScorer<'_> {
    fn score(&mut self, left: &str, right: &str) -> f64 {
        let key = (
            self.ids
                .get(left)
                .copied()
                .expect("every scored name is interned"),
            self.ids
                .get(right)
                .copied()
                .expect("every scored name is interned"),
        );
        if let Some(cached) = self.values.get(&key) {
            return *cached;
        }
        let value = token_set_ratio(left, right);
        self.values.insert(key, value);
        value
    }
}

/// Best token-set overlap over both team orders. This is a ranking score, not
/// an identity decision.
pub fn team_similarity(left: &TeamTokens, right: &TeamTokens) -> f64 {
    team_similarity_with(left, right, &mut PlainScorer)
}

fn team_similarity_with(
    left: &TeamTokens,
    right: &TeamTokens,
    scorer: &mut impl RatioScorer,
) -> f64 {
    if !shares_any_signal(left, right) {
        return 0.0;
    }
    let mut best: f64 = 0.0;
    for (first, second, first_tokens, second_tokens, first_bigrams, second_bigrams) in [
        (
            &left.home,
            &right.home,
            &left.home_tokens,
            &right.home_tokens,
            &left.home_bigrams,
            &right.home_bigrams,
        ),
        (
            &left.home,
            &right.away,
            &left.home_tokens,
            &right.away_tokens,
            &left.home_bigrams,
            &right.away_bigrams,
        ),
        (
            &left.away,
            &right.home,
            &left.away_tokens,
            &right.home_tokens,
            &left.away_bigrams,
            &right.home_bigrams,
        ),
        (
            &left.away,
            &right.away,
            &left.away_tokens,
            &right.away_tokens,
            &left.away_bigrams,
            &right.away_bigrams,
        ),
    ] {
        if !slot_shares_signal(
            first,
            second,
            first_tokens,
            second_tokens,
            first_bigrams,
            second_bigrams,
        ) {
            continue;
        }
        best = best.max(scorer.score(first, second));
        if best == 100.0 {
            break;
        }
    }
    best
}

/// Return the kickoff bucket a match belongs to, or `None` when unreadable.
pub fn kickoff_bucket(match_row: &Match) -> Option<i64> {
    let kickoff = match_row.kickoff.as_deref().and_then(parse_timestamp)?;
    Some((kickoff / CANDIDATE_BUCKET_SECONDS as f64).floor() as i64)
}

pub fn match_event_ref(match_row: &Match) -> String {
    if match_row.match_code.is_empty() {
        match_row.event_id.clone()
    } else {
        match_row.match_code.clone()
    }
}

pub fn match_side_key(match_row: &Match) -> String {
    format!("{}|{}", match_row.bookmaker, match_event_ref(match_row))
}

/// Absolute kickoff gap in minutes; an unreadable kickoff ranks last.
pub fn kickoff_delta_minutes(left: &Match, right: &Match) -> f64 {
    match (
        left.kickoff.as_deref().and_then(parse_timestamp),
        right.kickoff.as_deref().and_then(parse_timestamp),
    ) {
        (Some(first), Some(second)) => (first - second).abs() / 60.0,
        _ => f64::INFINITY,
    }
}

/// Order-independent identity of a pair from both raw claims.
pub fn canonical_pair_key(left: &Match, right: &Match) -> String {
    fn side(match_row: &Match) -> String {
        format!(
            "{}|{}|{}",
            match_side_key(match_row),
            match_row.home_team,
            match_row.away_team
        )
    }
    let mut sides = [side(left), side(right)];
    sides.sort();
    sides.join("||")
}

/// Stable 16-character SHA-1 review id, matching Python's truncated hexdigest.
pub fn candidate_id(canonical_key: &str) -> String {
    let digest = Sha1::digest(canonical_key.as_bytes());
    encode(digest)[..16].to_owned()
}

pub fn decision_premise(link_blocked: bool) -> String {
    format!("link_blocked={}", i32::from(link_blocked))
}

/// Parse both the current `{decisions, premises}` suppression document and the
/// legacy flat `id -> decision` document. Invalid records grant no suppression.
pub fn suppression_state(suppressed: &Value) -> (BTreeSet<String>, BTreeMap<String, String>) {
    let Some(object) = suppressed.as_object() else {
        return (BTreeSet::new(), BTreeMap::new());
    };
    let decisions = object
        .get("decisions")
        .and_then(Value::as_object)
        .unwrap_or(object);
    let decided = decisions
        .iter()
        .filter(|(_, decision)| matches!(decision.as_str(), Some("approved" | "rejected")))
        .map(|(id, _)| id.clone())
        .collect();
    let premises = object
        .get("premises")
        .and_then(Value::as_object)
        .map(|values| {
            values
                .iter()
                .filter_map(|(id, premise)| {
                    premise
                        .as_str()
                        .map(|premise| (id.clone(), premise.to_owned()))
                })
                .collect()
        })
        .unwrap_or_default();
    (decided, premises)
}

pub fn decision_still_stands(
    candidate_id: &str,
    link_blocked: bool,
    premises: &BTreeMap<String, String>,
) -> bool {
    premises
        .get(candidate_id)
        .is_none_or(|recorded| recorded == &decision_premise(link_blocked))
}

fn verified_group_index(groups: &[MatchGroup]) -> BTreeMap<String, usize> {
    let mut index = BTreeMap::new();
    for (number, group) in groups.iter().enumerate() {
        for match_row in &group.matches {
            index.entry(match_side_key(match_row)).or_insert(number);
        }
    }
    index
}

fn normalized_team(match_row: &Match, home: bool) -> &str {
    let normalized = if home {
        match_row.home_team_normalized.as_str()
    } else {
        match_row.away_team_normalized.as_str()
    };
    if normalized.is_empty() {
        if home {
            match_row.home_team.as_str()
        } else {
            match_row.away_team.as_str()
        }
    } else {
        normalized
    }
}

fn slot_agreement(
    left_home: &str,
    left_away: &str,
    right_home: &str,
    right_away: &str,
    scorer: &mut impl RatioScorer,
) -> f64 {
    scorer.score(left_home, right_home) + scorer.score(left_away, right_away)
}

/// Pair each team slot with the better-agreeing orientation. Ties stay direct.
pub fn team_positions(left: &Match, right: &Match) -> Vec<TeamPositionPair> {
    team_positions_with(left, right, &mut PlainScorer)
}

fn team_positions_with(
    left: &Match,
    right: &Match,
    scorer: &mut impl RatioScorer,
) -> Vec<TeamPositionPair> {
    let left_home = normalized_team(left, true);
    let left_away = normalized_team(left, false);
    let right_home = normalized_team(right, true);
    let right_away = normalized_team(right, false);
    let direct = slot_agreement(left_home, left_away, right_home, right_away, scorer);
    let swapped = slot_agreement(left_home, left_away, right_away, right_home, scorer);
    let (home_b, away_b) = if direct >= swapped {
        (right.home_team.as_str(), right.away_team.as_str())
    } else {
        (right.away_team.as_str(), right.home_team.as_str())
    };
    vec![
        TeamPositionPair {
            position: "home".to_owned(),
            team_a: left.home_team.clone(),
            team_b: home_b.to_owned(),
        },
        TeamPositionPair {
            position: "away".to_owned(),
            team_a: left.away_team.clone(),
            team_b: away_b.to_owned(),
        },
    ]
}

pub fn alias_name_key(name: &str) -> String {
    raw_team_key(name)
}

/// One sorted, de-duplicated allowlist entry per genuinely different slot.
pub fn alias_entries(positions: &[TeamPositionPair]) -> Vec<String> {
    positions
        .iter()
        .filter_map(|position| {
            let left = position.team_a.trim_matches(is_python_whitespace);
            let right = position.team_b.trim_matches(is_python_whitespace);
            (alias_name_key(&position.team_a) != alias_name_key(&position.team_b)
                && !position.team_a.contains('|')
                && !position.team_b.contains('|')
                && !left.is_empty()
                && !right.is_empty())
            .then(|| {
                let mut names = [left.to_owned(), right.to_owned()];
                names.sort();
                names.join("|")
            })
        })
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

fn is_link_reason(reason: &str) -> bool {
    LINK_REJECTION_REASONS.contains(&reason)
}

/// Evaluate a hypothetical pair: a replacement alias set, one extra league
/// equivalence and both links settled. The gate is a throwaway built for
/// remediation, so it carries the overrides instead of copying the listings.
fn verified_with(
    gate: &mut CertaintyGate,
    aliases: &[String],
    league: Option<&(String, String)>,
    left: &Match,
    right: &Match,
) -> bool {
    gate.set_alias_allowlist(aliases.iter().cloned().collect());
    gate.set_extra_equivalence(league.cloned());
    gate.evaluate_pair(left, right).status == VERIFIED
}

/// Would the implied aliases clear every human-owned blocker? The supplied
/// gate must be a throwaway gate using the verified kickoff window.
pub fn alias_actionable(
    reasons: &[String],
    positions: &[TeamPositionPair],
    left: &Match,
    right: &Match,
    gate: &mut CertaintyGate,
) -> bool {
    if !reasons
        .iter()
        .all(|reason| is_link_reason(reason) || reason == "team_unresolved")
    {
        return false;
    }
    let entries = alias_entries(positions);
    if entries.is_empty() {
        return false;
    }
    gate.set_alias_allowlist(entries.into_iter().collect());
    gate.set_extra_equivalence(None);
    gate.evaluate_pair(left, right).status == VERIFIED
}

/// Which hypothetical mapping, if any, clears the pair? Nothing is persisted.
#[allow(clippy::too_many_arguments)]
pub fn what_if_action(
    reasons: &[String],
    entries: &[String],
    league_pair: Option<&(String, String)>,
    left: &Match,
    right: &Match,
    gate: &mut CertaintyGate,
    alias_actionable: bool,
) -> String {
    if !reasons
        .iter()
        .filter(|reason| !is_link_reason(reason))
        .all(|reason| matches!(reason.as_str(), "team_unresolved" | "league_mismatch"))
    {
        return "none".to_owned();
    }
    if alias_actionable {
        return "alias".to_owned();
    }
    let Some(league_pair) =
        league_pair.filter(|_| reasons.iter().any(|reason| reason == "league_mismatch"))
    else {
        return "none".to_owned();
    };
    let league_ok = verified_with(gate, &[], Some(league_pair), left, right);
    let both_ok = verified_with(gate, entries, Some(league_pair), left, right);
    match (both_ok, league_ok) {
        (true, true) => "league".to_owned(),
        (true, false) => "alias+league".to_owned(),
        (false, _) => "none".to_owned(),
    }
}

fn mismatched_league_pair(
    left: &Match,
    right: &Match,
    reasons: &[String],
) -> Option<(String, String)> {
    let left_league = if left.league_normalized.is_empty() {
        left.league.as_str()
    } else {
        left.league_normalized.as_str()
    };
    let right_league = if right.league_normalized.is_empty() {
        right.league.as_str()
    } else {
        right.league_normalized.as_str()
    };
    if !reasons.iter().any(|reason| reason == "league_mismatch")
        || left_league.is_empty()
        || right_league.is_empty()
        || left_league == right_league
    {
        return None;
    }
    let mut pair = [left_league.to_owned(), right_league.to_owned()];
    pair.sort();
    Some((pair[0].clone(), pair[1].clone()))
}

fn ledger_block(
    ledger: Option<&MappingLedger>,
    kind: &str,
    key: &str,
) -> (String, f64, Vec<String>) {
    let Some(claim) = ledger.and_then(|ledger| ledger.get(kind, key)) else {
        return ("absent".to_owned(), 0.0, Vec::new());
    };
    let evidence = claim
        .evidence
        .iter()
        .map(|item| item.evidence_type.as_str())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .take(5)
        .map(str::to_owned)
        .collect();
    (
        claim.status.clone(),
        py_round(claim.confidence, 4),
        evidence,
    )
}

fn proposal(
    kind: &str,
    entry: String,
    left: String,
    right: String,
    ledger: Option<&MappingLedger>,
    claim_key: String,
    confidence: f64,
) -> RemediationProposal {
    let (ledger_status, ledger_confidence, ledger_evidence) =
        ledger_block(ledger, kind, &claim_key);
    let confidence = confidence.max(ledger_confidence).clamp(0.0, 1.0);
    RemediationProposal {
        kind: kind.to_owned(),
        entry,
        left,
        right,
        confidence: py_round(confidence, 4),
        ledger_status,
        ledger_confidence,
        ledger_evidence,
        proposal_only: true,
        applied: false,
    }
}

/// Turn reviewed-alias entries into inert, evidence-shaped proposals.
pub fn alias_proposals(
    entries: &[String],
    ledger: Option<&MappingLedger>,
    confidence: f64,
) -> Vec<RemediationProposal> {
    entries
        .iter()
        .filter_map(|entry| {
            if entry.matches('|').count() != 1 {
                return None;
            }
            let (left, right) = entry.split_once('|')?;
            let left = left.trim_matches(is_python_whitespace);
            let right = right.trim_matches(is_python_whitespace);
            (!left.is_empty() && !right.is_empty()).then(|| {
                let key = team_alias_key(left, right);
                proposal(
                    "team_alias",
                    entry.clone(),
                    left.to_owned(),
                    right.to_owned(),
                    ledger,
                    key,
                    confidence,
                )
            })
        })
        .collect()
}

/// Propose a normalized league equivalence, or `None` for an unusable label.
pub fn league_proposal(
    left: &str,
    right: &str,
    ledger: Option<&MappingLedger>,
    normalized_left: &str,
    normalized_right: &str,
    confidence: f64,
) -> Option<RemediationProposal> {
    let fallback_left = left.trim_matches(is_python_whitespace);
    let fallback_right = right.trim_matches(is_python_whitespace);
    let left_norm = if normalized_left.is_empty() {
        fallback_left
    } else {
        normalized_left.trim_matches(is_python_whitespace)
    };
    let right_norm = if normalized_right.is_empty() {
        fallback_right
    } else {
        normalized_right.trim_matches(is_python_whitespace)
    };
    if left_norm.is_empty() || right_norm.is_empty() || left_norm == right_norm {
        return None;
    }
    let key = league_equivalence_key(left_norm, right_norm);
    Some(proposal(
        "league_equivalence",
        key.clone(),
        if fallback_left.is_empty() {
            left_norm.to_owned()
        } else {
            fallback_left.to_owned()
        },
        if fallback_right.is_empty() {
            right_norm.to_owned()
        } else {
            fallback_right.to_owned()
        },
        ledger,
        key,
        confidence,
    ))
}

/// Assemble the inert proposal block for one candidate.
#[allow(clippy::too_many_arguments)]
pub fn build_remediation(
    reasons: &[String],
    entries: &[String],
    league_pair: Option<&(String, String)>,
    action: &str,
    left: &Match,
    right: &Match,
    ledger: Option<&MappingLedger>,
    confidence: f64,
) -> CandidateRemediation {
    let mut proposals = if action == "none" {
        Vec::new()
    } else {
        alias_proposals(entries, ledger, confidence)
    };
    if action != "none" && league_pair.is_some() {
        if let Some(proposal) = league_proposal(
            &left.league,
            &right.league,
            ledger,
            &left.league_normalized,
            &right.league_normalized,
            confidence,
        ) {
            proposals.push(proposal);
        }
    }
    let mut notes = vec![PROPOSAL_NOTE.to_owned()];
    if action == "none" {
        notes.push("No team alias or league mapping clears the remaining gate reasons.".to_owned());
    }
    if action != "none" && league_pair.is_some() {
        notes.push(
            "A league equivalence is a proposal for review; it is not written by \
             this queue and only evidence can accept it."
                .to_owned(),
        );
    }
    if reasons.iter().any(|reason| is_link_reason(reason)) {
        notes.push(
            "The link half is a separate machine check; no alias or league \
             proposal clears it."
                .to_owned(),
        );
    }
    CandidateRemediation {
        action: action.to_owned(),
        closeable: matches!(action, "alias" | "league" | "alias+league"),
        gate_reasons: reasons.to_vec(),
        proposals,
        label: "proposal".to_owned(),
        notes,
    }
}

fn pair_side(match_row: &Match) -> PairSide {
    PairSide {
        bookmaker: match_row.bookmaker.clone(),
        event_ref: match_event_ref(match_row),
        home_team: match_row.home_team.clone(),
        away_team: match_row.away_team.clone(),
        league: match_row.league.clone(),
        league_normalized: match_row.league_normalized.clone(),
        link_verified: match_row.deep_link_verified,
    }
}

fn candidate_gate<M: CandidateMatcher + ?Sized>(
    matcher: &M,
    shared: &SharedGateResources,
    window_minutes: f64,
) -> CertaintyGate {
    // No aliases and no evidence: an already-proven alias must not reappear as
    // review work, and candidate discovery must not inherit ledger trust.
    CertaintyGate::new_with_shared(
        matcher.candidate_config(),
        shared.normalizer.clone(),
        shared.deeplinks.clone(),
        BTreeSet::new(),
        matcher
            .candidate_equivalences()
            .iter()
            .map(|(left, right)| (left.clone(), right.clone())),
        None,
        window_minutes,
    )
}

fn totals(found: usize, retained: usize, cap: usize, actionable: usize, closeable: usize) -> Value {
    let mut values = Map::new();
    values.insert("found".to_owned(), Value::from(found));
    values.insert("retained".to_owned(), Value::from(retained));
    values.insert("dropped".to_owned(), Value::from(found - retained));
    values.insert("cap".to_owned(), Value::from(cap));
    values.insert("actionable_found".to_owned(), Value::from(actionable));
    values.insert("closeable_found".to_owned(), Value::from(closeable));
    Value::Object(values)
}

/// Find plausible same-event pairs the matcher could not verify.
///
/// The matcher is read only: collection copies its configuration and declared
/// equivalences into two fresh gates and never reads its alias allowlist or
/// evidence as a candidate-trust input.
pub fn collect_candidates(
    matches: &[Match],
    matcher: &crate::matcher::MatchMatcher,
    groups: &[MatchGroup],
    ledger: Option<&MappingLedger>,
    suppressed: &Value,
    now: f64,
    capabilities: &Capabilities,
) -> CandidateResult {
    collect_candidates_with_trim(
        matches,
        matcher,
        groups,
        ledger,
        suppressed,
        now,
        capabilities,
        CANDIDATE_TRIM_FACTOR,
    )
}

/// Which walk to run. `Auto` is production; the test seam pins that the two
/// plans produce identical reviews and totals.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum WalkPlan {
    Auto,
    // Only the equivalence test constructs these two.
    #[cfg_attr(not(test), allow(dead_code))]
    Serial,
    #[cfg_attr(not(test), allow(dead_code))]
    Parallel,
}

#[allow(clippy::too_many_arguments)] // Public collector inputs plus the test trim seam.
fn collect_candidates_with_trim<M: CandidateMatcher + ?Sized>(
    matches: &[Match],
    matcher: &M,
    groups: &[MatchGroup],
    ledger: Option<&MappingLedger>,
    suppressed: &Value,
    now: f64,
    capabilities: &Capabilities,
    trim_factor: usize,
) -> CandidateResult {
    collect_candidates_with_plan(
        matches,
        matcher,
        groups,
        ledger,
        suppressed,
        now,
        capabilities,
        trim_factor,
        WalkPlan::Auto,
    )
}

#[allow(clippy::too_many_arguments)] // Public collector inputs plus the test trim seam.
fn collect_candidates_with_plan<M: CandidateMatcher + ?Sized>(
    matches: &[Match],
    matcher: &M,
    groups: &[MatchGroup],
    ledger: Option<&MappingLedger>,
    suppressed: &Value,
    now: f64,
    capabilities: &Capabilities,
    trim_factor: usize,
    plan: WalkPlan,
) -> CandidateResult {
    let candidate_window = capabilities.thresholds.candidate_kickoff_window_minutes;
    let verified_window = capabilities.thresholds.verified_kickoff_minutes;
    let cap = capabilities.thresholds.candidate_queue_max;
    let shared = matcher
        .candidate_shared()
        .unwrap_or_else(|| SharedGateResources::load(matcher.candidate_config()));
    let gate = candidate_gate(matcher, &shared, candidate_window);
    let mut what_if_gate = candidate_gate(matcher, &shared, verified_window);
    // Remediation asks what the other reasons would do if the link half were
    // settled; the throwaway gate must not depend on a real browser proof.
    what_if_gate.set_links_settled(true);

    // Python normalizes the scan's match rows in place. The Rust API borrows
    // them, so normalize a private copy and use that copy for every diagnostic.
    let mut normalized = matches.to_vec();
    gate.normalize(&mut normalized);

    let mut buckets: BTreeMap<i64, Vec<usize>> = BTreeMap::new();
    for (index, match_row) in normalized.iter().enumerate() {
        if let Some(bucket) = kickoff_bucket(match_row) {
            buckets.entry(bucket).or_default().push(index);
        }
    }
    // A pair belongs to its left listing's bucket (and that bucket's successor
    // when the kickoffs straddle a boundary), so the buckets are disjoint work.
    let bucket_rows: Vec<(i64, &[usize], &[usize])> = buckets
        .iter()
        .map(|(bucket, here)| {
            (
                *bucket,
                here.as_slice(),
                buckets.get(&(bucket + 1)).map_or(&[][..], Vec::as_slice),
            )
        })
        .collect();

    // Stable ids for the similarity memo: a scan has far fewer distinct team
    // spellings than candidate pairs, and the fuzzy ratio is recomputed for the
    // same spelling once per book pair.
    let mut ids: FxHashMap<String, u32> = FxHashMap::default();
    let mut tokens_by_index: Vec<Option<TeamTokens>> = vec![None; normalized.len()];
    for (_, here, following) in &bucket_rows {
        for &index in here.iter().chain(following.iter()) {
            if tokens_by_index[index].is_some() {
                continue;
            }
            let tokens = TeamTokens::of(&normalized[index]);
            for name in [&tokens.home, &tokens.away] {
                let next = ids.len() as u32;
                ids.entry(name.clone()).or_insert(next);
            }
            tokens_by_index[index] = Some(tokens);
        }
    }

    let verified_in_group = verified_group_index(groups);
    let (decided, premises) = suppression_state(suppressed);
    let created_at = format_naive_iso(now);
    let context = WalkContext {
        normalized: &normalized,
        tokens: &tokens_by_index,
        ids: &ids,
        verified_in_group: &verified_in_group,
        decided: &decided,
        premises: &premises,
        ledger,
        created_at: &created_at,
        cap,
        trim_factor,
    };

    let mut counts = WalkCounts::default();
    let mut found: Vec<FoundPair> = Vec::new();
    let total_pairs = bucket_rows
        .iter()
        .map(|(_, here, following)| pair_count(here.len(), following.len()))
        .sum::<usize>();
    let threads = std::thread::available_parallelism().map_or(1, |value| value.get());
    // The only cross-bucket key collision possible is a book listing one event
    // twice under different kickoffs; a global walk keeps Python's first-wins
    // dedup exact for that pathological input.
    let parallel = !has_duplicate_side_rows(&normalized)
        && match plan {
            WalkPlan::Serial => false,
            WalkPlan::Parallel => true,
            WalkPlan::Auto => threads > 1 && total_pairs >= PARALLEL_PAIR_MIN,
        };
    if !parallel {
        let mut seen = FxHashSet::default();
        let mut memo = FxHashMap::default();
        walk_buckets(
            &context,
            &bucket_rows,
            &gate,
            &mut what_if_gate,
            &mut memo,
            &mut seen,
            &mut found,
            &mut counts,
        );
    } else {
        let units = plan_walk_units(&bucket_rows, threads);
        let walker = |units: Vec<(WalkUnit, usize)>| {
            let mut what_if = what_if_gate.clone();
            let mut memo = FxHashMap::default();
            let mut seen = FxHashSet::default();
            let mut pairs = Vec::new();
            let mut counts = WalkCounts::default();
            for (unit, _) in units {
                walk_unit(
                    &context,
                    &bucket_rows,
                    &gate,
                    &mut what_if,
                    unit,
                    &mut memo,
                    &mut seen,
                    &mut pairs,
                    &mut counts,
                    false,
                );
            }
            (pairs, counts)
        };
        // Greedy assignment of the heaviest units first keeps the dense
        // buckets spread over the cores; thread assignment never changes the
        // merged order because the final sort is a total order.
        let mut assignments: Vec<Vec<(WalkUnit, usize)>> = (0..threads.min(units.len().max(1)))
            .map(|_| Vec::new())
            .collect();
        let mut loads = vec![0usize; assignments.len()];
        let mut ordered = units;
        ordered.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
        for (unit, weight) in ordered {
            let target = loads
                .iter()
                .enumerate()
                .min_by_key(|(index, load)| (**load, *index))
                .map(|(index, _)| index)
                .unwrap_or(0);
            loads[target] += weight;
            assignments[target].push((unit, weight));
        }
        let results = std::thread::scope(|scope| {
            let mut handles = Vec::new();
            for mut assignment in assignments {
                assignment.sort_by_key(|item| item.0);
                let walker = &walker;
                handles.push(scope.spawn(move || walker(assignment)));
            }
            handles
                .into_iter()
                .map(|handle| handle.join().expect("candidate walker panicked"))
                .collect::<Vec<_>>()
        });
        for (pairs, walked) in results {
            found.extend(pairs);
            counts.found += walked.found;
            counts.actionable += walked.actionable;
            counts.closeable += walked.closeable;
        }
    }

    found.sort_by(compare_found_pairs);
    if cap > 0 {
        found.truncate(cap);
    }
    let retained = found.len();
    let candidates = found
        .into_iter()
        .map(|pair| (pair.candidate.id.clone(), pair.candidate))
        .collect();
    CandidateResult {
        candidates,
        totals: totals(
            counts.found,
            retained,
            cap,
            counts.actionable,
            counts.closeable,
        ),
    }
}

/// The walk's read-only inputs.
struct WalkContext<'a> {
    normalized: &'a [Match],
    tokens: &'a [Option<TeamTokens>],
    ids: &'a FxHashMap<String, u32>,
    verified_in_group: &'a BTreeMap<String, usize>,
    decided: &'a BTreeSet<String>,
    premises: &'a BTreeMap<String, String>,
    ledger: Option<&'a MappingLedger>,
    created_at: &'a str,
    cap: usize,
    trim_factor: usize,
}

/// Totals over every pair found, before any cap.
#[derive(Debug, Default)]
struct WalkCounts {
    found: usize,
    actionable: usize,
    closeable: usize,
}

/// Rows of one bucket, and the position range of its left side.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct WalkUnit {
    bucket: usize,
    start: usize,
    end: usize,
}

fn pair_count(here: usize, following: usize) -> usize {
    let pool = here + following;
    (0..here).map(|position| pool - position - 1).sum()
}

/// Unordered pairs are only shared by two different listings of one book with
/// the same event reference and teams (two kickoffs). Detecting that input
/// keeps Python's first-wins dedup exact on the serial path.
fn has_duplicate_side_rows(matches: &[Match]) -> bool {
    let mut seen = BTreeSet::new();
    !matches.iter().all(|match_row| {
        seen.insert((
            match_row.bookmaker.as_str(),
            match_event_ref(match_row),
            match_row.home_team.as_str(),
            match_row.away_team.as_str(),
        ))
    })
}

fn plan_walk_units(
    bucket_rows: &[(i64, &[usize], &[usize])],
    threads: usize,
) -> Vec<(WalkUnit, usize)> {
    let total = bucket_rows
        .iter()
        .map(|(_, here, following)| pair_count(here.len(), following.len()))
        .sum::<usize>()
        .max(1);
    let target_units = threads.saturating_mul(4).max(1);
    let mut units = Vec::new();
    for (bucket, (_, here, following)) in bucket_rows.iter().enumerate() {
        let pool = here.len() + following.len();
        if here.is_empty() || pool < 2 {
            continue;
        }
        let bucket_pairs = pair_count(here.len(), following.len());
        let share = bucket_pairs.saturating_mul(target_units).div_ceil(total);
        let parts = share.clamp(1, here.len());
        for part in 0..parts {
            let start = part * here.len() / parts;
            let end = (part + 1) * here.len() / parts;
            if start >= end {
                continue;
            }
            let weight = (start..end).map(|position| pool - position - 1).sum();
            units.push((WalkUnit { bucket, start, end }, weight));
        }
    }
    units
}

#[allow(clippy::too_many_arguments)]
fn walk_buckets(
    context: &WalkContext<'_>,
    bucket_rows: &[(i64, &[usize], &[usize])],
    gate: &CertaintyGate,
    what_if: &mut CertaintyGate,
    memo: &mut FxHashMap<(u32, u32), f64>,
    seen: &mut FxHashSet<String>,
    out: &mut Vec<FoundPair>,
    counts: &mut WalkCounts,
) {
    for (bucket, (_, here, _)) in bucket_rows.iter().enumerate() {
        let unit = WalkUnit {
            bucket,
            start: 0,
            end: here.len(),
        };
        walk_unit(
            context,
            bucket_rows,
            gate,
            what_if,
            unit,
            memo,
            seen,
            out,
            counts,
            true,
        );
    }
}

/// Walk one position range of one bucket, appending review candidates in the
/// encounter order Python uses. `dedupe` is off only when the caller proved
/// that no two listings can share a canonical pair key.
#[allow(clippy::too_many_arguments)]
fn walk_unit(
    context: &WalkContext<'_>,
    bucket_rows: &[(i64, &[usize], &[usize])],
    gate: &CertaintyGate,
    what_if: &mut CertaintyGate,
    unit: WalkUnit,
    memo: &mut FxHashMap<(u32, u32), f64>,
    seen: &mut FxHashSet<String>,
    out: &mut Vec<FoundPair>,
    counts: &mut WalkCounts,
    dedupe: bool,
) {
    let (_, here, following) = bucket_rows[unit.bucket];
    let pool_len = here.len() + following.len();
    let mut scorer = MemoScorer {
        ids: context.ids,
        values: memo,
    };
    for position in unit.start..unit.end {
        let left_index = here[position];
        let left = &context.normalized[left_index];
        let left_teams = context.tokens[left_index]
            .as_ref()
            .expect("bucketed match has tokens");
        for right_index in position + 1..pool_len {
            let right_match_index = if right_index < here.len() {
                here[right_index]
            } else {
                following[right_index - here.len()]
            };
            let right = &context.normalized[right_match_index];
            if left.bookmaker == right.bookmaker {
                continue;
            }
            let right_teams = context.tokens[right_match_index]
                .as_ref()
                .expect("bucketed match has tokens");
            let similarity = team_similarity_with(left_teams, right_teams, &mut scorer);
            if similarity < CANDIDATE_TEAM_SIM_MIN {
                continue;
            }
            let pair_key = canonical_pair_key(left, right);
            if dedupe && !seen.insert(pair_key.clone()) {
                continue;
            }
            let review_id = candidate_id(&pair_key);
            let left_group = context.verified_in_group.get(&match_side_key(left));
            if left_group.is_some()
                && left_group == context.verified_in_group.get(&match_side_key(right))
            {
                continue;
            }
            let result = gate.evaluate_pair(left, right);
            if result.status == VERIFIED {
                continue;
            }
            let link_blocked = result.reasons.iter().any(|reason| is_link_reason(reason));
            if context.decided.contains(&review_id)
                && decision_still_stands(&review_id, link_blocked, context.premises)
            {
                continue;
            }
            let positions = team_positions_with(left, right, &mut scorer);
            let entries = alias_entries(&positions);
            let actionable = alias_actionable(&result.reasons, &positions, left, right, what_if);
            let league_pair = mismatched_league_pair(left, right, &result.reasons);
            let action = what_if_action(
                &result.reasons,
                &entries,
                league_pair.as_ref(),
                left,
                right,
                what_if,
                actionable,
            );
            let remediation = build_remediation(
                &result.reasons,
                &entries,
                league_pair.as_ref(),
                &action,
                left,
                right,
                context.ledger,
                similarity / 100.0,
            );
            let closeable = remediation.closeable;
            let human_blockers = result
                .reasons
                .iter()
                .filter(|reason| !is_link_reason(reason))
                .count();
            let mut bookmakers = vec![left.bookmaker.clone(), right.bookmaker.clone()];
            bookmakers.sort();
            let candidate = CandidateReview {
                id: review_id,
                home_team: left.home_team.clone(),
                away_team: left.away_team.clone(),
                league: left.league.clone(),
                kickoff: left.kickoff.clone(),
                bookmakers,
                side_a: Some(pair_side(left)),
                side_b: Some(pair_side(right)),
                team_positions: positions,
                alias_actionable: actionable,
                link_blocked,
                rule_rejections: result.reasons,
                remediation: Some(remediation),
                status: "pending".to_owned(),
                created_at: context.created_at.to_owned(),
                resolved_at: None,
                resolved_by: String::new(),
            };
            out.push(FoundPair {
                candidate,
                alias_actionable: actionable,
                closeable,
                human_blockers,
                kickoff_delta_minutes: kickoff_delta_minutes(left, right),
                team_similarity: similarity,
            });
            counts.found += 1;
            counts.actionable += usize::from(actionable);
            counts.closeable += usize::from(closeable);
            if context.cap > 0 && out.len() > context.cap.saturating_mul(context.trim_factor) {
                out.sort_by(compare_found_pairs);
                out.truncate(context.cap);
            }
        }
    }
}

/// Production candidates carry remediation; older ones fall back to aliases.
pub fn candidate_closeable(candidate: &CandidateReview) -> bool {
    candidate
        .remediation
        .as_ref()
        .map_or(candidate.alias_actionable, |remediation| {
            remediation.closeable
        })
}

/// Ranking aid added by the API serializer, not a field on `CandidateReview`.
pub fn name_score(candidate: &CandidateReview) -> u32 {
    let mut scores = candidate
        .team_positions
        .iter()
        .filter(|position| !position.team_a.is_empty() && !position.team_b.is_empty())
        .map(|position| {
            let left: String = position.team_a.chars().case_fold().collect();
            let right: String = position.team_b.chars().case_fold().collect();
            token_set_ratio(&left, &right).max(partial_ratio(&left, &right))
        })
        .collect::<Vec<_>>();
    scores.sort_by(f64::total_cmp);
    scores.first().map_or(0, |score| *score as u32)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::certainty::equivalences_from_config;
    use crate::evidence::{Evidence, MappingClaim, ACCEPTED};
    use crate::models::MatchEvidence;
    use serde_json::json;
    use std::fs;
    use tempfile::TempDir;

    const KICKOFF: &str = "2026-09-25T18:00:00";
    const NOW: f64 = 1_792_065_600.0;

    struct TestMatcher {
        config: Config,
        equivalences: BTreeSet<(String, String)>,
        ledger: Option<MappingLedger>,
        _temporary: TempDir,
    }

    impl CandidateMatcher for TestMatcher {
        fn candidate_config(&self) -> &Config {
            &self.config
        }

        fn candidate_equivalences(&self) -> &BTreeSet<(String, String)> {
            &self.equivalences
        }
    }

    fn test_matcher() -> TestMatcher {
        let mut config = Config::load(env!("CARGO_MANIFEST_DIR")).unwrap();
        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");
        fs::create_dir_all(&config_dir).unwrap();
        fs::write(
            config_dir.join("bookmaker_deeplinks.json"),
            json!({
                "mdshop": {"supports_event_id": true},
                "mbet": {"supports_event_id": true}
            })
            .to_string(),
        )
        .unwrap();
        config.root = temporary.path().to_path_buf();
        let equivalences = equivalences_from_config(&config);
        TestMatcher {
            config,
            equivalences,
            ledger: None,
            _temporary: temporary,
        }
    }

    fn capabilities() -> Capabilities {
        serde_json::from_str(include_str!("../config/engine_capabilities.json")).unwrap()
    }

    fn listing(bookmaker: &str, home: &str, away: &str, league: &str, event_id: &str) -> Match {
        serde_json::from_value(json!({
            "bookmaker": bookmaker,
            "home_team": home,
            "away_team": away,
            "league": league,
            "kickoff": KICKOFF,
            "event_id": event_id,
            "deep_link_verified": false
        }))
        .unwrap()
    }

    fn at_minutes(mut match_row: Match, minutes: i64) -> Match {
        match_row.kickoff = Some(crate::time::format_naive_seconds(
            parse_timestamp(KICKOFF).unwrap() + minutes as f64 * 60.0,
        ));
        match_row
    }

    fn ambiguous_pair() -> (Match, Match) {
        (
            listing("mdshop", "Lech Poznan", "Thun", "Liga Evrope", "1"),
            listing("mbet", "Lech Pznan", "FC Thun", "Liga Konferencija", "2"),
        )
    }

    #[test]
    fn quarantined_alias_proposal_still_simulates_the_allowlist_rule() {
        let matcher = test_matcher();
        let mut pair = rows((
            listing(
                "mbet",
                "Quarantined United",
                "Beta City",
                "Premijer Liga BiH",
                "1",
            ),
            listing(
                "wwin",
                "Quarantined FC",
                "Beta City",
                "Premijer Liga BiH",
                "2",
            ),
        ));
        let mut gate = CertaintyGate::from_config(&matcher.config, None);
        gate.normalize(&mut pair);
        let positions = team_positions(&pair[0], &pair[1]);
        gate.set_alias_allowlist(alias_entries(&positions).into_iter().collect());
        for match_row in &mut pair {
            match_row.deep_link_verified = true;
        }
        let result = gate.evaluate_pair(&pair[0], &pair[1]);
        assert_eq!(result.status, "verified", "{result:?}");
    }

    fn league_pair() -> (Match, Match) {
        (
            listing("mdshop", "Borac Banja Luka", "Sloboda", "Liga Evrope", "3"),
            listing("mbet", "Borac BL", "Sloboda Tuzla", "Premijer Liga", "4"),
        )
    }

    fn rows(pair: (Match, Match)) -> [Match; 2] {
        [pair.0, pair.1]
    }

    fn collect(
        matcher: &TestMatcher,
        matches: &[Match],
        groups: &[MatchGroup],
        suppressed: Value,
    ) -> CandidateResult {
        collect_candidates_with_trim(
            matches,
            matcher,
            groups,
            matcher.ledger.as_ref(),
            &suppressed,
            NOW,
            &capabilities(),
            CANDIDATE_TRIM_FACTOR,
        )
    }

    fn one(matcher: &TestMatcher, matches: &[Match]) -> CandidateReview {
        let result = collect(matcher, matches, &[], json!({}));
        assert_eq!(result.candidates.len(), 1, "{result:#?}");
        result.candidates.values().next().unwrap().clone()
    }

    fn group_of(matches: &[Match]) -> MatchGroup {
        MatchGroup {
            canonical_home: matches[0].home_team_normalized.clone(),
            canonical_away: matches[0].away_team_normalized.clone(),
            sport: "football".to_owned(),
            league: matches[0].league_normalized.clone(),
            kickoff: matches[0].kickoff.clone(),
            matches: matches.to_vec(),
            status: "verified".to_owned(),
            evidence: vec![MatchEvidence {
                rule: "test".to_owned(),
                source: "test".to_owned(),
                confidence: 1.0,
                reason: String::new(),
                league_pair: Vec::new(),
                kickoff_delta_minutes: None,
                allowlist_entries: Vec::new(),
                evidence_keys: Vec::new(),
            }],
        }
    }

    #[test]
    fn public_collector_accepts_the_match_matcher() {
        let adapter = test_matcher();
        let matcher = crate::matcher::MatchMatcher::from_config(&adapter.config, None, None);
        let result = collect_candidates(
            &rows(ambiguous_pair()),
            &matcher,
            &[],
            None,
            &json!({}),
            NOW,
            &capabilities(),
        );
        assert_eq!(result.candidates.len(), 1);
        assert!(result.candidates.values().next().unwrap().alias_actionable);
    }

    #[test]
    fn scoring_keys_ids_buckets_and_deltas_match_python() {
        let mut left = ambiguous_pair().0;
        left.match_code = "preferred".to_owned();
        assert_eq!(match_event_ref(&left), "preferred");
        assert_eq!(match_side_key(&left), "mdshop|preferred");
        let right = ambiguous_pair().1;
        let key = canonical_pair_key(&left, &right);
        assert_eq!(key, canonical_pair_key(&right, &left));
        assert_eq!(candidate_id(&key).len(), 16);
        assert_eq!(candidate_id(&key), candidate_id(&key));
        let stable = rows(ambiguous_pair());
        assert_eq!(
            candidate_id(&canonical_pair_key(&stable[0], &stable[1])),
            "9ff02348bcfad63d"
        );
        assert_eq!(kickoff_bucket(&left), Some(994_644));
        assert_eq!(
            kickoff_delta_minutes(&left, &at_minutes(right.clone(), 20)),
            20.0
        );
        left.kickoff = None;
        assert_eq!(kickoff_bucket(&left), None);
        assert_eq!(kickoff_delta_minutes(&left, &right), f64::INFINITY);
        assert_eq!(
            bigrams("ab"),
            BTreeSet::from([" a".to_owned(), "ab".to_owned(), "b ".to_owned()])
        );
    }

    #[test]
    fn prefilter_never_vetoes_the_fuzzy_rule() {
        let matcher = test_matcher();
        let gate = candidate_gate(
            &matcher,
            &SharedGateResources::load(matcher.candidate_config()),
            30.0,
        );
        for (left_home, left_away, right_home, right_away) in [
            ("Aguilas", "Millionarios", "Rionegro", "Millonarios"),
            ("Lech Poznan", "Thun", "Lech Pznan", "FC Thun"),
            ("Bury Town", "Leamington", "Leicester", "Burton"),
            ("Real Madrid", "Barcelona", "Aguilas", "Millonarios"),
        ] {
            let mut rows = vec![
                listing("mdshop", left_home, left_away, "Liga Evrope", "1"),
                listing("mbet", right_home, right_away, "Liga Konferencija", "2"),
            ];
            gate.normalize(&mut rows);
            let left = TeamTokens::of(&rows[0]);
            let right = TeamTokens::of(&rows[1]);
            let pure = [
                token_set_ratio(&rows[0].home_team_normalized, &rows[1].home_team_normalized),
                token_set_ratio(&rows[0].home_team_normalized, &rows[1].away_team_normalized),
                token_set_ratio(&rows[0].away_team_normalized, &rows[1].home_team_normalized),
                token_set_ratio(&rows[0].away_team_normalized, &rows[1].away_team_normalized),
            ]
            .into_iter()
            .fold(0.0, f64::max);
            let shipped = team_similarity(&left, &right);
            if shares_any_signal(&left, &right) {
                assert!(
                    (shipped - pure).abs() < 1e-9,
                    "{left_home}: {shipped} != {pure}"
                );
            } else {
                assert!(pure < CANDIDATE_TEAM_SIM_MIN, "{left_home}: {pure}");
            }
            assert_eq!(
                shipped >= CANDIDATE_TEAM_SIM_MIN,
                pure >= CANDIDATE_TEAM_SIM_MIN
            );
        }
    }

    #[test]
    fn typo_with_only_bigram_overlap_reaches_the_queue() {
        let matcher = test_matcher();
        let candidate = one(
            &matcher,
            &[
                listing("mdshop", "Aguilas", "Millionarios", "Liga Evrope", "1"),
                listing("mbet", "Rionegro", "Millonarios", "Liga Konferencija", "2"),
            ],
        );
        assert_eq!(
            candidate.rule_rejections,
            ["team_unresolved", "link_unverified"]
        );
    }

    #[test]
    fn positions_follow_the_better_orientation_and_aliases_are_sorted() {
        let matcher = test_matcher();
        let left = ambiguous_pair().0;
        let flipped = listing("mbet", "FC Thun", "Lech Pznan", "Liga Konferencija", "2");
        let candidate = one(&matcher, &[left, flipped]);
        assert_eq!(
            candidate.team_positions,
            vec![
                TeamPositionPair {
                    position: "home".to_owned(),
                    team_a: "Lech Poznan".to_owned(),
                    team_b: "Lech Pznan".to_owned(),
                },
                TeamPositionPair {
                    position: "away".to_owned(),
                    team_a: "Thun".to_owned(),
                    team_b: "FC Thun".to_owned(),
                },
            ]
        );
        assert_eq!(
            alias_entries(&candidate.team_positions),
            ["FC Thun|Thun", "Lech Poznan|Lech Pznan"]
        );
        assert_eq!(
            alias_entries(&[
                TeamPositionPair {
                    position: "home".to_owned(),
                    team_a: " Same ".to_owned(),
                    team_b: "same".to_owned(),
                },
                TeamPositionPair {
                    position: "away".to_owned(),
                    team_a: " ".to_owned(),
                    team_b: "Other".to_owned(),
                },
                TeamPositionPair {
                    position: "home".to_owned(),
                    team_a: "A|B".to_owned(),
                    team_b: "C".to_owned(),
                },
            ]),
            Vec::<String>::new()
        );
    }

    #[test]
    fn alias_candidate_has_exact_remediation_and_inert_proposals() {
        let matcher = test_matcher();
        let candidate = one(&matcher, &rows(ambiguous_pair()));
        assert_eq!(candidate.status, "pending");
        assert!(candidate.alias_actionable);
        assert!(candidate.link_blocked);
        assert_eq!(
            candidate.rule_rejections,
            ["team_unresolved", "link_unverified"]
        );
        assert_eq!(candidate.bookmakers, ["mbet", "mdshop"]);
        assert_eq!(candidate.created_at, "2026-10-15T12:00:00");
        let remediation = candidate.remediation.unwrap();
        assert_eq!(remediation.action, "alias");
        assert!(remediation.closeable);
        assert_eq!(remediation.label, "proposal");
        assert_eq!(remediation.gate_reasons, candidate.rule_rejections);
        assert_eq!(
            remediation
                .proposals
                .iter()
                .map(|proposal| proposal.entry.as_str())
                .collect::<Vec<_>>(),
            ["FC Thun|Thun", "Lech Poznan|Lech Pznan"]
        );
        assert!(remediation.proposals.iter().all(|proposal| {
            proposal.proposal_only && !proposal.applied && proposal.ledger_status == "absent"
        }));
        assert_eq!(remediation.notes[0], PROPOSAL_NOTE);
        assert!(remediation
            .notes
            .iter()
            .any(|note| note.contains("separate machine check")));
    }

    #[test]
    fn league_and_alias_plus_league_actions_are_distinct() {
        let matcher = test_matcher();
        let league = one(
            &matcher,
            &[
                listing("mdshop", "Alpha", "Beta", "Engleska - Premier liga", "1"),
                listing("mbet", "Alpha", "Beta", "Italija - Serie A", "2"),
            ],
        );
        assert!(!league.alias_actionable);
        let remediation = league.remediation.as_ref().unwrap();
        assert_eq!(remediation.action, "league", "{league:#?}");
        assert_eq!(remediation.proposals.len(), 1);
        assert_eq!(remediation.proposals[0].kind, "league_equivalence");
        assert_eq!(remediation.proposals[0].entry, "premier_league|serie_a");

        let both = one(
            &matcher,
            &[
                listing(
                    "mdshop",
                    "Alpha Town",
                    "Beta",
                    "Engleska - Premier liga",
                    "1",
                ),
                listing("mbet", "Alpha", "Beta", "Italija - Serie A", "2"),
            ],
        );
        let remediation = both.remediation.unwrap();
        assert_eq!(remediation.action, "alias+league");
        assert_eq!(
            remediation
                .proposals
                .iter()
                .map(|proposal| proposal.kind.as_str())
                .collect::<Vec<_>>(),
            ["team_alias", "league_equivalence"]
        );
    }

    #[test]
    fn hypothetical_state_is_reset_between_candidates() {
        let matcher = test_matcher();
        let mut matches = rows(ambiguous_pair()).to_vec();
        matches.extend([
            listing("mdshop", "Alpha", "Beta", "Engleska - Premier liga", "10"),
            listing("mbet", "Alpha", "Beta", "Italija - Serie A", "11"),
        ]);
        let result = collect(&matcher, &matches, &[], json!({}));
        assert_eq!(result.candidates.len(), 2);
        let actions = result
            .candidates
            .values()
            .map(|candidate| candidate.remediation.as_ref().unwrap().action.as_str())
            .collect::<Vec<_>>();
        assert_eq!(actions, ["alias", "league"]);
    }

    #[test]
    fn verified_window_is_the_exact_actionability_edge() {
        let matcher = test_matcher();
        for (minutes, actionable) in [(15, true), (16, false), (20, false), (30, false)] {
            let mut left = ambiguous_pair().0;
            let mut right = ambiguous_pair().1;
            left.deep_link_verified = true;
            right.deep_link_verified = true;
            let candidate = one(&matcher, &[left, at_minutes(right, minutes)]);
            assert_eq!(candidate.alias_actionable, actionable, "{minutes} minutes");
            if minutes > 15 {
                let remediation = candidate.remediation.as_ref().unwrap();
                assert_eq!(remediation.action, "none");
                assert!(!remediation.closeable);
                assert!(remediation.proposals.is_empty());
            }
        }
    }

    #[test]
    fn a_kickoff_the_candidate_gate_refuses_is_reported_as_unfixable() {
        let matcher = test_matcher();
        let result = collect(
            &matcher,
            &[ambiguous_pair().0, at_minutes(ambiguous_pair().1, 31)],
            &[],
            json!({}),
        );
        assert_eq!(result.candidates.len(), 1);
        assert_eq!(result.totals["found"], 1);
        let candidate = result.candidates.values().next().unwrap();
        assert!(candidate
            .rule_rejections
            .contains(&"kickoff_delta".to_owned()));
        assert_eq!(candidate.remediation.as_ref().unwrap().action, "none");
    }

    #[test]
    fn missing_kickoff_and_same_book_pairs_are_skipped() {
        let matcher = test_matcher();
        let mut missing = ambiguous_pair().1;
        missing.kickoff = None;
        assert!(
            collect(&matcher, &[ambiguous_pair().0, missing], &[], json!({}))
                .candidates
                .is_empty()
        );
        let same_book = listing("mdshop", "Lech Pznan", "FC Thun", "Liga Evrope", "other");
        assert!(
            collect(&matcher, &[ambiguous_pair().0, same_book], &[], json!({}))
                .candidates
                .is_empty()
        );
    }

    #[test]
    fn duplicate_raw_claims_are_seen_once() {
        let matcher = test_matcher();
        let pair = rows(ambiguous_pair());
        let result = collect(
            &matcher,
            &[pair[0].clone(), pair[1].clone(), pair[0].clone()],
            &[],
            json!({}),
        );
        assert_eq!(result.candidates.len(), 1);
        assert_eq!(result.totals["found"], 1);
    }

    #[test]
    fn verified_pairs_and_verified_group_members_are_not_requeued() {
        let matcher = test_matcher();
        let mut pair = rows(ambiguous_pair());
        pair[0].deep_link_verified = true;
        pair[1].deep_link_verified = true;
        let without_groups = collect(&matcher, &pair, &[], json!({}));
        assert_eq!(
            without_groups.candidates.len(),
            1,
            "the candidate gate has no aliases"
        );
        let group = group_of(&pair);
        let with_groups = collect(&matcher, &pair, &[group], json!({}));
        assert!(with_groups.candidates.is_empty());

        let exact = [
            listing("mdshop", "Alpha", "Beta", "Liga Evrope", "1"),
            listing("mbet", "Alpha", "Beta", "Liga Evrope", "2"),
        ];
        let mut exact = exact;
        for row in &mut exact {
            row.deep_link_verified = true;
        }
        assert!(collect(&matcher, &exact, &[], json!({}))
            .candidates
            .is_empty());
    }

    #[test]
    fn suppression_honours_current_and_legacy_documents_and_premises() {
        let matcher = test_matcher();
        let pair = rows(ambiguous_pair());
        let candidate = one(&matcher, &pair);
        let current = json!({
            "decisions": {candidate.id.clone(): "rejected"},
            "premises": {candidate.id.clone(): "link_blocked=1"}
        });
        assert!(collect(&matcher, &pair, &[], current.clone())
            .candidates
            .is_empty());
        let mut proven = pair.clone();
        for row in &mut proven {
            row.deep_link_verified = true;
        }
        let reopened = collect(&matcher, &proven, &[], current);
        assert_eq!(reopened.candidates.len(), 1);
        assert!(!reopened.candidates[&candidate.id].link_blocked);

        let legacy = json!({candidate.id.clone(): "approved"});
        assert!(collect(&matcher, &pair, &[], legacy).candidates.is_empty());
        let invalid = json!({candidate.id.clone(): "maybe"});
        assert_eq!(collect(&matcher, &pair, &[], invalid).candidates.len(), 1);
    }

    #[test]
    fn changing_an_event_ref_changes_the_suppressed_identity() {
        let matcher = test_matcher();
        let pair = rows(ambiguous_pair());
        let candidate = one(&matcher, &pair);
        let mut changed = pair;
        changed[1].event_id = "99".to_owned();
        let result = collect(
            &matcher,
            &changed,
            &[],
            json!({candidate.id.clone(): "rejected"}),
        );
        assert_eq!(result.candidates.len(), 1);
        assert!(!result.candidates.contains_key(&candidate.id));
    }

    #[test]
    fn a_candidate_never_inherits_another_candidates_hypothetical_aliases() {
        let matcher = test_matcher();
        let first = rows(ambiguous_pair());
        let mut republished = first.clone();
        republished[0].event_id = "7".to_owned();
        republished[1].event_id = "8".to_owned();
        for row in &mut republished {
            row.deep_link_verified = true;
        }
        let mut matches = first.to_vec();
        matches.extend(republished.iter().cloned());
        let result = collect(&matcher, &matches, &[], json!({}));
        assert_eq!(result.candidates.len(), 4);
        let id = candidate_id(&canonical_pair_key(&republished[0], &republished[1]));
        let candidate = &result.candidates[&id];
        assert_eq!(candidate.rule_rejections, ["team_unresolved"]);
        assert!(candidate.alias_actionable);
        assert!(!candidate.link_blocked);
    }

    #[test]
    fn candidate_gate_never_inherits_aliases_or_evidence() {
        let mut matcher = test_matcher();
        let mut ledger = MappingLedger::new("unused");
        ledger
            .accept_at(
                "team_alias",
                &team_alias_key("Lech Poznan", "Lech Pznan"),
                &[Evidence::new("exact_shared_fixture")],
                "test",
                NOW,
            )
            .unwrap();
        matcher.ledger = Some(ledger);
        let mut pair = rows(ambiguous_pair());
        for row in &mut pair {
            row.deep_link_verified = true;
        }
        let before = matcher.ledger.as_ref().unwrap().to_value_at(NOW);
        let candidate = one(&matcher, &pair);
        assert_eq!(candidate.rule_rejections, ["team_unresolved"]);
        let remediation = candidate.remediation.unwrap();
        let home = remediation
            .proposals
            .iter()
            .find(|proposal| proposal.entry == "Lech Poznan|Lech Pznan")
            .unwrap();
        assert_eq!(home.ledger_status, ACCEPTED);
        assert!(!home.applied);
        assert_eq!(matcher.ledger.as_ref().unwrap().to_value_at(NOW), before);
    }

    #[test]
    fn quarantine_is_reported_as_evidence_not_approval() {
        let mut ledger = MappingLedger::new("unused");
        ledger
            .quarantine_at(
                "team_alias",
                &team_alias_key("Lech Poznan", "Lech Pznan"),
                &[Evidence::new("similarity")],
                "similarity_only",
                false,
                NOW,
            )
            .unwrap();
        let proposals =
            alias_proposals(&["Lech Poznan|Lech Pznan".to_owned()], Some(&ledger), 0.92);
        assert_eq!(proposals[0].ledger_status, "quarantined");
        assert_eq!(proposals[0].ledger_evidence, ["similarity"]);
        assert_eq!(proposals[0].confidence, 0.92);
        assert!(proposals[0].proposal_only && !proposals[0].applied);
    }

    #[test]
    fn cap_keeps_actionable_pairs_and_reports_the_found_denominator() {
        let matcher = test_matcher();
        let matches = rows(ambiguous_pair())
            .into_iter()
            .chain(rows(league_pair()))
            .collect::<Vec<_>>();
        let mut caps = capabilities();
        caps.thresholds.candidate_queue_max = 1;
        let result = collect_candidates_with_trim(
            &matches,
            &matcher,
            &[],
            None,
            &json!({}),
            NOW,
            &caps,
            CANDIDATE_TRIM_FACTOR,
        );
        assert_eq!(result.candidates.len(), 1);
        let kept = result.candidates.values().next().unwrap();
        assert!(kept.alias_actionable, "{kept:#?}");
        assert_eq!(kept.home_team, "Lech Poznan");
        assert_eq!(
            result.totals,
            json!({
                "found": 2,
                "retained": 1,
                "dropped": 1,
                "cap": 1,
                "actionable_found": 1,
                "closeable_found": 2
            })
        );

        caps.thresholds.candidate_queue_max = 0;
        let uncapped = collect_candidates_with_trim(
            &matches,
            &matcher,
            &[],
            None,
            &json!({}),
            NOW,
            &caps,
            CANDIDATE_TRIM_FACTOR,
        );
        assert_eq!(uncapped.candidates.len(), 2);
        assert_eq!(uncapped.totals["dropped"], 0);
        assert_eq!(uncapped.totals["cap"], 0);

        assert_eq!(matches.len(), 4);
    }

    #[test]
    fn parallel_walk_matches_the_serial_walk_and_the_cap() {
        let matcher = test_matcher();
        let books = [
            "mdshop",
            "mbet",
            "mozzartbet",
            "wwin",
            "maxbet",
            "sportplus",
            "admiralbet",
            "betole",
            "premier_kladionica",
        ];
        let mut matches = Vec::new();
        for event in 0..4 {
            for (index, book) in books.iter().enumerate() {
                matches.push(listing(
                    book,
                    &format!("Home Club {event}"),
                    &format!("Away Club {event}"),
                    "Liga Evrope",
                    &format!("{event}{index}"),
                ));
            }
        }
        let run = |plan: WalkPlan, cap: usize| {
            let mut caps = capabilities();
            caps.thresholds.candidate_queue_max = cap;
            collect_candidates_with_plan(
                &matches,
                &matcher,
                &[],
                None,
                &json!({}),
                NOW,
                &caps,
                CANDIDATE_TRIM_FACTOR,
                plan,
            )
        };
        for cap in [0, 1, 5] {
            let serial = run(WalkPlan::Serial, cap);
            let parallel = run(WalkPlan::Parallel, cap);
            assert!(!serial.candidates.is_empty(), "cap {cap}");
            assert_eq!(
                serial.candidates.keys().collect::<Vec<_>>(),
                parallel.candidates.keys().collect::<Vec<_>>(),
                "cap {cap}"
            );
            assert_eq!(serial.totals, parallel.totals, "cap {cap}");
        }
    }

    #[test]
    fn transient_trim_uses_the_same_total_order_as_the_final_cut() {
        let matcher = test_matcher();
        let matches = rows(ambiguous_pair())
            .into_iter()
            .chain(rows(league_pair()))
            .collect::<Vec<_>>();
        let mut caps = capabilities();
        caps.thresholds.candidate_queue_max = 1;
        let baseline =
            collect_candidates_with_trim(&matches, &matcher, &[], None, &json!({}), NOW, &caps, 32);
        let trimmed =
            collect_candidates_with_trim(&matches, &matcher, &[], None, &json!({}), NOW, &caps, 1);
        assert_eq!(
            baseline.candidates.keys().collect::<Vec<_>>(),
            trimmed.candidates.keys().collect::<Vec<_>>()
        );
        assert_eq!(baseline.totals, trimmed.totals);
    }

    #[test]
    fn pair_priority_is_a_deterministic_total_order() {
        let matcher = test_matcher();
        let candidate = one(&matcher, &rows(ambiguous_pair()));
        let base = FoundPair {
            candidate: candidate.clone(),
            alias_actionable: true,
            closeable: true,
            human_blockers: 1,
            kickoff_delta_minutes: 5.0,
            team_similarity: 90.0,
        };
        let mut tied = base.clone();
        tied.candidate.id = "0000000000000000".to_owned();
        let mut other = base.clone();
        other.candidate.id = "ffffffffffffffff".to_owned();
        assert!(pair_priority(&tied) < pair_priority(&other));

        let mut less_similar = other.clone();
        less_similar.team_similarity = 89.0;
        assert!(pair_priority(&other) < pair_priority(&less_similar));
        let mut more_blockers = other.clone();
        more_blockers.human_blockers = 2;
        assert!(pair_priority(&other) < pair_priority(&more_blockers));
        let mut not_closeable = other.clone();
        not_closeable.closeable = false;
        assert!(pair_priority(&other) < pair_priority(&not_closeable));
    }

    #[test]
    fn candidate_json_has_the_exact_producer_shape_and_defaults() {
        let matcher = test_matcher();
        let candidate = one(&matcher, &rows(ambiguous_pair()));
        let value = serde_json::to_value(&candidate).unwrap();
        assert_eq!(
            value
                .as_object()
                .unwrap()
                .keys()
                .map(String::as_str)
                .collect::<Vec<_>>(),
            [
                "id",
                "home_team",
                "away_team",
                "league",
                "kickoff",
                "bookmakers",
                "side_a",
                "side_b",
                "team_positions",
                "alias_actionable",
                "link_blocked",
                "rule_rejections",
                "remediation",
                "status",
                "created_at",
                "resolved_at",
                "resolved_by"
            ]
        );
        assert_eq!(value["status"], "pending");
        assert_eq!(value["resolved_at"], Value::Null);
        assert_eq!(value["resolved_by"], "");
        assert_eq!(value["side_a"]["event_ref"], "1");
        assert_eq!(value["side_b"]["event_ref"], "2");
        assert_eq!(value["remediation"]["label"], "proposal");
        assert_eq!(value["remediation"]["proposals"][0]["proposal_only"], true);
        assert_eq!(value["remediation"]["proposals"][0]["applied"], false);
        assert!(value.get("name_score").is_none());
        assert!(name_score(&candidate) > 0);
    }

    #[test]
    fn collection_does_not_mutate_inputs_or_decide_a_pair() {
        let matcher = test_matcher();
        let pair = rows(ambiguous_pair());
        let before = serde_json::to_value(&pair).unwrap();
        let result = collect(&matcher, &pair, &[], json!({}));
        assert_eq!(serde_json::to_value(&pair).unwrap(), before);
        assert_eq!(result.candidates.len(), 1);
        assert!(result
            .candidates
            .values()
            .next()
            .unwrap()
            .remediation
            .as_ref()
            .unwrap()
            .proposals
            .iter()
            .all(|proposal| proposal.proposal_only && !proposal.applied));
        assert_eq!(
            candidate_gate(
                &matcher,
                &SharedGateResources::load(matcher.candidate_config()),
                30.0
            )
            .evaluate_pair(&pair[0], &pair[1])
            .status,
            "rejected"
        );
    }

    #[test]
    fn ledger_helpers_ignore_malformed_entries_and_unusable_leagues() {
        let ledger = MappingLedger::new("unused");
        assert!(alias_proposals(
            &[
                "no-separator".to_owned(),
                " |B".to_owned(),
                "A|B|C".to_owned()
            ],
            Some(&ledger),
            0.5,
        )
        .is_empty());
        assert!(league_proposal("A", "B", Some(&ledger), "", "", 0.5).is_some());
        assert!(league_proposal("A", "A", Some(&ledger), "", "", 0.5).is_none());
        assert!(league_proposal(" ", "B", Some(&ledger), "", "", 0.5).is_none());
        let claim: MappingClaim = MappingClaim::new("team_alias", "unused");
        assert_eq!(claim.status, "quarantined");
    }
}
