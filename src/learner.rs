//! Learn mapping claims from shared fixtures, never from fuzzy guesses alone.
//!
//! Pair visitation, evidence details, corroboration and contradiction handling
//! mirror `engine/mapping_learner.py`.

use crate::config::Config;
use crate::evidence::{
    iso_now, league_equivalence_key, team_alias_key, Evidence, MappingLedger, ACCEPTED,
    QUARANTINED, REJECTED,
};
use crate::fuzzy;
use crate::models::Match;
use crate::name_identity;
use crate::normalizer::{canonicalize_fixture, TeamNormalizer};
use crate::sports;
use crate::team_resolver::revoke_contradictions_at;
use crate::time::{datetime_utc, parse_timestamp, py_round};
use rustc_hash::FxHashMap;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;
use std::time::Instant;

pub const ALIAS_WINDOW_MINUTES: f64 = 5.0;
pub const SIMILARITY_FLOOR: f64 = 90.0;
const RESERVE_AGE_COMPETITIONS: &[&str] = &["auto_belgija_challenger_pro_league"];

const GENERIC_LEAGUES: &[&str] = &[
    "football",
    "fudbal",
    "soccer",
    "unknown_league",
    "",
    "2.liga",
    "2. liga",
    "3.liga",
    "3. liga",
    "kup",
    "klubovi",
    "1.liga",
    "1. liga",
    "superliga",
    "super liga",
    "prijateljske",
    "prijateljske utakmice",
    "prijateljske klubske",
    "world club friendly",
    "club friendly",
    "klubovi prijateljski",
    "elitne prijateljske",
    "friendlies",
    "premier liga",
    "premijer liga",
    "premier league",
    "bundesliga",
    "prva liga",
    "vtora liga",
];

#[derive(Debug, Clone, PartialEq)]
pub struct LearningReport {
    pub scan: String,
    pub matches: usize,
    pub pairs_considered: usize,
    pub accepted: Vec<String>,
    pub rejected: Vec<String>,
    pub quarantined: Vec<String>,
    pub diff: Value,
    /// Where the pass spent its time. Run metadata: no decision reads it and
    /// it is never serialised as part of the report.
    pub profile: LearnProfile,
}

/// Where one learning pass spends its time, and how much work it does.
///
/// `score`, `claim` and `detail` overlap the `pairs` clock: they split the
/// visitor's time by kind of work, and the counters say how often each ran.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct LearnProfile {
    /// Normalizing every listing (fixture canonicalization, team folds) and
    /// building the mapping indices it reads.
    pub normalize_ms: f64,
    /// The part of `normalize` spent building the reverse mapping indices.
    pub normalizer_ms: f64,
    /// The part of `normalize` spent on fixtures and the team/league folds.
    pub fixture_ms: f64,
    pub teams_ms: f64,
    pub leagues_ms: f64,
    /// Enumerating kickoff-window pairs.
    pub windows_ms: f64,
    /// Per-listing prepared keys, opponent pairs and the ledger snapshot.
    pub prepare_ms: f64,
    /// The whole `learn_pair` visit loop.
    pub pairs_ms: f64,
    /// Token-set scores, corroboration folds and orientation choice.
    pub score_ms: f64,
    /// Claim acceptance: evidence merging, marker hashing, status changes.
    pub claim_ms: f64,
    /// Building the observation detail each claim carries.
    pub detail_ms: f64,
    /// League fingerprints, contradiction revocation and ambiguous league
    /// names after the visit loop.
    pub league_ms: f64,
    pub revoke_ms: f64,
    pub ambiguous_ms: f64,
    /// The ledger before/after diff.
    pub diff_ms: f64,
    /// Window pairs visited, and those that passed the book/time/tag filter.
    pub pairs_seen: u64,
    pub pairs_considered: u64,
    /// Pairs that needed a fuzzy score (no exact slot or shared id).
    pub pairs_scored: u64,
    /// Claim writes (accept, quarantine, reject) and evidence items built.
    pub claims: u64,
    pub evidence_built: u64,
    /// True when the row loop ran on several threads.  In that case `fixture`,
    /// `teams` and `leagues` are summed CPU across workers and must not be
    /// added to the wall-clock `normalize` total.
    pub normalize_parallel: bool,
}

impl LearnProfile {
    pub fn to_value(&self) -> Value {
        json!({
            "normalize": self.normalize_ms,
            "normalizer": self.normalizer_ms,
            "fixture": self.fixture_ms,
            "teams": self.teams_ms,
            "leagues": self.leagues_ms,
            "windows": self.windows_ms,
            "prepare": self.prepare_ms,
            "pairs": self.pairs_ms,
            "score": self.score_ms,
            "claim": self.claim_ms,
            "detail": self.detail_ms,
            "league": self.league_ms,
            "revoke": self.revoke_ms,
            "ambiguous": self.ambiguous_ms,
            "diff": self.diff_ms,
            "pairs_seen": self.pairs_seen,
            "pairs_considered": self.pairs_considered,
            "pairs_scored": self.pairs_scored,
            "claims": self.claims,
            "evidence_built": self.evidence_built,
            "normalize_parallel": self.normalize_parallel,
        })
    }
}

fn elapsed_ms(started: Instant) -> f64 {
    started.elapsed().as_secs_f64() * 1000.0
}

impl LearningReport {
    pub fn to_value(&self) -> Value {
        let accepted = sorted_unique(&self.accepted);
        let rejected = sorted_unique(&self.rejected);
        let quarantined = sorted_unique(&self.quarantined);
        let mut counts = Map::new();
        counts.insert("accepted".into(), Value::Number(accepted.len().into()));
        counts.insert("rejected".into(), Value::Number(rejected.len().into()));
        counts.insert(
            "quarantined".into(),
            Value::Number(quarantined.len().into()),
        );
        let mut raw = Map::new();
        raw.insert("scan".into(), Value::String(self.scan.clone()));
        raw.insert("matches".into(), Value::Number(self.matches.into()));
        raw.insert(
            "pairs_considered".into(),
            Value::Number(self.pairs_considered.into()),
        );
        raw.insert("accepted".into(), Value::Array(strings(accepted)));
        raw.insert("rejected".into(), Value::Array(strings(rejected)));
        raw.insert("quarantined".into(), Value::Array(strings(quarantined)));
        raw.insert("counts".into(), Value::Object(counts));
        raw.insert("diff".into(), self.diff.clone());
        Value::Object(raw)
    }
}

fn sorted_unique(values: &[String]) -> Vec<String> {
    values
        .iter()
        .cloned()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

fn strings(values: impl IntoIterator<Item = String>) -> Vec<Value> {
    values.into_iter().map(Value::String).collect()
}

#[derive(Debug, Clone)]
struct Prepared {
    bookmaker: String,
    tags: BTreeSet<String>,
    betradar: String,
    home: String,
    away: String,
    naive_kickoff: Option<f64>,
}

fn source_name(match_row: &Match, side: &str) -> String {
    let source = if side == "home" {
        &match_row.home_team_source
    } else {
        &match_row.away_team_source
    };
    let team = if side == "home" {
        &match_row.home_team
    } else {
        &match_row.away_team
    };
    (if source.is_empty() { team } else { source })
        .trim()
        .to_owned()
}

fn raw(name: &str) -> String {
    crate::evidence::raw_team_key(name)
}

fn prepared(matches: &[Match]) -> Vec<Prepared> {
    matches
        .iter()
        .map(|match_row| Prepared {
            bookmaker: match_row.bookmaker.clone(),
            tags: match_row.category_tags.iter().cloned().collect(),
            betradar: match_row.betradar_id.clone(),
            home: raw(&source_name(match_row, "home")),
            away: raw(&source_name(match_row, "away")),
            naive_kickoff: match_row.kickoff.as_deref().and_then(parse_timestamp),
        })
        .collect()
}

/// Per-scan memo for token-set scores.  A spelling's token set is built once
/// and the score of a name pair is a pure function of the two sets, so a hit
/// changes no result.
#[derive(Default)]
struct ScoreCache {
    sets: FxHashMap<String, fuzzy::TokenSet>,
}

impl ScoreCache {
    fn ratio(&mut self, left: &str, right: &str) -> f64 {
        if !self.sets.contains_key(left) {
            self.sets
                .insert(left.to_owned(), fuzzy::TokenSet::new(left));
        }
        if !self.sets.contains_key(right) {
            self.sets
                .insert(right.to_owned(), fuzzy::TokenSet::new(right));
        }
        fuzzy::token_set_ratio_of(&self.sets[left], &self.sets[right])
    }
}

fn choose_orientation(a: &Match, b: &Match, scores: &mut ScoreCache) -> bool {
    let normalized = |match_row: &Match, side: &str| {
        let value = if side == "home" {
            &match_row.home_team_normalized
        } else {
            &match_row.away_team_normalized
        };
        if value.is_empty() {
            raw(&source_name(match_row, side))
        } else {
            value.clone()
        }
    };
    let direct = scores.ratio(&normalized(a, "home"), &normalized(b, "home"))
        + scores.ratio(&normalized(a, "away"), &normalized(b, "away"));
    let swapped = scores.ratio(&normalized(a, "home"), &normalized(b, "away"))
        + scores.ratio(&normalized(a, "away"), &normalized(b, "home"));
    swapped > direct
}

fn naive_iso(epoch: f64) -> String {
    let date = datetime_utc(epoch).naive_utc();
    let mut rendered = date.format("%Y-%m-%dT%H:%M:%S").to_string();
    let micros = date.and_utc().timestamp_subsec_micros();
    if micros != 0 {
        rendered.push_str(&format!(".{micros:06}"));
    }
    rendered
}

fn fixture_detail(a: &Match, b: &Match, extra: &[(&str, Value)]) -> Map<String, Value> {
    let side = |match_row: &Match| {
        let mut value = Map::new();
        value.insert("book".into(), Value::String(match_row.bookmaker.clone()));
        value.insert("event".into(), Value::String(match_row.event_id.clone()));
        value.insert("home".into(), Value::String(source_name(match_row, "home")));
        value.insert("away".into(), Value::String(source_name(match_row, "away")));
        Value::Object(value)
    };
    let mut detail = Map::new();
    detail.insert("a".into(), side(a));
    detail.insert("b".into(), side(b));
    detail.insert(
        "kickoff".into(),
        Value::String(
            a.kickoff
                .as_deref()
                .and_then(parse_timestamp)
                .map_or_else(String::new, naive_iso),
        ),
    );
    detail.insert(
        "league_pair".into(),
        Value::Array(vec![
            Value::String(a.league.clone()),
            Value::String(b.league.clone()),
        ]),
    );
    detail.insert(
        "category".into(),
        Value::Array(
            a.category_tags
                .iter()
                .cloned()
                .collect::<BTreeSet<_>>()
                .into_iter()
                .map(Value::String)
                .collect(),
        ),
    );
    for (key, value) in extra {
        detail.insert((*key).to_owned(), value.clone());
    }
    detail
}

fn observation(
    evidence_type: &str,
    scan: &str,
    books: (&str, &str),
    detail: Map<String, Value>,
    now: f64,
) -> Evidence {
    Evidence::new(evidence_type)
        .with_detail(detail)
        .with_scan(scan)
        .with_books([books.0, books.1])
        .observed_at(iso_now(now))
}

fn needs_corroboration(left: &str, right: &str) -> bool {
    let left_tokens = name_identity::tokens(left);
    let right_tokens = name_identity::tokens(right);
    if left_tokens.is_empty() || right_tokens.is_empty() {
        return true;
    }
    if (left_tokens.len() == 1) != (right_tokens.len() == 1) {
        return true;
    }
    // The folds are already in hand; `similarity` would fold both names again.
    name_identity::similarity_from_tokens(&left_tokens, &right_tokens) < 0.7
}

fn observation_count(ledger: &MappingLedger, key: &str, scan: &str, books: (&str, &str)) -> usize {
    let mut seen = BTreeSet::new();
    if let Some(claim) = ledger.get("team_alias", key) {
        for item in &claim.evidence {
            if matches!(
                item.evidence_type.as_str(),
                "exact_shared_fixture" | "betradar_shared_id"
            ) {
                let mut item_books = item.books.clone();
                item_books.sort();
                seen.insert((item.scan.clone(), item_books));
            }
        }
    }
    let mut current_books = vec![books.0.to_owned(), books.1.to_owned()];
    current_books.sort();
    seen.insert((scan.to_owned(), current_books));
    seen.len()
}

#[allow(clippy::too_many_arguments)]
fn learn_pair(
    a: &Match,
    b: &Match,
    a_pre: &Prepared,
    b_pre: &Prepared,
    scan: &str,
    ledger: &mut MappingLedger,
    report: &mut LearningReport,
    opponent_pairs: &BTreeSet<BTreeSet<String>>,
    league_observations: &mut BTreeMap<String, BTreeSet<String>>,
    league_claim_keys: &mut BTreeMap<String, (String, String)>,
    scores: &mut ScoreCache,
    profile: &mut LearnProfile,
    now: f64,
) {
    if a_pre.bookmaker == b_pre.bookmaker {
        return;
    }
    let (Some(a_kickoff), Some(b_kickoff)) = (a_pre.naive_kickoff, b_pre.naive_kickoff) else {
        return;
    };
    if (a_kickoff - b_kickoff).abs() / 60.0 > ALIAS_WINDOW_MINUTES {
        return;
    }
    if a_pre.tags != b_pre.tags {
        return;
    }
    report.pairs_considered += 1;
    let a_id = &a_pre.betradar;
    let b_id = &b_pre.betradar;
    if !a_id.is_empty() && !b_id.is_empty() && a_id != b_id {
        return;
    }
    let same_id = !a_id.is_empty() && !b_id.is_empty() && a_id == b_id;
    let a_home = &a_pre.home;
    let a_away = &a_pre.away;
    let b_home = &b_pre.home;
    let b_away = &b_pre.away;
    let direct_home = a_home == b_home;
    let direct_away = a_away == b_away;
    let swapped_home = a_home == b_away;
    let swapped_away = a_away == b_home;
    let exact_direct = direct_home && direct_away;
    let exact_swapped = swapped_home && swapped_away;
    let direct_one = direct_home != direct_away;
    let swapped_one = swapped_home != swapped_away;
    if !(same_id || exact_direct || exact_swapped || direct_one || swapped_one) {
        let started = Instant::now();
        let score = scores
            .ratio(a_home, b_home)
            .max(scores.ratio(a_away, b_away))
            .max(scores.ratio(a_home, b_away))
            .max(scores.ratio(a_away, b_home));
        if score < SIMILARITY_FLOOR {
            profile.score_ms += elapsed_ms(started);
            return;
        }
        profile.pairs_scored += 1;
        let orientation = choose_orientation(a, b, scores);
        profile.score_ms += elapsed_ms(started);
        let pairs = if orientation {
            [(a_home, b_away), (a_away, b_home)]
        } else {
            [(a_home, b_home), (a_away, b_away)]
        };
        for (left, right) in pairs {
            if left == right {
                continue;
            }
            let key = team_alias_key(left, right);
            let started = Instant::now();
            let evidence = observation(
                "similarity",
                scan,
                (&a.bookmaker, &b.bookmaker),
                fixture_detail(a, b, &[("score".into(), json_number(py_round(score, 1)))]),
                now,
            );
            profile.detail_ms += elapsed_ms(started);
            profile.evidence_built += 1;
            let started = Instant::now();
            let claim = ledger
                .quarantine_at(
                    "team_alias",
                    &key,
                    &[evidence],
                    "similarity_only",
                    false,
                    now,
                )
                .expect("known claim kind");
            profile.claim_ms += elapsed_ms(started);
            profile.claims += 1;
            if claim.status == QUARANTINED {
                report.quarantined.push(format!("team_alias:{key}"));
            }
        }
        return;
    }
    let orientation_swapped = if exact_swapped || (swapped_one && !direct_one) {
        true
    } else if exact_direct || (direct_one && !swapped_one) {
        false
    } else {
        let started = Instant::now();
        let orientation = choose_orientation(a, b, scores);
        profile.score_ms += elapsed_ms(started);
        orientation
    };
    let pairs = if orientation_swapped {
        [(a_home, b_away), (a_away, b_home)]
    } else {
        [(a_home, b_home), (a_away, b_away)]
    };
    for (left, right) in pairs {
        if left == right {
            continue;
        }
        let key = team_alias_key(left, right);
        let opponent = BTreeSet::from([left.clone(), right.clone()]);
        if opponent_pairs.contains(&opponent) {
            let started = Instant::now();
            let evidence = observation(
                "opponent_contradiction",
                scan,
                (&a.bookmaker, &b.bookmaker),
                fixture_detail(a, b, &[]),
                now,
            );
            profile.detail_ms += elapsed_ms(started);
            profile.evidence_built += 1;
            let started = Instant::now();
            ledger
                .reject_at(
                    "team_alias",
                    &key,
                    &[evidence],
                    "opponent_contradiction",
                    "opponent_contradiction",
                    now,
                )
                .expect("known claim kind");
            profile.claim_ms += elapsed_ms(started);
            profile.claims += 1;
            report.rejected.push(format!("team_alias:{key}"));
            continue;
        }
        let (evidence_type, extra) = if same_id {
            (
                "betradar_shared_id",
                vec![("id".into(), Value::String(a_id.clone()))],
            )
        } else {
            (
                "exact_shared_fixture",
                vec![
                    ("other_slot_exact".into(), Value::Bool(true)),
                    (
                        "orientation".into(),
                        Value::String(
                            if orientation_swapped {
                                "swapped"
                            } else {
                                "direct"
                            }
                            .into(),
                        ),
                    ),
                ],
            )
        };
        let started = Instant::now();
        let evidence = observation(
            evidence_type,
            scan,
            (&a.bookmaker, &b.bookmaker),
            fixture_detail(a, b, &extra),
            now,
        );
        profile.detail_ms += elapsed_ms(started);
        profile.evidence_built += 1;
        let started = Instant::now();
        let insufficient = !same_id
            && needs_corroboration(left, right)
            && observation_count(ledger, &key, scan, (&a.bookmaker, &b.bookmaker)) < 2;
        if insufficient {
            ledger
                .quarantine_at(
                    "team_alias",
                    &key,
                    &[evidence],
                    "needs_corroboration",
                    false,
                    now,
                )
                .expect("known claim kind");
            profile.claim_ms += elapsed_ms(started);
            profile.claims += 1;
            report.quarantined.push(format!("team_alias:{key}"));
            continue;
        }
        let claim = ledger
            .accept_at(
                "team_alias",
                &key,
                &[evidence],
                if same_id {
                    "same Betradar id"
                } else {
                    "one exact slot and one differing slot"
                },
                now,
            )
            .expect("known claim kind");
        profile.claim_ms += elapsed_ms(started);
        profile.claims += 1;
        if claim.status == ACCEPTED {
            report.accepted.push(format!("team_alias:{key}"));
        } else {
            report.quarantined.push(format!("team_alias:{key}"));
        }
    }
    let a_league = a.league_normalized.trim();
    let b_league = b.league_normalized.trim();
    if !a_league.is_empty()
        && !b_league.is_empty()
        && a_league != b_league
        && !GENERIC_LEAGUES.contains(&a_league)
        && !GENERIC_LEAGUES.contains(&b_league)
    {
        let key = league_equivalence_key(a_league, b_league);
        league_observations
            .entry(a_league.to_owned())
            .or_default()
            .insert(b_league.to_owned());
        league_observations
            .entry(b_league.to_owned())
            .or_default()
            .insert(a_league.to_owned());
        league_claim_keys.insert(key.clone(), (a_league.to_owned(), b_league.to_owned()));
        let started = Instant::now();
        let evidence = observation(
            if same_id {
                "betradar_shared_id"
            } else {
                "exact_shared_fixture"
            },
            scan,
            (&a.bookmaker, &b.bookmaker),
            fixture_detail(
                a,
                b,
                &[(
                    "leagues".into(),
                    Value::Array(vec![
                        Value::String(a_league.to_owned()),
                        Value::String(b_league.to_owned()),
                    ]),
                )],
            ),
            now,
        );
        profile.detail_ms += elapsed_ms(started);
        profile.evidence_built += 1;
        let started = Instant::now();
        let claim = ledger
            .accept_at(
                "league_equivalence",
                &key,
                &[evidence],
                if same_id {
                    "same Betradar id"
                } else {
                    "shared exact fixture"
                },
                now,
            )
            .expect("known claim kind");
        profile.claim_ms += elapsed_ms(started);
        profile.claims += 1;
        if claim.status == ACCEPTED {
            report.accepted.push(format!("league_equivalence:{key}"));
        } else {
            report.quarantined.push(format!("league_equivalence:{key}"));
        }
    }
}

fn json_number(value: f64) -> Value {
    serde_json::Number::from_f64(value).map_or(Value::Null, Value::Number)
}

/// Python's inclusive kickoff pre-filter, in `(i, j)` visitation order.  It
/// includes one spare second at the edge; `learn_pair` applies the real window.
pub fn window_pairs(matches: &[Match], window_minutes: f64) -> Vec<(usize, usize)> {
    let mut timed: Vec<(f64, usize)> = matches
        .iter()
        .enumerate()
        .filter_map(|(index, match_row)| {
            match_row
                .kickoff
                .as_deref()
                .and_then(parse_timestamp)
                .map(|stamp| (stamp, index))
        })
        .collect();
    timed.sort_by(|left, right| {
        left.0
            .total_cmp(&right.0)
            .then_with(|| left.1.cmp(&right.1))
    });
    let seconds: Vec<f64> = timed.iter().map(|(stamp, _)| *stamp).collect();
    let window = window_minutes * 60.0 + 1.0;
    let mut pairs = Vec::new();
    for (stamp, i) in &timed {
        let low = seconds.partition_point(|value| *value < stamp - window);
        let high = seconds.partition_point(|value| *value <= stamp + window);
        for (_, j) in &timed[low..high] {
            if j > i {
                pairs.push((*i, *j));
            }
        }
    }
    pairs.sort_unstable();
    pairs
}

/// Rows at or above this count split the enrichment loop across scoped
/// threads, the same threshold the matcher's row pass uses.
const PARALLEL_NORMALIZE_MIN: usize = 256;

/// Enrich one header-only listing in place.  Rows are independent (the
/// normalizer's memos are pure content-keyed folds), so the caller may run
/// this body on any thread with a shared `&TeamNormalizer`.
fn normalize_row(normalizer: &TeamNormalizer, item: &mut Match, profile: &mut LearnProfile) {
    let sport = sports::normalize_sport(&item.sport);
    item.sport = if sport.is_empty() {
        if item.sport.is_empty() {
            "football".to_owned()
        } else {
            item.sport.clone()
        }
    } else {
        sport
    };
    let source_home = source_name(item, "home");
    let source_away = source_name(item, "away");
    if item.sport == "football" {
        let started = Instant::now();
        item.league_normalized = normalizer.normalize_league(&item.league);
        profile.leagues_ms += elapsed_ms(started);
        let started = Instant::now();
        let fixture = canonicalize_fixture(
            &source_home,
            &source_away,
            &item.league,
            &item.bookmaker,
            RESERVE_AGE_COMPETITIONS.contains(&item.league_normalized.as_str()),
        );
        profile.fixture_ms += elapsed_ms(started);
        item.home_team_source = if fixture.home != source_home {
            source_home
        } else {
            String::new()
        };
        item.away_team_source = if fixture.away != source_away {
            source_away
        } else {
            String::new()
        };
        item.home_team = fixture.home;
        item.away_team = fixture.away;
        let started = Instant::now();
        item.home_team_normalized = normalizer.normalize_team(&item.home_team);
        item.away_team_normalized = normalizer.normalize_team(&item.away_team);
        profile.teams_ms += elapsed_ms(started);
        item.category_tags = fixture.tags;
    } else {
        let category_text = format!("{source_home} {source_away} {}", item.league);
        let home = sports::clean_team(&item.sport, &source_home);
        let away = sports::clean_team(&item.sport, &source_away);
        item.home_team_source = if home != source_home {
            source_home
        } else {
            String::new()
        };
        item.away_team_source = if away != source_away {
            source_away
        } else {
            String::new()
        };
        item.home_team = home;
        item.away_team = away;
        item.league_normalized = sports::clean_league(&item.sport, &item.league);
        item.home_team_normalized = name_identity::normalize(&item.home_team);
        item.away_team_normalized = name_identity::normalize(&item.away_team);
        item.category_tags = normalizer.detect_special_category(&category_text);
    }
}

fn normalize_matches(matches: &[Match], config: &Config, profile: &mut LearnProfile) -> Vec<Match> {
    let started = Instant::now();
    let normalizer = TeamNormalizer::new(config);
    profile.normalizer_ms = elapsed_ms(started);
    // Header-only clones first, so the threads only own disjoint row slices.
    let mut normalized: Vec<Match> = matches.iter().map(Match::without_markets).collect();
    let threads = std::thread::available_parallelism().map_or(1, |value| value.get());
    if threads > 1 && normalized.len() >= PARALLEL_NORMALIZE_MIN {
        let chunk_size = normalized.len().div_ceil(threads);
        // Per-thread sub-phase clocks are summed CPU, not wall time; the
        // `normalize` total around this call stays the wall clock.
        let mut cpu = LearnProfile::default();
        std::thread::scope(|scope| {
            let handles: Vec<_> = normalized
                .chunks_mut(chunk_size)
                .map(|chunk| {
                    let normalizer = &normalizer;
                    scope.spawn(move || {
                        let mut local = LearnProfile::default();
                        for item in chunk {
                            normalize_row(normalizer, item, &mut local);
                        }
                        local
                    })
                })
                .collect();
            for handle in handles {
                let local = handle.join().expect("normalize worker panicked");
                cpu.fixture_ms += local.fixture_ms;
                cpu.teams_ms += local.teams_ms;
                cpu.leagues_ms += local.leagues_ms;
            }
        });
        profile.fixture_ms = cpu.fixture_ms;
        profile.teams_ms = cpu.teams_ms;
        profile.leagues_ms = cpu.leagues_ms;
        profile.normalize_parallel = true;
    } else {
        for item in &mut normalized {
            normalize_row(&normalizer, item, profile);
        }
    }
    normalized
}

/// Opponent contradictions come from the raw keys already folded for each
/// listing, so this pass reuses `Prepared` instead of folding both names again.
fn opponent_pairs(listings: &[Prepared]) -> BTreeSet<BTreeSet<String>> {
    listings
        .iter()
        .filter(|listing| !listing.home.is_empty() && !listing.away.is_empty())
        .map(|listing| BTreeSet::from([listing.home.clone(), listing.away.clone()]))
        .collect()
}

pub fn learn(
    ledger: &mut MappingLedger,
    matches: &[Match],
    scan: &str,
    now: f64,
) -> LearningReport {
    let mut profile = LearnProfile::default();
    let previous: BTreeMap<String, (String, f64)> = ledger
        .claims
        .iter()
        .map(|(key, claim)| (key.clone(), (claim.status.clone(), claim.confidence)))
        .collect();
    let scan_id = if scan.is_empty() {
        iso_now(now)
    } else {
        scan.to_owned()
    };
    let mut report = LearningReport {
        scan: scan_id.clone(),
        matches: 0,
        pairs_considered: 0,
        accepted: Vec::new(),
        rejected: Vec::new(),
        quarantined: Vec::new(),
        diff: Value::Object(Map::new()),
        profile: LearnProfile::default(),
    };
    let config = bundled_config();
    let started_normalize = Instant::now();
    let normalized = normalize_matches(matches, &config, &mut profile);
    profile.normalize_ms = elapsed_ms(started_normalize);
    report.matches = normalized.len();
    let started_prepare = Instant::now();
    let mut league_observations: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut league_claim_keys: BTreeMap<String, (String, String)> = BTreeMap::new();
    let mut scores = ScoreCache::default();
    let listings = prepared(&normalized);
    let opponents = opponent_pairs(&listings);
    profile.prepare_ms = elapsed_ms(started_prepare);
    let started_pairs = Instant::now();
    let pairs = window_pairs(&normalized, ALIAS_WINDOW_MINUTES);
    let pair_count = pairs.len();
    profile.windows_ms = elapsed_ms(started_pairs);
    for (i, j) in pairs {
        learn_pair(
            &normalized[i],
            &normalized[j],
            &listings[i],
            &listings[j],
            &scan_id,
            ledger,
            &mut report,
            &opponents,
            &mut league_observations,
            &mut league_claim_keys,
            &mut scores,
            &mut profile,
            now,
        );
    }
    profile.pairs_ms = elapsed_ms(started_pairs);
    profile.pairs_seen = pair_count as u64;
    profile.pairs_considered = report.pairs_considered as u64;
    let started_league = Instant::now();
    let mut league_teams: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for match_row in &normalized {
        let league = match_row.league_normalized.trim();
        if !league.is_empty() {
            let teams = league_teams.entry(league.to_owned()).or_default();
            teams.insert(raw(&source_name(match_row, "home")));
            teams.insert(raw(&source_name(match_row, "away")));
        }
    }
    let books: Vec<String> = normalized
        .iter()
        .map(|match_row| match_row.bookmaker.clone())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    for (league, teams) in league_teams {
        if teams.len() < 3 {
            continue;
        }
        let mut detail = Map::new();
        detail.insert(
            "teams".into(),
            Value::Array(teams.into_iter().map(Value::String).collect()),
        );
        let evidence = Evidence::new("league_fingerprint")
            .with_detail(detail)
            .with_scan(&scan_id)
            .with_books(books.clone())
            .observed_at(iso_now(now));
        let claim = ledger
            .accept_at(
                "league_fingerprint",
                &league,
                &[evidence],
                "team set observed under this league name",
                now,
            )
            .expect("known claim kind");
        if claim.status == ACCEPTED {
            report.accepted.push(format!("league_fingerprint:{league}"));
        } else {
            report
                .quarantined
                .push(format!("league_fingerprint:{league}"));
        }
    }
    profile.league_ms = elapsed_ms(started_league);
    let started_revoke = Instant::now();
    for key in revoke_contradictions_at(ledger, &opponents, now).expect("known claim kind") {
        report.rejected.push(format!("team_alias:{key}"));
    }
    profile.revoke_ms = elapsed_ms(started_revoke);
    let started_ambiguous = Instant::now();
    let ambiguous: BTreeSet<String> = league_observations
        .iter()
        .filter(|(_, partners)| partners.len() > 1)
        .map(|(name, _)| name.clone())
        .collect();
    for (key, (left, right)) in league_claim_keys {
        if ambiguous.contains(&left) || ambiguous.contains(&right) {
            if let Some(claim) = ledger.get("league_equivalence", &key) {
                if claim.status != REJECTED {
                    ledger
                        .quarantine_at(
                            "league_equivalence",
                            &key,
                            &claim.evidence.clone(),
                            "ambiguous_league_name",
                            true,
                            now,
                        )
                        .expect("known claim kind");
                    report.quarantined.push(format!("league_equivalence:{key}"));
                }
            }
        }
    }
    profile.ambiguous_ms = elapsed_ms(started_ambiguous);
    let started_diff = Instant::now();
    report.diff = ledger.diff_states(&previous);
    profile.diff_ms = elapsed_ms(started_diff);
    report.profile = profile;
    report
}

fn bundled_config() -> Config {
    Config::load(env!("CARGO_MANIFEST_DIR")).unwrap_or_else(|error| Config {
        root: env!("CARGO_MANIFEST_DIR").into(),
        capabilities: serde_json::from_str(include_str!("../config/engine_capabilities.json"))
            .expect("bundled capabilities"),
        files: BTreeMap::new(),
        errors: vec![error],
        deeplink_override: None,
    })
}

pub fn load_matches(paths: &[&Path]) -> Result<Vec<Match>, String> {
    let mut matches = Vec::new();
    for path in paths {
        let mut files = if path.is_dir() {
            fs::read_dir(path)
                .map_err(|error| format!("{}: {error}", path.display()))?
                .map(|entry| entry.map(|entry| entry.path()))
                .collect::<Result<Vec<_>, _>>()
                .map_err(|error| format!("{}: {error}", path.display()))?
        } else {
            vec![path.to_path_buf()]
        };
        files.sort();
        for file in files {
            if path.is_dir() && file.extension().and_then(|ext| ext.to_str()) != Some("json") {
                continue;
            }
            let bytes = fs::read(&file).map_err(|error| format!("{}: {error}", file.display()))?;
            let data: Value = serde_json::from_slice(&bytes)
                .map_err(|error| format!("{}: {error}", file.display()))?;
            let rows = if let Some(rows) = data.get("matches") {
                rows
            } else {
                &data
            };
            let rows = rows.as_array().ok_or_else(|| {
                format!("{}: expected a list or a 'matches' list", file.display())
            })?;
            for row in rows {
                matches.push(
                    serde_json::from_value::<Match>(row.clone())
                        .map_err(|error| format!("{}: {error}", file.display()))?,
                );
            }
        }
    }
    Ok(matches)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::Market;
    use serde_json::json;

    const K: &str = "2026-11-07T18:00:00";
    const NOW: f64 = 1_800_000_000.0;

    fn match_row(book: &str, home: &str, away: &str, league: &str) -> Match {
        serde_json::from_value(json!({
            "bookmaker": book, "home_team": home, "away_team": away,
            "league": league, "kickoff": K, "event_id": "1"
        }))
        .unwrap()
    }

    fn with_id(mut row: Match, id: &str) -> Match {
        row.betradar_id = id.into();
        row
    }

    #[test]
    fn shared_betradar_id_accepts_aliases_and_league() {
        let mut ledger = MappingLedger::new("unused");
        let a = with_id(
            match_row("mdshop", "Man. City", "Arsenal", "Liga Evrope"),
            "111",
        );
        let b = with_id(
            match_row(
                "wwin",
                "Manchester City FC",
                "Arsenal London",
                "Liga Konferencija",
            ),
            "111",
        );
        let report = learn(&mut ledger, &[a, b], "s1", NOW);
        for (left, right) in [
            ("Man. City", "Manchester City FC"),
            ("Arsenal", "Arsenal London"),
        ] {
            let claim = ledger
                .get("team_alias", &team_alias_key(left, right))
                .unwrap();
            assert_eq!(claim.status, ACCEPTED);
            assert_eq!(claim.evidence[0].evidence_type, "betradar_shared_id");
        }
        assert!(ledger.is_accepted_at(
            "league_equivalence",
            &league_equivalence_key("europa_league", "conference_league"),
            NOW
        ));
        assert!(!report.accepted.is_empty());
    }

    #[test]
    fn exact_slot_accepts_only_the_differing_alias() {
        let mut ledger = MappingLedger::new("unused");
        let a = match_row("mdshop", "Alpha", "Beta United", "Liga Evrope");
        let b = match_row("mbet", "Alpha", "Beta Utd", "Liga Konferencija");
        learn(&mut ledger, &[a, b], "s1", NOW);
        let claim = ledger
            .get("team_alias", &team_alias_key("Beta United", "Beta Utd"))
            .unwrap();
        assert_eq!(claim.status, ACCEPTED);
        assert_eq!(claim.evidence[0].evidence_type, "exact_shared_fixture");
        assert_eq!(claim.evidence[0].detail["other_slot_exact"], true);
        assert_eq!(claim.evidence[0].detail["orientation"], "direct");
    }

    #[test]
    fn similarity_alone_is_quarantined() {
        let mut ledger = MappingLedger::new("unused");
        let a = match_row("mdshop", "Manchester United", "Arsenal", "England 1");
        let b = match_row("wwin", "Man United", "Arsenal FC", "Premier League");
        learn(&mut ledger, &[a, b], "s1", NOW);
        let claim = ledger
            .get(
                "team_alias",
                &team_alias_key("Manchester United", "Man United"),
            )
            .unwrap();
        assert_eq!(claim.status, QUARANTINED);
        assert_eq!(claim.reason, "similarity_only");
    }

    #[test]
    fn an_opponent_pair_cannot_become_an_alias() {
        let mut ledger = MappingLedger::new("unused");
        let rows = [
            match_row("mdshop", "Alpha", "Beta", "Test League"),
            match_row("mbet", "Alpha", "Gamma", "Test League"),
            match_row("wwin", "Beta", "Gamma", "Test League"),
        ];
        let report = learn(&mut ledger, &rows, "s1", NOW);
        let claim = ledger
            .get("team_alias", &team_alias_key("Beta", "Gamma"))
            .unwrap();
        assert_eq!(claim.status, REJECTED);
        assert!(claim
            .contradictions
            .contains(&"opponent_contradiction".into()));
        assert!(report
            .rejected
            .iter()
            .any(|key| key.starts_with("team_alias:")));
    }

    #[test]
    fn ambiguous_league_names_are_quarantined() {
        let mut ledger = MappingLedger::new("unused");
        let rows = [
            match_row("mdshop", "Alpha", "Beta", "Serija A"),
            match_row("mbet", "Alpha", "Beta", "Italy 1"),
            match_row("mdshop", "Gamma", "Delta", "Serija A"),
            match_row("mbet", "Gamma", "Delta", "Brazil 1"),
        ];
        learn(&mut ledger, &rows, "s1", NOW);
        let first = ledger
            .get(
                "league_equivalence",
                &league_equivalence_key("serija a", "serie_a"),
            )
            .unwrap();
        let second = ledger
            .get(
                "league_equivalence",
                &league_equivalence_key("serija a", "brazil_serie_a"),
            )
            .unwrap();
        assert_eq!(first.status, QUARANTINED);
        assert_eq!(second.status, QUARANTINED);
        assert_eq!(first.reason, "ambiguous_league_name");
    }

    #[test]
    fn corroboration_counts_independent_scan_book_pairs() {
        let mut ledger = MappingLedger::new("unused");
        let a = match_row("mdshop", "Alpha", "Yokohama", "Test League");
        let b = match_row("mbet", "Alpha", "Yokohama FC", "Test League");
        learn(&mut ledger, &[a.clone(), b], "s1", NOW);
        let key = team_alias_key("Yokohama", "Yokohama FC");
        assert_eq!(
            ledger.get("team_alias", &key).unwrap().reason,
            "needs_corroboration"
        );
        let c = match_row("wwin", "Alpha", "Yokohama FC", "Test League");
        learn(&mut ledger, &[a, c], "s2", NOW);
        assert!(ledger.is_accepted_at("team_alias", &key, NOW));
    }

    #[test]
    fn shared_id_skips_corroboration_and_repeated_scans_merge() {
        let mut ledger = MappingLedger::new("unused");
        let a = with_id(
            match_row("mdshop", "Alpha", "Yokohama", "Test League"),
            "111",
        );
        let b = with_id(
            match_row("mbet", "Alpha", "Yokohama FC", "Test League"),
            "111",
        );
        learn(&mut ledger, &[a.clone(), b.clone()], "s1", NOW);
        let key = team_alias_key("Yokohama", "Yokohama FC");
        assert!(ledger.is_accepted_at("team_alias", &key, NOW));
        learn(&mut ledger, &[a, b], "s2", NOW);
        assert_eq!(ledger.get("team_alias", &key).unwrap().evidence.len(), 2);
    }

    #[test]
    fn different_ids_and_outside_window_learn_nothing() {
        let mut ledger = MappingLedger::new("unused");
        let a = with_id(
            match_row("mdshop", "Man. City", "Arsenal", "England 1"),
            "111",
        );
        let b = with_id(
            match_row(
                "wwin",
                "Manchester City FC",
                "Arsenal London",
                "Premier League",
            ),
            "222",
        );
        let report = learn(&mut ledger, &[a, b], "s1", NOW);
        assert!(ledger.claims.is_empty());
        assert_eq!(report.pairs_considered, 1);
        let mut later = match_row("mbet", "Alpha", "Beta Utd", "Test League");
        later.kickoff = Some("2026-11-07T18:06:00".into());
        let a = match_row("mdshop", "Alpha", "Beta United", "Test League");
        learn(&mut ledger, &[a, later], "s2", NOW);
        assert!(!ledger
            .claims
            .keys()
            .any(|key| key.starts_with("team_alias:")));
    }

    #[test]
    fn swapped_orientation_and_observation_details_are_preserved() {
        let mut ledger = MappingLedger::new("unused");
        let a = match_row("mdshop", "Alpha", "Beta United", "Test League");
        let b = match_row("mbet", "Beta Utd", "Alpha", "Test League");
        learn(&mut ledger, &[a, b], "scan-42", NOW);
        let claim = ledger
            .get("team_alias", &team_alias_key("Beta United", "Beta Utd"))
            .unwrap();
        let item = &claim.evidence[0];
        assert_eq!(item.scan, "scan-42");
        assert_eq!(item.books, ["mdshop", "mbet"]);
        assert_eq!(item.detail["orientation"], "swapped");
        assert_eq!(item.detail["kickoff"], K);
        assert_eq!(item.detail["a"]["home"], "Alpha");
        assert_eq!(item.detail["b"]["home"], "Beta Utd");
    }

    #[test]
    fn generic_league_names_still_get_team_fingerprints() {
        let mut ledger = MappingLedger::new("unused");
        let rows = [
            match_row("mdshop", "Alpha", "Beta", "Bundesliga"),
            match_row("mbet", "Gamma", "Delta", "Bundesliga"),
            match_row("wwin", "Epsilon", "Zeta", "Bundesliga"),
        ];
        learn(&mut ledger, &rows, "s1", NOW);
        let claim = ledger.get("league_fingerprint", "bundesliga").unwrap();
        assert_eq!(claim.status, ACCEPTED);
        assert_eq!(
            claim.evidence[0].detail["teams"],
            json!(["alpha", "beta", "delta", "epsilon", "gamma", "zeta"])
        );
        assert_eq!(claim.evidence[0].books, ["mbet", "mdshop", "wwin"]);
    }

    #[test]
    fn window_pairs_keep_full_loop_order_and_skip_missing_kickoff() {
        let offsets = [
            0, 299, 300, 301, 299, 300, 301, -300, -301, 3600, 3601, 3900,
        ];
        let mut rows: Vec<Match> = offsets
            .into_iter()
            .enumerate()
            .map(|(index, offset)| {
                let mut row = match_row(
                    &format!("book{}", index % 3),
                    &format!("Home {index}"),
                    &format!("Away {index}"),
                    "Liga",
                );
                let base = parse_timestamp(K).unwrap();
                row.kickoff = Some(naive_iso(base + offset as f64));
                row
            })
            .collect();
        let mut missing = match_row("book9", "No", "Kickoff", "Liga");
        missing.kickoff = None;
        rows.insert(4, missing);
        rows.reverse();
        let got = window_pairs(&rows, ALIAS_WINDOW_MINUTES);
        let mut full = Vec::new();
        for i in 0..rows.len() {
            for j in i + 1..rows.len() {
                let (Some(left), Some(right)) = (
                    rows[i].kickoff.as_deref().and_then(parse_timestamp),
                    rows[j].kickoff.as_deref().and_then(parse_timestamp),
                ) else {
                    continue;
                };
                if (left - right).abs() / 60.0 <= ALIAS_WINDOW_MINUTES {
                    full.push((i, j));
                }
            }
        }
        let full_set: BTreeSet<(usize, usize)> = full.iter().copied().collect();
        assert_eq!(
            got.iter()
                .copied()
                .filter(|pair| full_set.contains(pair))
                .collect::<Vec<_>>(),
            full
        );
        assert!(got.iter().all(|(i, j)| i < j));
        let missing = rows.iter().position(|row| row.kickoff.is_none()).unwrap();
        assert!(got.iter().all(|(i, j)| *i != missing && *j != missing));
    }

    #[test]
    fn load_matches_reads_sorted_json_files_and_match_envelopes() {
        let directory = tempfile::tempdir().unwrap();
        let first = match_row("first", "Alpha", "Beta", "Liga");
        let second = match_row("second", "Gamma", "Delta", "Liga");
        fs::write(
            directory.path().join("b.json"),
            serde_json::to_vec(&vec![second]).unwrap(),
        )
        .unwrap();
        fs::write(
            directory.path().join("a.json"),
            serde_json::to_vec(&serde_json::json!({"matches": [first]})).unwrap(),
        )
        .unwrap();
        fs::write(directory.path().join("ignored.txt"), b"{}").unwrap();
        let loaded = load_matches(&[directory.path()]).unwrap();
        assert_eq!(
            loaded
                .iter()
                .map(|row| row.bookmaker.as_str())
                .collect::<Vec<_>>(),
            ["first", "second"]
        );
    }

    #[test]
    fn caller_markets_are_untouched_and_generic_leagues_only_fingerprint() {
        let mut a = match_row("mdshop", "Alpha", "Beta", "Football");
        let mut b = match_row("mbet", "Alpha", "Beta", "Premier League");
        let market: Market = serde_json::from_value(json!({
            "market_type": "1x2",
            "odds": [
                {"label": "1", "value": 2.0},
                {"label": "X", "value": 3.0},
                {"label": "2", "value": 4.0}
            ]
        }))
        .unwrap();
        a.markets.push(market.clone());
        b.markets.push(market);
        let before = serde_json::to_value([&a, &b]).unwrap();
        let mut ledger = MappingLedger::new("unused");
        learn(&mut ledger, &[a.clone(), b.clone()], "s1", NOW);
        assert_eq!(serde_json::to_value([&a, &b]).unwrap(), before);
        assert!(!ledger
            .claims
            .keys()
            .any(|key| key.starts_with("league_equivalence:")));
    }
}
