//! Read-only post-scrape diagnostics.
//!
//! This module ports the measurement parts of `engine/coverage_budget.py`,
//! `engine/opportunity_metrics.py`, `server/mapping_coverage.py` and
//! `server/pairing_audit.py`.  It never verifies a group, changes a price, or
//! decides which listings are the same event.  Cardinality reasons are handed to
//! the existing feed-integrity owner; they are not a second pricing gate.
//!
//! Every clock is an explicit Unix timestamp.  Reports retain the Python JSON
//! shapes, while ordered maps retain first-seen order where Python does and
//! sorted maps retain its explicit sort order elsewhere.

use crate::arbitrage::{
    board_key, near_misses as pricing_near_misses, summarize_scan as pricing_summary,
    BoardObservation, PriceDrop, ScanMetrics,
};
use crate::capabilities::Capabilities;
use crate::config::read_json;
use crate::evidence::{MappingLedger, ACCEPTED, QUARANTINED};
use crate::models::{Match, Surebet};
use crate::name_identity;
use crate::sports;
use crate::time::{format_naive_iso, format_naive_seconds, parse_timestamp, py_round};
use indexmap::IndexMap;
use serde_json::{json, Map, Number, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

pub const MIN_BASELINE_ROWS: i64 = 3;
pub const DROP_RATIO: f64 = 0.50;
pub const DROP_ABSOLUTE: i64 = 5;
pub const HISTORY_SCANS: usize = 20;

pub const CARDINALITY_HISTORY_SCANS: usize = 20;
pub const CARDINALITY_MIN_BASELINE_EVENTS: i64 = 10;
pub const CARDINALITY_DROP_RATIO: f64 = 0.50;
pub const CARDINALITY_DROP_ABSOLUTE: i64 = 5;
pub const CARDINALITY_MARKET_RATIO: f64 = 0.50;
pub const CARDINALITY_MARKET_ABSOLUTE: f64 = 2.0;

pub const MAPPING_COVERAGE_FLOOR: f64 = 0.95;
pub const MAPPING_COVERAGE_MIN_ROWS: i64 = 20;
pub const COVERAGE_TREND_MAX: usize = 30;
pub const ZERO_RESULT_ALERT_REASONS: &[&str] = &["stale_data", "no_priced_boards"];

pub const MAX_KICKOFF_MINUTES: i64 = 15;
pub const MIN_TEAM_SIMILARITY: f64 = 0.80;
pub const DEFAULT_MAX_MISS_RATE: f64 = 0.02;
pub const PAIRING_TREND_MAX: usize = 100;

pub const NEAR_MISS_LOW: f64 = 1.0;
pub const NEAR_MISS_HIGH: f64 = 1.01;
pub const NEAR_MISS_LIMIT: usize = 50;
pub const LIFETIME_RETENTION_SECONDS: f64 = 7.0 * 86_400.0;
pub const LIFETIME_MAX_KEYS: usize = 5_000;
pub const OPPORTUNITY_HISTORY_MAX: usize = 2_000;

/// Market-row counts in first-seen `book|sport|market` order.
pub type CoverageCounts = IndexMap<String, i64>;
/// Event/market fields in first-seen `book|sport` order.  Field maps retain the
/// Python loader's exact shape, including partial historical samples.
pub type CardinalityCounts = IndexMap<String, IndexMap<String, i64>>;
/// Process-wide cumulative registry counters, keyed by `book:source_id`.
pub type MarketCounters = BTreeMap<String, i64>;
/// Crossing records in first-seen board-key order.
pub type CrossingLifetimeStore = IndexMap<String, Map<String, Value>>;
/// Display-only first-seen records in first-seen surebet-id order.
pub type FirstSeenStore = IndexMap<String, Map<String, Value>>;

#[derive(Debug, Clone, Copy)]
pub struct CoveragePolicy {
    pub min_baseline_rows: i64,
    pub drop_ratio: f64,
    pub drop_absolute: i64,
}

impl Default for CoveragePolicy {
    fn default() -> Self {
        Self {
            min_baseline_rows: MIN_BASELINE_ROWS,
            drop_ratio: DROP_RATIO,
            drop_absolute: DROP_ABSOLUTE,
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct CardinalityPolicy {
    pub min_baseline_events: i64,
    pub drop_ratio: f64,
    pub drop_absolute: i64,
    pub market_ratio: f64,
    pub market_absolute: f64,
}

impl Default for CardinalityPolicy {
    fn default() -> Self {
        Self {
            min_baseline_events: CARDINALITY_MIN_BASELINE_EVENTS,
            drop_ratio: CARDINALITY_DROP_RATIO,
            drop_absolute: CARDINALITY_DROP_ABSOLUTE,
            market_ratio: CARDINALITY_MARKET_RATIO,
            market_absolute: CARDINALITY_MARKET_ABSOLUTE,
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct MappingPolicy {
    pub floor: f64,
    pub min_rows: i64,
}

impl Default for MappingPolicy {
    fn default() -> Self {
        Self {
            floor: MAPPING_COVERAGE_FLOOR,
            min_rows: MAPPING_COVERAGE_MIN_ROWS,
        }
    }
}

/// Upstream market admissibility.  The registry uses this contract (or its own
/// richer book/mode rules) before putting a row in the attributed-unmapped
/// counters.  Diagnostics never guess attribution from a source id.
pub trait MarketAdmissibility {
    fn admits(&self, mode: &str, bookmaker: &str, sport: &str, market_type: &str) -> bool;
}

/// Capability-backed admissibility for callers that do not have a per-book
/// registry resolver.  It contains no book or market list of its own.
#[derive(Debug, Clone, Copy)]
pub struct CapabilityMarkets<'a> {
    pub capabilities: &'a Capabilities,
    pub enabled_markets: Option<&'a BTreeSet<String>>,
}

impl<'a> CapabilityMarkets<'a> {
    pub fn new(capabilities: &'a Capabilities) -> Self {
        Self {
            capabilities,
            enabled_markets: None,
        }
    }

    pub fn with_enabled(mut self, enabled_markets: &'a BTreeSet<String>) -> Self {
        self.enabled_markets = Some(enabled_markets);
        self
    }
}

impl MarketAdmissibility for CapabilityMarkets<'_> {
    fn admits(&self, _mode: &str, _bookmaker: &str, sport: &str, market_type: &str) -> bool {
        if self
            .enabled_markets
            .is_some_and(|enabled| !enabled.contains(market_type))
            || self.capabilities.market(market_type).is_none()
        {
            return false;
        }
        let sport = self.capabilities.normalize_sport(sport).unwrap_or(sport);
        let admitted = self.capabilities.families_for_sport(sport);
        admitted.is_empty() || admitted.contains(market_type)
    }
}

#[derive(Debug, Clone)]
pub struct FeedDiagnostics {
    pub coverage: Value,
    pub cardinality: Value,
    pub mapping: Value,
}

/// One scan's registry counter snapshots.  `attributed_*` must already have
/// been classified by the market registry; the two observed counters remain the
/// complete unmapped list, including rows outside priced families.
#[derive(Debug, Clone, Copy)]
pub struct FeedDiagnosticsInput<'a> {
    pub mode: &'a str,
    pub matches: &'a [Match],
    pub unmapped_before: &'a MarketCounters,
    pub unmapped_now: &'a MarketCounters,
    pub attributed_before: &'a MarketCounters,
    pub attributed_now: &'a MarketCounters,
    pub scan_started_at: f64,
    pub mapping_policy: MappingPolicy,
}

fn median(values: &[f64]) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    let mut ordered = values.to_vec();
    ordered.sort_by(f64::total_cmp);
    let middle = ordered.len() / 2;
    if ordered.len() % 2 == 0 {
        (ordered[middle - 1] + ordered[middle]) / 2.0
    } else {
        ordered[middle]
    }
}

fn integer(value: i64) -> Value {
    Value::Number(Number::from(value))
}

/// Python's persistence checks use `isinstance(value, int)`, which includes
/// booleans but excludes JSON floating-point values such as `1.0`.
fn persisted_integer(value: &Value) -> Option<i64> {
    match value {
        Value::Bool(value) => Some(i64::from(*value)),
        Value::Number(number) => number
            .as_i64()
            .or_else(|| number.as_u64().and_then(|value| i64::try_from(value).ok())),
        _ => None,
    }
}

fn rounded(value: f64, digits: i32) -> Value {
    json!(py_round(value, digits))
}

fn mode_map<V: Default>() -> IndexMap<String, V> {
    IndexMap::from([
        ("prematch".to_owned(), V::default()),
        ("live".to_owned(), V::default()),
    ])
}

fn mode_objects() -> IndexMap<String, Value> {
    IndexMap::from([
        ("prematch".to_owned(), Value::Object(Map::new())),
        ("live".to_owned(), Value::Object(Map::new())),
    ])
}

// ---------------------------------------------------------------------------
// Silent-drop coverage budget
// ---------------------------------------------------------------------------

/// Count every market row per book/sport/market family for one scan.
pub fn coverage_snapshot(matches: &[Match]) -> CoverageCounts {
    let mut counts = CoverageCounts::new();
    for match_row in matches {
        for market in &match_row.markets {
            let key = format!(
                "{}|{}|{}",
                match_row.bookmaker, match_row.sport, market.market_type
            );
            *counts.entry(key).or_default() += 1;
        }
    }
    counts
}

fn coverage_key(key: &str) -> Option<(&str, &str, &str)> {
    let (book, rest) = key.split_once('|')?;
    let (sport, market) = rest.split_once('|')?;
    Some((book, sport, market))
}

/// Compare current counts with the rolling median.  A peer must still publish
/// the same sport/market before a drop is evidence of a broken feed.
pub fn evaluate_coverage(
    current: &CoverageCounts,
    history: &[CoverageCounts],
    policy: CoveragePolicy,
) -> Value {
    let mut keys = BTreeSet::new();
    for sample in history {
        keys.extend(sample.keys().cloned());
    }
    keys.extend(current.keys().cloned());

    let historical_books: BTreeSet<String> = history
        .iter()
        .flat_map(|sample| sample.keys())
        .filter_map(|key| coverage_key(key).map(|(book, _, _)| book.to_owned()))
        .collect();

    let mut flags = Vec::new();
    for key in keys {
        let Some((book, sport, market)) = coverage_key(&key) else {
            // Canonical snapshots always have three fields.  A malformed stored
            // diagnostic key is ignored rather than allowed to stop a scan.
            continue;
        };
        let baseline = median(
            &history
                .iter()
                .map(|sample| sample.get(&key).copied().unwrap_or(0) as f64)
                .collect::<Vec<_>>(),
        );
        let observed = current.get(&key).copied().unwrap_or(0);
        if baseline < policy.min_baseline_rows as f64 {
            continue;
        }
        let peers: Vec<i64> = historical_books
            .iter()
            .filter(|other| *other != book)
            .map(|other| {
                current
                    .get(&format!("{other}|{sport}|{market}"))
                    .copied()
                    .unwrap_or(0)
            })
            .collect();
        let peers_populated = peers.iter().any(|value| *value > 0);
        let peer_rows: i64 = peers.iter().sum();
        let peer_books = peers.iter().filter(|value| **value > 0).count();

        if observed == 0 && peers_populated {
            flags.push(json!({
                "bookmaker": book,
                "sport": sport,
                "market": market,
                "kind": "silent_zero",
                "observed": 0,
                "baseline": py_round(baseline, 1),
                "peers_populated": true,
                "peer_rows": peer_rows,
                "peer_books": peer_books,
            }));
            continue;
        }
        if peers_populated
            && (observed as f64) < baseline * policy.drop_ratio
            && baseline - observed as f64 >= policy.drop_absolute as f64
        {
            flags.push(json!({
                "bookmaker": book,
                "sport": sport,
                "market": market,
                "kind": "material_drop",
                "observed": observed,
                "baseline": py_round(baseline, 1),
                "drop_ratio": py_round(1.0 - observed as f64 / baseline, 4),
                "peers_populated": true,
                "peer_rows": peer_rows,
                "peer_books": peer_books,
            }));
        }
    }

    json!({
        "flags": flags,
        "flag_count": flags.len(),
        "baseline_scans": history.len(),
        "min_baseline_rows": policy.min_baseline_rows,
        "drop_ratio": policy.drop_ratio,
        "drop_absolute": policy.drop_absolute,
        "counts": current,
    })
}

/// Append a copied snapshot and retain the last `max_scans` entries.  Python's
/// `[-0:]` behaviour is retained: a zero cap leaves the history untouched.
pub fn push_history(
    mut history: Vec<CoverageCounts>,
    current: &CoverageCounts,
    max_scans: usize,
) -> Vec<CoverageCounts> {
    history.push(current.clone());
    if max_scans > 0 && history.len() > max_scans {
        history.drain(..history.len() - max_scans);
    }
    history
}

// ---------------------------------------------------------------------------
// Event/market cardinality floor
// ---------------------------------------------------------------------------

/// Count events and market rows per book/sport for one scan.
pub fn cardinality_snapshot(matches: &[Match]) -> CardinalityCounts {
    let mut counts = CardinalityCounts::new();
    for match_row in matches {
        let key = format!("{}|{}", match_row.bookmaker, match_row.sport);
        let entry = counts.entry(key).or_insert_with(|| {
            IndexMap::from([("events".to_owned(), 0), ("markets".to_owned(), 0)])
        });
        *entry.get_mut("events").expect("events field") += 1;
        *entry.get_mut("markets").expect("markets field") += match_row.markets.len() as i64;
    }
    counts
}

fn cardinality_key(key: &str) -> Option<(&str, &str)> {
    key.split_once('|')
}

fn cardinality_median(history: &[CardinalityCounts], key: &str, field: &str) -> f64 {
    median(
        &history
            .iter()
            .map(|sample| {
                sample
                    .get(key)
                    .and_then(|entry| entry.get(field))
                    .copied()
                    .unwrap_or(0) as f64
            })
            .collect::<Vec<_>>(),
    )
}

/// Compare event and per-event market counts with the rolling median.  Peers
/// that suffered the same event drop do not establish a broken individual feed.
pub fn evaluate_cardinality(
    current: &CardinalityCounts,
    history: &[CardinalityCounts],
    policy: CardinalityPolicy,
) -> Value {
    let mut keys = BTreeSet::new();
    for sample in history {
        keys.extend(sample.keys().cloned());
    }
    keys.extend(current.keys().cloned());

    let mut books_by_sport: BTreeMap<String, BTreeMap<String, i64>> = BTreeMap::new();
    for key in &keys {
        let Some((book, sport)) = cardinality_key(key) else {
            continue;
        };
        books_by_sport.entry(sport.to_owned()).or_default().insert(
            book.to_owned(),
            current
                .get(key)
                .and_then(|entry| entry.get("events"))
                .copied()
                .unwrap_or(0),
        );
    }

    let mut flags = Vec::new();
    for key in keys {
        let Some((book, sport)) = cardinality_key(&key) else {
            continue;
        };
        let baseline_events = cardinality_median(history, &key, "events");
        let baseline_markets = cardinality_median(history, &key, "markets");
        let observed_events = current
            .get(&key)
            .and_then(|entry| entry.get("events"))
            .copied()
            .unwrap_or(0);
        let observed_markets = current
            .get(&key)
            .and_then(|entry| entry.get("markets"))
            .copied()
            .unwrap_or(0);
        if baseline_events < policy.min_baseline_events as f64 {
            continue;
        }

        let mut peer_events = 0_i64;
        if let Some(books) = books_by_sport.get(sport) {
            for (other, count) in books {
                if other == book || *count <= 0 {
                    continue;
                }
                let peer_baseline =
                    cardinality_median(history, &format!("{other}|{sport}"), "events");
                if peer_baseline >= policy.min_baseline_events as f64
                    && (*count as f64) < peer_baseline * policy.drop_ratio
                {
                    continue;
                }
                peer_events += *count;
            }
        }
        if peer_events == 0 {
            continue;
        }

        if (observed_events as f64) < baseline_events * policy.drop_ratio
            && baseline_events - observed_events as f64 >= policy.drop_absolute as f64
        {
            flags.push(json!({
                "bookmaker": book,
                "sport": sport,
                "kind": "event_drop",
                "observed": observed_events,
                "baseline": py_round(baseline_events, 1),
                "drop_ratio": py_round(1.0 - observed_events as f64 / baseline_events, 4),
                "peer_events": peer_events,
            }));
            continue;
        }
        if observed_events == 0 || baseline_markets <= 0.0 {
            continue;
        }
        let baseline_per_event = baseline_markets / baseline_events;
        let observed_per_event = observed_markets as f64 / observed_events as f64;
        if observed_per_event < baseline_per_event * policy.market_ratio
            && baseline_per_event - observed_per_event >= policy.market_absolute
        {
            flags.push(json!({
                "bookmaker": book,
                "sport": sport,
                "kind": "market_thin",
                "observed": observed_markets,
                "observed_per_event": py_round(observed_per_event, 2),
                "baseline_per_event": py_round(baseline_per_event, 2),
                "peer_events": peer_events,
            }));
        }
    }

    json!({
        "flags": flags,
        "flag_count": flags.len(),
        "baseline_scans": history.len(),
        "min_baseline_events": policy.min_baseline_events,
        "drop_ratio": policy.drop_ratio,
        "drop_absolute": policy.drop_absolute,
        "market_ratio": policy.market_ratio,
        "market_absolute": policy.market_absolute,
        "counts": current,
    })
}

pub fn push_cardinality_history(
    mut history: Vec<CardinalityCounts>,
    current: &CardinalityCounts,
    max_scans: usize,
) -> Vec<CardinalityCounts> {
    history.push(current.clone());
    if max_scans > 0 && history.len() > max_scans {
        history.drain(..history.len() - max_scans);
    }
    history
}

/// The one quarantine reason shared by event drops and thin markets.  Other
/// sports remain visible in the report but do not quarantine a book (SR12-9).
pub fn cardinality_book_reasons(report: &Value) -> IndexMap<String, Vec<String>> {
    let mut reasons: IndexMap<String, Vec<String>> = IndexMap::new();
    if let Some(flags) = report.get("flags").and_then(Value::as_array) {
        for flag in flags {
            if flag.get("sport").and_then(Value::as_str) != Some(sports::FOOTBALL) {
                continue;
            }
            let Some(book) = flag
                .get("bookmaker")
                .and_then(Value::as_str)
                .filter(|book| !book.is_empty())
            else {
                continue;
            };
            let entry = reasons.entry(book.to_owned()).or_default();
            if !entry.iter().any(|reason| reason == "cardinality_drop") {
                entry.push("cardinality_drop".to_owned());
            }
        }
    }
    reasons
}

// ---------------------------------------------------------------------------
// Mapping coverage
// ---------------------------------------------------------------------------

fn delta_by_book(before: &MarketCounters, after: &MarketCounters) -> MarketCounters {
    let mut deltas = MarketCounters::new();
    for (key, count) in after {
        let delta = count.saturating_sub(*before.get(key).unwrap_or(&0));
        if delta <= 0 {
            continue;
        }
        let book = key.split_once(':').map(|(book, _)| book).unwrap_or("");
        let book = if book.is_empty() { "unknown" } else { book };
        *deltas.entry(book.to_owned()).or_default() += delta;
    }
    deltas
}

/// Mapped rows / (mapped + newly attributed-unmapped rows).  The complete
/// observed delta stays visible but its unpriced long tail does not depress the
/// ratio.  Counter resets and decreases contribute zero, never negative rows.
pub fn mapping_coverage(
    matches: &[Match],
    unmapped_before: &MarketCounters,
    unmapped_after: &MarketCounters,
    attributed_before: &MarketCounters,
    attributed_after: &MarketCounters,
    policy: MappingPolicy,
) -> Value {
    let mut mapped_by_book: IndexMap<String, i64> = IndexMap::new();
    for match_row in matches {
        *mapped_by_book
            .entry(match_row.bookmaker.clone())
            .or_default() += match_row.markets.len() as i64;
    }
    let observed_by_book = delta_by_book(unmapped_before, unmapped_after);
    let attributed_by_book = delta_by_book(attributed_before, attributed_after);

    let mut books = BTreeSet::new();
    books.extend(mapped_by_book.keys().cloned());
    books.extend(attributed_by_book.keys().cloned());
    let mut per_book = Map::new();
    for book in books {
        let mapped = mapped_by_book.get(&book).copied().unwrap_or(0);
        let unmapped = attributed_by_book.get(&book).copied().unwrap_or(0);
        let total = mapped + unmapped;
        let coverage = if total > 0 {
            Some(py_round(mapped as f64 / total as f64, 4))
        } else {
            None
        };
        let below_floor =
            total >= policy.min_rows && coverage.is_some_and(|ratio| ratio < policy.floor);
        per_book.insert(
            book.clone(),
            json!({
                "mapped": mapped,
                "unmapped": unmapped,
                "unmapped_observed": observed_by_book.get(&book).copied().unwrap_or(0),
                "total": total,
                "coverage": coverage,
                "below_floor": below_floor,
            }),
        );
    }

    let numerator: i64 = mapped_by_book.values().sum();
    let attributed_total: i64 = attributed_by_book.values().sum();
    let observed_total: i64 = observed_by_book.values().sum();
    let denominator = numerator + attributed_total;
    let coverage = if denominator > 0 {
        Some(py_round(numerator as f64 / denominator as f64, 4))
    } else {
        None
    };
    let below_floor =
        denominator >= policy.min_rows && coverage.is_some_and(|ratio| ratio < policy.floor);

    json!({
        "numerator": numerator,
        "denominator": denominator,
        "unmapped_total": observed_total,
        "attributed_unmapped": attributed_total,
        "unpriced_unmapped": (observed_total - attributed_total).max(0),
        "coverage": coverage,
        "floor": policy.floor,
        "min_rows": policy.min_rows,
        "below_floor": below_floor,
        "per_book": per_book,
        "unmapped_by_book": observed_by_book,
        "attributed_by_book": attributed_by_book,
    })
}

/// A live model or a restored cache row supplied to the read-only ledger report.
pub trait MappingCoverageRow {
    fn coverage_bookmaker(&self) -> String;
    fn coverage_market_count(&self) -> usize;
}

impl MappingCoverageRow for Match {
    fn coverage_bookmaker(&self) -> String {
        self.bookmaker.clone()
    }

    fn coverage_market_count(&self) -> usize {
        self.markets.len()
    }
}

impl MappingCoverageRow for Value {
    fn coverage_bookmaker(&self) -> String {
        self.get("bookmaker")
            .map(python_json_key)
            .unwrap_or_else(|| "null".to_owned())
    }

    fn coverage_market_count(&self) -> usize {
        self.get("markets")
            .and_then(Value::as_array)
            .map(Vec::len)
            .unwrap_or(0)
    }
}

/// Read-only ledger coverage for the Diagnostics tab.  `now` makes stale-claim
/// classification and the second-precision `generated_at` deterministic.
pub fn build_mapping_coverage<R: MappingCoverageRow>(
    ledger: &MappingLedger,
    matches: &[R],
    groups: &[Value],
    mode: &str,
    unmapped_markets: Option<&MarketCounters>,
    now: f64,
) -> Value {
    let mut per_book: IndexMap<String, IndexMap<String, i64>> = IndexMap::new();
    for match_row in matches {
        let book = per_book
            .entry(match_row.coverage_bookmaker())
            .or_insert_with(|| {
                IndexMap::from([("matches".to_owned(), 0), ("markets".to_owned(), 0)])
            });
        *book.get_mut("matches").expect("matches field") += 1;
        *book.get_mut("markets").expect("markets field") +=
            match_row.coverage_market_count() as i64;
    }

    let mut status_counts = BTreeMap::new();
    let mut kind_counts = BTreeMap::new();
    let mut quarantined = Vec::new();
    let mut stale = Vec::new();
    let mut claims: Vec<_> = ledger.claims.values().collect();
    claims.sort_by(|left, right| {
        left.kind
            .cmp(&right.kind)
            .then_with(|| left.key.cmp(&right.key))
    });
    for claim in claims {
        *status_counts.entry(claim.status.clone()).or_insert(0_i64) += 1;
        *kind_counts.entry(claim.kind.clone()).or_insert(0_i64) += 1;
        if claim.status == QUARANTINED {
            let evidence_types: BTreeSet<String> = claim
                .evidence
                .iter()
                .map(|item| item.evidence_type.clone())
                .collect();
            quarantined.push(json!({
                "kind": claim.kind,
                "key": claim.key,
                "reason": claim.reason,
                "evidence_types": evidence_types,
            }));
        } else if claim.status == ACCEPTED && claim.is_stale_at(now) {
            stale.push(json!({
                "kind": claim.kind,
                "key": claim.key,
                "last_seen": claim.last_seen,
            }));
        }
    }
    quarantined.sort_by(|left, right| {
        value_text_field(left, "kind")
            .cmp(&value_text_field(right, "kind"))
            .then_with(|| value_text_field(left, "key").cmp(&value_text_field(right, "key")))
    });
    stale.sort_by(|left, right| {
        value_text_field(left, "kind")
            .cmp(&value_text_field(right, "kind"))
            .then_with(|| value_text_field(left, "key").cmp(&value_text_field(right, "key")))
    });

    let group_rows: Vec<_> = groups.iter().filter(|value| value.is_object()).collect();
    let verified = group_rows
        .iter()
        .filter(|group| group.get("status").and_then(Value::as_str) == Some("verified"))
        .count();
    let unmapped = unmapped_markets.cloned().unwrap_or_default();

    json!({
        "mode": mode,
        "generated_at": format!("{}Z", format_naive_seconds(now)),
        "books": per_book,
        "groups": {
            "total": group_rows.len(),
            "verified": verified,
        },
        "claims": {
            "total": ledger.claims.len(),
            "by_status": status_counts,
            "by_kind": kind_counts,
        },
        "quarantined": quarantined,
        "stale": stale,
        "unmapped_markets": unmapped,
    })
}

// ---------------------------------------------------------------------------
// Pairing audit
// ---------------------------------------------------------------------------

fn python_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64().is_some_and(|number| number != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

fn python_repr(value: &Value) -> String {
    match value {
        Value::Null => "None".to_owned(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::String(text) => format!("'{}'", text.replace('\\', "\\\\").replace('\'', "\\'")),
        Value::Number(number) => number.to_string(),
        Value::Array(values) => format!(
            "[{}]",
            values
                .iter()
                .map(python_repr)
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Value::Object(values) => format!(
            "{{{}}}",
            values
                .iter()
                .map(|(key, value)| format!(
                    "'{}': {}",
                    key.replace('\'', "\\'"),
                    python_repr(value)
                ))
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}

fn python_str(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        _ => python_repr(value),
    }
}

fn python_json_key(value: &Value) -> String {
    match value {
        Value::Null => "null".to_owned(),
        Value::Bool(true) => "true".to_owned(),
        Value::Bool(false) => "false".to_owned(),
        Value::String(text) => text.clone(),
        Value::Number(number) => number.to_string(),
        _ => python_str(value),
    }
}

fn text_field(row: &Map<String, Value>, key: &str) -> String {
    row.get(key).map(python_str).unwrap_or_default()
}

fn value_text_field(row: &Value, key: &str) -> String {
    row.get(key).map(python_str).unwrap_or_default()
}

fn truthy_text_field(row: &Map<String, Value>, key: &str) -> String {
    row.get(key)
        .filter(|value| python_truthy(value))
        .map(python_str)
        .unwrap_or_default()
}

fn raw_or_empty(row: &Map<String, Value>, key: &str) -> Value {
    row.get(key)
        .cloned()
        .unwrap_or_else(|| Value::String(String::new()))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
struct KickoffKey {
    micros: i64,
    aware: bool,
}

fn parse_kickoff(value: &Value) -> Option<KickoffKey> {
    let raw = value.as_str()?;
    if raw.is_empty() {
        return None;
    }
    let text = raw.replace('Z', "+00:00");
    if let Ok(parsed) = chrono::DateTime::parse_from_rfc3339(&text) {
        return Some(KickoffKey {
            micros: parsed
                .timestamp()
                .saturating_mul(1_000_000)
                .saturating_add(i64::from(parsed.timestamp_subsec_micros())),
            aware: true,
        });
    }
    for format in [
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%d %H:%M:%S%.f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
    ] {
        if let Ok(parsed) = chrono::NaiveDateTime::parse_from_str(&text, format) {
            return Some(KickoffKey {
                micros: parsed
                    .and_utc()
                    .timestamp()
                    .saturating_mul(1_000_000)
                    .saturating_add(i64::from(parsed.and_utc().timestamp_subsec_micros())),
                aware: false,
            });
        }
    }
    None
}

fn match_key(match_row: &Map<String, Value>) -> (String, String) {
    let bookmaker = text_field(match_row, "bookmaker");
    if match_row.get("event_id").is_some_and(python_truthy) {
        return (
            bookmaker,
            python_str(match_row.get("event_id").expect("checked")),
        );
    }
    (
        bookmaker,
        ["home_team", "away_team", "league_normalized", "kickoff"]
            .iter()
            .map(|field| text_field(match_row, field))
            .collect::<Vec<_>>()
            .join("|"),
    )
}

fn league_related(left: &str, right: &str) -> bool {
    !left.is_empty()
        && !right.is_empty()
        && (left == right || left.ends_with(right) || right.ends_with(left))
}

fn team_score(left: &Map<String, Value>, right: &Map<String, Value>) -> f64 {
    let direct = name_identity::similarity(
        &text_field(left, "home_team"),
        &text_field(right, "home_team"),
    )
    .min(name_identity::similarity(
        &text_field(left, "away_team"),
        &text_field(right, "away_team"),
    ));
    let swapped = name_identity::similarity(
        &text_field(left, "home_team"),
        &text_field(right, "away_team"),
    )
    .min(name_identity::similarity(
        &text_field(left, "away_team"),
        &text_field(right, "home_team"),
    ));
    direct.max(swapped)
}

fn book_pair(row: &Map<String, Value>) -> String {
    let mut books: BTreeSet<String> = [
        text_field(row, "bookmaker"),
        text_field(row, "other_bookmaker"),
    ]
    .into_iter()
    .collect();
    let left = books.pop_first().unwrap_or_default();
    let right = books.pop_first();
    match right {
        Some(right) => format!("{left}|{right}"),
        None => left,
    }
}

fn spelling_pattern(row: &Map<String, Value>) -> String {
    let side = |left: &Map<String, Value>, right: &Map<String, Value>| {
        format!(
            "{}~{}",
            name_identity::normalize(&truthy_text_field(left, "home_team")),
            name_identity::normalize(&truthy_text_field(right, "other_home"))
        )
    };
    let home = side(row, row);
    let away = format!(
        "{}~{}",
        name_identity::normalize(&truthy_text_field(row, "away_team")),
        name_identity::normalize(&truthy_text_field(row, "other_away"))
    );
    format!("{home}|{away}")
}

fn strict_miss_groups(rows: &[Map<String, Value>], matches: usize) -> Vec<Value> {
    let mut groups: IndexMap<(String, String, String), Vec<&Map<String, Value>>> = IndexMap::new();
    for row in rows {
        let key = (
            book_pair(row),
            text_field(row, "league"),
            spelling_pattern(row),
        );
        groups.entry(key).or_default().push(row);
    }
    let total = rows.len();
    let mut result = Vec::new();
    for ((book_pair, league, pattern), members) in groups {
        let example = members[0];
        let count = members.len();
        result.push(json!({
            "book_pair": book_pair,
            "bookmakers": if book_pair.is_empty() {
                Vec::<String>::new()
            } else {
                book_pair.split('|').map(str::to_owned).collect::<Vec<_>>()
            },
            "league": league,
            "pattern": pattern,
            "count": count,
            "share": if total > 0 { py_round(count as f64 / total as f64, 4) } else { 0.0 },
            "match_share": if matches > 0 { py_round(count as f64 / matches as f64, 4) } else { 0.0 },
            "example": {
                "home_team": raw_or_empty(example, "home_team"),
                "away_team": raw_or_empty(example, "away_team"),
                "other_home": raw_or_empty(example, "other_home"),
                "other_away": raw_or_empty(example, "other_away"),
                "similarity": example.get("similarity").cloned().unwrap_or_else(|| json!(0.0)),
            },
        }));
    }
    result.sort_by(|left, right| {
        right
            .get("count")
            .and_then(Value::as_u64)
            .cmp(&left.get("count").and_then(Value::as_u64))
            .then_with(|| {
                value_text_field(left, "book_pair").cmp(&value_text_field(right, "book_pair"))
            })
            .then_with(|| value_text_field(left, "league").cmp(&value_text_field(right, "league")))
            .then_with(|| {
                value_text_field(left, "pattern").cmp(&value_text_field(right, "pattern"))
            })
    });
    result
}

fn python_int(value: Option<&Value>) -> Result<i64, String> {
    match value {
        None => Err("missing integer".to_owned()),
        Some(Value::Bool(value)) => Ok(i64::from(*value)),
        Some(Value::Number(number)) => number
            .as_i64()
            .or_else(|| number.as_u64().and_then(|value| i64::try_from(value).ok()))
            .or_else(|| {
                number
                    .as_f64()
                    .filter(|value| value.is_finite())
                    .map(|value| value.trunc() as i64)
            })
            .ok_or_else(|| "invalid integer".to_owned()),
        Some(Value::String(text)) => text
            .trim()
            .replace('_', "")
            .parse::<i64>()
            .map_err(|_| "invalid integer".to_owned()),
        _ => Err("invalid integer".to_owned()),
    }
}

/// Audit exactly the cached rows served by the dashboard.  Candidate selection
/// keeps Python's first qualifying candidate, not a highest-similarity winner.
pub fn pairing_audit(
    cache: &Value,
    max_examples: Option<usize>,
    scan_time: Option<&Value>,
) -> Result<Value, String> {
    pairing_audit_parts(
        cache.get("matches").unwrap_or(&Value::Null),
        cache.get("match_groups").unwrap_or(&Value::Null),
        max_examples,
        scan_time,
    )
}

/// [`pairing_audit`] over two row arrays the caller already holds.
///
/// `refresh_pairing` owns `matches` and `groups` as separate values, so it can
/// audit them directly instead of rebuilding a `{"matches": …, "match_groups":
/// …}` wrapper, which deep-copied both trees (the whole multi-megabyte listing
/// set) for an audit that only reads them.  The algorithm is identical.
pub fn pairing_audit_parts(
    matches_value: &Value,
    groups_value: &Value,
    max_examples: Option<usize>,
    scan_time: Option<&Value>,
) -> Result<Value, String> {
    let matches: Vec<&Map<String, Value>> = matches_value
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .collect();
    let groups: Vec<&Map<String, Value>> = groups_value
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .collect();

    let mut group_of: HashMap<(String, String), usize> = HashMap::new();
    let mut group_books: Vec<BTreeSet<String>> = Vec::with_capacity(groups.len());
    let mut duplicate_book_groups = Vec::new();
    let mut grouped_counts: BTreeMap<String, i64> = BTreeMap::new();
    let mut sizes: BTreeMap<usize, usize> = BTreeMap::new();

    for (index, group) in groups.iter().enumerate() {
        let empty_members = Vec::new();
        let members = match group.get("bookmakers") {
            None => &empty_members,
            Some(value) => value
                .as_array()
                .ok_or_else(|| "group bookmakers is not an array".to_owned())?,
        };
        let mut books = BTreeSet::new();
        let mut seen_books = BTreeSet::new();
        for member in members {
            let member = member
                .as_object()
                .ok_or_else(|| "group member is not an object".to_owned())?;
            let book = text_field(member, "bookmaker");
            let event_id = text_field(member, "event_id");
            if !seen_books.insert(book.clone()) {
                // Duplicates are recorded once per group below.
            }
            *grouped_counts.entry(book.clone()).or_default() += 1;
            books.insert(book.clone());
            group_of.insert((book, event_id), index);
        }
        if seen_books.len() != members.len() {
            duplicate_book_groups.push(match group.get("group_id") {
                Some(value) => python_int(Some(value))?,
                None => 0,
            });
        }
        group_books.push(books);
        *sizes.entry(members.len()).or_default() += 1;
    }

    let mut by_kickoff: IndexMap<KickoffKey, Vec<&Map<String, Value>>> = IndexMap::new();
    for match_row in &matches {
        if let Some(kickoff) = parse_kickoff(match_row.get("kickoff").unwrap_or(&Value::Null)) {
            by_kickoff.entry(kickoff).or_default().push(match_row);
        }
    }

    let ungrouped: Vec<&Map<String, Value>> = matches
        .iter()
        .copied()
        .filter(|match_row| !group_of.contains_key(&match_key(match_row)))
        .collect();
    let mut strict_misses: Vec<Map<String, Value>> = Vec::new();
    let mut duplicates = 0_i64;

    for match_row in &ungrouped {
        let Some(kickoff) = parse_kickoff(match_row.get("kickoff").unwrap_or(&Value::Null)) else {
            continue;
        };
        let mut best: Option<Map<String, Value>> = None;
        for (other_kickoff, candidates) in &by_kickoff {
            if kickoff.aware != other_kickoff.aware {
                return Err("can't subtract offset-naive and offset-aware datetimes".to_owned());
            }
            if kickoff.micros.saturating_sub(other_kickoff.micros).abs()
                > MAX_KICKOFF_MINUTES * 60 * 1_000_000
            {
                continue;
            }
            for other in candidates {
                if match_row.get("bookmaker") == other.get("bookmaker") {
                    continue;
                }
                if !league_related(
                    &text_field(match_row, "league_normalized"),
                    &text_field(other, "league_normalized"),
                ) {
                    continue;
                }
                let similarity = team_score(match_row, other);
                if similarity < MIN_TEAM_SIMILARITY {
                    continue;
                }
                let Some(&candidate_group) = group_of.get(&match_key(other)) else {
                    continue;
                };
                let raw_book = match_row
                    .get("bookmaker")
                    .and_then(Value::as_str)
                    .unwrap_or_default();
                if group_books[candidate_group].contains(raw_book) {
                    duplicates += 1;
                } else if best.is_none() {
                    best = Some(Map::from_iter([
                        ("bookmaker".to_owned(), raw_or_empty(match_row, "bookmaker")),
                        ("home_team".to_owned(), raw_or_empty(match_row, "home_team")),
                        ("away_team".to_owned(), raw_or_empty(match_row, "away_team")),
                        (
                            "league".to_owned(),
                            Value::String(text_field(match_row, "league_normalized")),
                        ),
                        (
                            "kickoff".to_owned(),
                            Value::String(text_field(match_row, "kickoff")),
                        ),
                        (
                            "other_bookmaker".to_owned(),
                            raw_or_empty(other, "bookmaker"),
                        ),
                        ("other_home".to_owned(), raw_or_empty(other, "home_team")),
                        ("other_away".to_owned(), raw_or_empty(other, "away_team")),
                        (
                            "other_league".to_owned(),
                            Value::String(text_field(other, "league_normalized")),
                        ),
                        ("similarity".to_owned(), rounded(similarity, 3)),
                    ]));
                }
            }
        }
        if let Some(best) = best {
            strict_misses.push(best);
        }
    }

    let mut per_book: IndexMap<String, IndexMap<String, i64>> = IndexMap::new();
    for match_row in &matches {
        *per_book
            .entry(text_field(match_row, "bookmaker"))
            .or_insert_with(|| {
                IndexMap::from([("matches".to_owned(), 0), ("grouped".to_owned(), 0)])
            })
            .get_mut("matches")
            .expect("matches field") += 1;
    }
    for (book, entry) in &mut per_book {
        *entry.get_mut("grouped").expect("grouped field") =
            grouped_counts.get(book).copied().unwrap_or(0);
    }

    let miss_rate = if matches.is_empty() {
        0.0
    } else {
        py_round(strict_misses.len() as f64 / matches.len() as f64, 4)
    };
    let miss_groups = strict_miss_groups(&strict_misses, matches.len());
    let examples: Vec<Value> = match max_examples {
        None => strict_misses.iter().cloned().map(Value::Object).collect(),
        Some(limit) => strict_misses
            .iter()
            .take(limit)
            .cloned()
            .map(Value::Object)
            .collect(),
    };
    let group_sizes: Map<String, Value> = sizes
        .into_iter()
        .map(|(size, count)| (size.to_string(), integer(count as i64)))
        .collect();

    Ok(json!({
        "scan_time": scan_time.cloned().unwrap_or(Value::Null),
        "matches": matches.len(),
        "groups": groups.len(),
        "group_sizes": group_sizes,
        "per_book": per_book,
        "ungrouped": ungrouped.len(),
        "duplicate_listings": duplicates,
        "strict_misses": strict_misses.len(),
        "strict_miss_rate": miss_rate,
        "strict_miss_examples": examples,
        "strict_miss_group_count": miss_groups.len(),
        "strict_miss_groups": miss_groups.into_iter().take(25).collect::<Vec<_>>(),
        "duplicate_book_groups": duplicate_book_groups,
    }))
}

/// Convenience wrapper matching `server.pairing_audit.audit(cache)`.
pub fn audit(cache: &Value) -> Result<Value, String> {
    pairing_audit(cache, Some(25), cache.get("scan_time"))
}

/// A gate result supplied by the verification owner.  Diagnostics only classify
/// it; they cannot create or change a verdict.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GateVerdict {
    pub status: String,
    pub reasons: Vec<String>,
}

impl GateVerdict {
    pub fn verified() -> Self {
        Self {
            status: "verified".to_owned(),
            reasons: Vec::new(),
        }
    }

    pub fn suggested(reasons: Vec<String>) -> Self {
        Self {
            status: "suggested".to_owned(),
            reasons,
        }
    }
}

/// Classification seam equivalent to the Python audit's stub-able gate.
pub trait PairingGate {
    fn evaluate_pair(&self, left: &Match, right: &Match) -> GateVerdict;
    fn evaluate(&self, match_row: &Match, group: &crate::models::MatchGroup) -> GateVerdict;
}

fn reason_prefixes(reasons: &[String]) -> String {
    reasons
        .iter()
        .map(|reason| reason.split(':').next().unwrap_or(""))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect::<Vec<_>>()
        .join(",")
}

fn refused(class: &str, verdict: &GateVerdict) -> (String, String) {
    let prefixes = reason_prefixes(&verdict.reasons);
    let prefixes = if prefixes.is_empty() {
        "unknown"
    } else {
        &prefixes
    };
    (format!("{class}:{prefixes}"), verdict.reasons.join("; "))
}

/// Decision-order classification of one strict miss.  This is a measurement,
/// never permission to merge two listings.
pub fn classify_miss<G: PairingGate>(
    left: &Match,
    right: &Match,
    group: &crate::models::MatchGroup,
    gate: &G,
    confidence: f64,
    min_confidence: f64,
) -> (String, String) {
    if group
        .matches
        .iter()
        .any(|match_row| match_row.bookmaker == left.bookmaker)
    {
        return (
            "book_already_in_group".to_owned(),
            format!("{} is already in the group", left.bookmaker),
        );
    }
    let pair = gate.evaluate_pair(left, right);
    if pair.status != "verified" {
        return refused("pair_refused", &pair);
    }
    if confidence < min_confidence {
        return (
            "pruned_by_confidence".to_owned(),
            format!("{confidence:.3} < {min_confidence:.3}"),
        );
    }
    let verdict = gate.evaluate(left, group);
    if verdict.status != "verified" {
        return refused("group_refused", &verdict);
    }
    ("would_verify_now".to_owned(), String::new())
}

/// Supplies today's matcher without coupling diagnostics to matcher internals.
/// The raw cache rows are retained for audit spelling; rebuilt groups are only
/// used to explain misses and never replace the served grouping.
pub trait PairingRebuilder {
    fn rebuild(&self, matches: &[Match]) -> Vec<crate::models::MatchGroup>;
    fn confidence(&self, match_row: &Match, group: &crate::models::MatchGroup) -> f64;
}

/// Explain every strict miss against a caller-supplied matcher/gate.  The note
/// and rows match `server.pairing_audit.explain`; no verdict authorizes a merge.
pub fn explain<G: PairingRebuilder + PairingGate>(
    cache: &Value,
    rebuilder: &G,
    min_confidence: f64,
) -> Result<Value, String> {
    let rows: Vec<&Map<String, Value>> = cache
        .get("matches")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .collect();
    let matches: Vec<Match> = rows
        .iter()
        .map(|row| {
            serde_json::from_value(Value::Object((*row).clone()))
                .map_err(|error| format!("invalid cached match: {error}"))
        })
        .collect::<Result<_, _>>()?;

    let mut by_legs: HashMap<(String, String, String), usize> = HashMap::new();
    for (index, match_row) in matches.iter().enumerate() {
        by_legs
            .entry((
                match_row.bookmaker.clone(),
                match_row.home_team.clone(),
                match_row.away_team.clone(),
            ))
            .or_insert(index);
    }
    let groups = rebuilder.rebuild(&matches);
    let audit_input = json!({
        "matches": rows.iter().map(|row| Value::Object((*row).clone())).collect::<Vec<_>>(),
        "match_groups": groups.iter().enumerate().map(|(index, group)| {
            json!({
                "group_id": index,
                "bookmakers": group.matches.iter().map(|match_row| json!({
                    "bookmaker": match_row.bookmaker,
                    "event_id": match_row.event_id,
                })).collect::<Vec<_>>(),
            })
        }).collect::<Vec<_>>(),
    });
    let report = pairing_audit(&audit_input, None, cache.get("scan_time"))?;
    let mut group_of: HashMap<(String, String), &crate::models::MatchGroup> = HashMap::new();
    for group in &groups {
        for match_row in &group.matches {
            if !match_row.event_id.is_empty() {
                group_of.insert(
                    (match_row.bookmaker.clone(), match_row.event_id.clone()),
                    group,
                );
            }
        }
    }

    let mut explained = Vec::new();
    let mut classes = BTreeMap::new();
    let misses = report
        .get("strict_miss_examples")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    for miss in misses {
        let a_key = (
            value_text_field(miss, "bookmaker"),
            value_text_field(miss, "home_team"),
            value_text_field(miss, "away_team"),
        );
        let b_key = (
            value_text_field(miss, "other_bookmaker"),
            value_text_field(miss, "other_home"),
            value_text_field(miss, "other_away"),
        );
        let a = by_legs.get(&a_key).map(|index| &matches[*index]);
        let b = by_legs.get(&b_key).map(|index| &matches[*index]);
        let (class, detail, confidence, group) = match (a, b) {
            (Some(a), Some(b)) => match group_of.get(&(b.bookmaker.clone(), b.event_id.clone())) {
                Some(group) => {
                    let confidence = rebuilder.confidence(a, group);
                    let (class, detail) =
                        classify_miss(a, b, group, rebuilder, confidence, min_confidence);
                    (class, detail, confidence, Some(*group))
                }
                None => (
                    "unresolved_listing".to_owned(),
                    "twin has no group".to_owned(),
                    0.0,
                    None,
                ),
            },
            _ => (
                "unresolved_listing".to_owned(),
                "listing not rebuilt".to_owned(),
                0.0,
                None,
            ),
        };
        *classes.entry(class.clone()).or_insert(0_i64) += 1;
        let group_books: Vec<String> = group
            .map(|group| {
                group
                    .matches
                    .iter()
                    .map(|match_row| match_row.bookmaker.clone())
                    .collect::<BTreeSet<_>>()
                    .into_iter()
                    .collect()
            })
            .unwrap_or_default();
        let reasons: Vec<String> = if detail.is_empty() {
            Vec::new()
        } else {
            detail.split("; ").map(str::to_owned).collect()
        };
        explained.push(json!({
            "class": class,
            "detail": detail,
            "book": value_text_field(miss, "bookmaker"),
            "home": value_text_field(miss, "home_team"),
            "away": value_text_field(miss, "away_team"),
            "league": value_text_field(miss, "league"),
            "kickoff": value_text_field(miss, "kickoff"),
            "group_anchor": b.map(|b| format!("{} - {}", b.home_team, b.away_team)).unwrap_or_default(),
            "group_books": group_books,
            "confidence": py_round(confidence, 3),
            "reasons": reasons,
        }));
    }
    explained.sort_by(|left, right| {
        value_text_field(left, "class")
            .cmp(&value_text_field(right, "class"))
            .then_with(|| value_text_field(left, "book").cmp(&value_text_field(right, "book")))
            .then_with(|| value_text_field(left, "home").cmp(&value_text_field(right, "home")))
    });

    Ok(json!({
        "note": concat!(
            "Explains today's grouping of this cache with today's ledger, gate and ",
            "allowlists — not the ledger the scan ran with. A 'would_verify_now' ",
            "class is a measurement, not permission to merge (M10-4 owns that)."
        ),
        "scan_time": cache.get("scan_time").cloned().unwrap_or(Value::Null),
        "strict_misses": report.get("strict_misses").cloned().unwrap_or(integer(0)),
        "explained": explained.len(),
        "classes": classes,
        "rows": explained,
    }))
}

/// Append newest-last, replacing a repeated point for the same scan timestamp.
pub fn push_trend_point(trend: &mut Vec<Value>, point: Value, cap: usize) {
    let same_scan = trend
        .last()
        .and_then(Value::as_object)
        .and_then(|last| last.get("scan_time"))
        == point.get("scan_time");
    if same_scan {
        if let Some(last) = trend.last_mut() {
            *last = point;
        }
    } else {
        trend.push(point);
        if cap > 0 && trend.len() > cap {
            trend.drain(..trend.len() - cap);
        }
    }
}

// ---------------------------------------------------------------------------
// Opportunity summaries, near misses, and lifetimes
// ---------------------------------------------------------------------------

/// Display-only boards in the inclusive near-miss band, best first.
pub fn near_misses(boards: &[BoardObservation]) -> Vec<Value> {
    pricing_near_misses(boards, NEAR_MISS_LOW, NEAR_MISS_HIGH, NEAR_MISS_LIMIT)
}

fn python_naive_iso(epoch: f64) -> String {
    if !epoch.is_finite() {
        return format_naive_iso(epoch);
    }
    let whole = epoch.floor();
    let mut micros = ((epoch - whole) * 1_000_000.0).round() as i64;
    let mut second = whole as i64;
    if micros >= 1_000_000 {
        second = second.saturating_add(1);
        micros = 0;
    }
    if micros == 0 {
        format_naive_seconds(second as f64)
    } else {
        format!("{}.{micros:06}", format_naive_seconds(second as f64))
    }
}

fn string_field(record: &Map<String, Value>, key: &str) -> Option<String> {
    record
        .get(key)
        .and_then(Value::as_str)
        .filter(|text| !text.is_empty())
        .map(str::to_owned)
}

fn record_int(record: &Map<String, Value>, key: &str) -> i64 {
    record.get(key).and_then(Value::as_i64).unwrap_or(0)
}

/// Update first/last crossing and disappearance times.  Only crossed boards
/// enter the store; a present but no-longer-crossed board is marked disappeared.
pub fn update_lifetimes(
    tracked: &mut CrossingLifetimeStore,
    boards: &[BoardObservation],
    now: f64,
) {
    update_lifetimes_with_limits(
        tracked,
        boards,
        now,
        LIFETIME_RETENTION_SECONDS,
        LIFETIME_MAX_KEYS,
    );
}

pub fn update_lifetimes_with_limits(
    tracked: &mut CrossingLifetimeStore,
    boards: &[BoardObservation],
    now: f64,
    retention_seconds: f64,
    max_keys: usize,
) {
    let now_iso = python_naive_iso(now);
    let mut seen: IndexMap<String, &BoardObservation> = IndexMap::new();
    for board in boards {
        seen.insert(board_key(board), board);
    }
    let current_crossed: IndexMap<String, &BoardObservation> = seen
        .iter()
        .filter(|(_, board)| board.profit_percent > 0.0)
        .map(|(key, board)| (key.clone(), *board))
        .collect();

    for key in seen.keys() {
        if let Some(record) = tracked.get_mut(key) {
            record.insert("last_seen_at".to_owned(), Value::String(now_iso.clone()));
        }
    }
    for (key, board) in current_crossed {
        let record = tracked.entry(key.clone()).or_insert_with(|| {
            Map::from_iter([
                (
                    "first_crossed_at".to_owned(),
                    Value::String(now_iso.clone()),
                ),
                ("last_crossed_at".to_owned(), Value::String(now_iso.clone())),
                ("last_seen_at".to_owned(), Value::String(now_iso.clone())),
                ("disappeared_at".to_owned(), Value::Null),
                (
                    "market_type".to_owned(),
                    Value::String(board.market_type.clone()),
                ),
                ("line".to_owned(), Value::String(board.line.clone())),
                ("period".to_owned(), Value::String(board.period.clone())),
                (
                    "settlement".to_owned(),
                    Value::String(board.settlement.clone()),
                ),
            ])
        });
        record.insert("last_crossed_at".to_owned(), Value::String(now_iso.clone()));
        record.insert("last_seen_at".to_owned(), Value::String(now_iso.clone()));
        record.insert("disappeared_at".to_owned(), Value::Null);
        record.insert("last_margin".to_owned(), rounded(board.margin, 4));
        record.insert(
            "last_profit_percent".to_owned(),
            rounded(board.profit_percent, 2),
        );
    }

    let current_keys: BTreeSet<String> = current_crossed_keys(&seen);
    for (key, record) in tracked.iter_mut() {
        if !current_keys.contains(key) && record.get("disappeared_at").is_none_or(Value::is_null) {
            record.insert("disappeared_at".to_owned(), Value::String(now_iso.clone()));
        }
    }

    let cutoff = python_naive_iso(now - retention_seconds);
    let expired: Vec<String> = tracked
        .iter()
        .filter(|(_, record)| {
            record
                .get("disappeared_at")
                .and_then(Value::as_str)
                .filter(|stamp| !stamp.is_empty())
                .is_some_and(|stamp| stamp < cutoff.as_str())
        })
        .map(|(key, _)| key.clone())
        .collect();
    for key in expired {
        tracked.shift_remove(&key);
    }

    if tracked.len() > max_keys {
        let mut ordered: Vec<(String, Map<String, Value>)> = tracked
            .iter()
            .map(|(key, record)| (key.clone(), record.clone()))
            .collect();
        ordered.sort_by(|left, right| {
            string_field(&left.1, "last_seen_at")
                .unwrap_or_default()
                .cmp(&string_field(&right.1, "last_seen_at").unwrap_or_default())
                .reverse()
        });
        tracked.clear();
        for (key, record) in ordered.into_iter().take(max_keys) {
            tracked.insert(key, record);
        }
    }
}

fn current_crossed_keys(seen: &IndexMap<String, &BoardObservation>) -> BTreeSet<String> {
    seen.iter()
        .filter(|(_, board)| board.profit_percent > 0.0)
        .map(|(key, _)| key.clone())
        .collect()
}

fn epoch_micros(epoch: f64) -> i128 {
    let whole = epoch.floor();
    let mut micros = ((epoch - whole) * 1_000_000.0).round() as i128;
    let mut seconds = whole as i128;
    if micros >= 1_000_000 {
        seconds = seconds.saturating_add(1);
        micros = 0;
    }
    seconds.saturating_mul(1_000_000).saturating_add(micros)
}

fn percentile(values: &[f64], fraction: f64) -> Option<f64> {
    if values.is_empty() {
        return None;
    }
    let mut ordered = values.to_vec();
    ordered.sort_by(f64::total_cmp);
    let index = ((fraction * ordered.len() as f64).ceil() as usize)
        .saturating_sub(1)
        .min(ordered.len() - 1);
    Some(ordered[index])
}

/// p50/p90/max crossing lifetime over the bounded store.  Live crossings
/// contribute their age so far; disappeared crossings stop at disappearance.
pub fn lifetime_distribution(tracked: &CrossingLifetimeStore, now: f64) -> Value {
    let mut lifetimes = Vec::new();
    let mut alive = 0_i64;
    for record in tracked.values() {
        let Some(first_text) = string_field(record, "first_crossed_at") else {
            continue;
        };
        let Some(first) = parse_timestamp(&first_text) else {
            continue;
        };
        let disappeared = string_field(record, "disappeared_at");
        let end = match disappeared.as_deref() {
            Some(text) => match parse_timestamp(text) {
                Some(epoch) => epoch,
                None => continue,
            },
            None => {
                alive += 1;
                now
            }
        };
        let elapsed_micros = epoch_micros(end).saturating_sub(epoch_micros(first));
        lifetimes.push((elapsed_micros.max(0) as f64) / 1_000_000.0);
    }
    json!({
        "samples": lifetimes.len(),
        "alive": alive,
        "p50_sec": percentile(&lifetimes, 0.50),
        "p90_sec": percentile(&lifetimes, 0.90),
        "max_sec": lifetimes.iter().copied().max_by(f64::total_cmp),
    })
}

/// Remember served surebet ids, forgiving one missed scan by default.
pub fn update_first_seen(tracked: &mut FirstSeenStore, ids: &[String], now: f64) {
    update_first_seen_with_limit(tracked, ids, now, 1);
}

pub fn update_first_seen_with_limit(
    tracked: &mut FirstSeenStore,
    ids: &[String],
    now: f64,
    max_missed: i64,
) {
    let now_iso = python_naive_iso(now);
    let present: BTreeSet<&str> = ids.iter().map(String::as_str).collect();
    for id in &present {
        if let Some(record) = tracked.get_mut(*id) {
            record.insert("missed".to_owned(), integer(0));
        } else {
            tracked.insert(
                (*id).to_owned(),
                Map::from_iter([
                    ("first".to_owned(), Value::String(now_iso.clone())),
                    ("missed".to_owned(), integer(0)),
                ]),
            );
        }
    }
    let absent: Vec<String> = tracked
        .keys()
        .filter(|key| !present.contains(key.as_str()))
        .cloned()
        .collect();
    for id in absent {
        let missed = record_int(tracked.get(&id).expect("key exists"), "missed") + 1;
        if missed > max_missed {
            tracked.shift_remove(&id);
        } else if let Some(record) = tracked.get_mut(&id) {
            record.insert("missed".to_owned(), integer(missed));
        }
    }
}

/// Consecutive scans with one watched zero-result reason.  Other reasons reset
/// all watched streaks and return zero.
pub fn track_zero_result(streaks: &mut IndexMap<String, i64>, reason: &str) -> i64 {
    for (key, count) in streaks.iter_mut() {
        if key != reason {
            *count = 0;
        }
    }
    if ZERO_RESULT_ALERT_REASONS.contains(&reason) {
        let count = streaks.entry(reason.to_owned()).or_default();
        *count += 1;
        *count
    } else {
        0
    }
}

// ---------------------------------------------------------------------------
// State and persistence
// ---------------------------------------------------------------------------

/// All diagnostic state for the two feeds.  The two `*_value` methods are the
/// exact compatibility-file shapes; pairing and near misses remain memory-only.
#[derive(Debug, Clone)]
pub struct DiagnosticsState {
    pub coverage_budget: IndexMap<String, Value>,
    pub coverage_history: IndexMap<String, Vec<CoverageCounts>>,
    pub mapping_coverage: IndexMap<String, Value>,
    pub coverage_trend: IndexMap<String, Vec<Value>>,
    pub zero_result_streaks: IndexMap<String, IndexMap<String, i64>>,
    pub cardinality: IndexMap<String, Value>,
    pub cardinality_history: IndexMap<String, Vec<CardinalityCounts>>,

    pub opportunity_by_mode: IndexMap<String, Value>,
    pub near_misses_by_mode: IndexMap<String, Vec<Value>>,
    pub crossing_lifetimes: IndexMap<String, CrossingLifetimeStore>,
    pub first_seen: IndexMap<String, FirstSeenStore>,
    pub opportunity_history: Vec<Value>,

    pub pairing_summary: IndexMap<String, Value>,
    pub pairing_trend: IndexMap<String, Vec<Value>>,
}

impl Default for DiagnosticsState {
    fn default() -> Self {
        Self {
            coverage_budget: mode_objects(),
            coverage_history: mode_map(),
            mapping_coverage: mode_objects(),
            coverage_trend: mode_map(),
            zero_result_streaks: mode_map(),
            cardinality: mode_objects(),
            cardinality_history: mode_map(),
            opportunity_by_mode: IndexMap::new(),
            near_misses_by_mode: IndexMap::new(),
            crossing_lifetimes: mode_map(),
            first_seen: mode_map(),
            opportunity_history: Vec::new(),
            pairing_summary: IndexMap::new(),
            pairing_trend: mode_map(),
        }
    }
}

impl DiagnosticsState {
    /// Evaluate before appending this scan, exactly like the Python worker.
    /// Registry attribution is an input; no book or market names are hardcoded.
    pub fn evaluate_feed_diagnostics(
        &mut self,
        input: FeedDiagnosticsInput<'_>,
    ) -> FeedDiagnostics {
        let counts = coverage_snapshot(input.matches);
        let coverage = evaluate_coverage(
            &counts,
            self.coverage_history
                .get(input.mode)
                .map(Vec::as_slice)
                .unwrap_or(&[]),
            CoveragePolicy::default(),
        );
        self.coverage_budget
            .insert(input.mode.to_owned(), coverage.clone());
        let history = self
            .coverage_history
            .entry(input.mode.to_owned())
            .or_default();
        *history = push_history(std::mem::take(history), &counts, HISTORY_SCANS);

        let cardinality_counts = cardinality_snapshot(input.matches);
        let cardinality = evaluate_cardinality(
            &cardinality_counts,
            self.cardinality_history
                .get(input.mode)
                .map(Vec::as_slice)
                .unwrap_or(&[]),
            CardinalityPolicy::default(),
        );
        self.cardinality
            .insert(input.mode.to_owned(), cardinality.clone());
        let cardinality_history = self
            .cardinality_history
            .entry(input.mode.to_owned())
            .or_default();
        *cardinality_history = push_cardinality_history(
            std::mem::take(cardinality_history),
            &cardinality_counts,
            CARDINALITY_HISTORY_SCANS,
        );

        let mapping = mapping_coverage(
            input.matches,
            input.unmapped_before,
            input.unmapped_now,
            input.attributed_before,
            input.attributed_now,
            input.mapping_policy,
        );
        self.mapping_coverage
            .insert(input.mode.to_owned(), mapping.clone());

        let point = json!({
            "scan_time": format_naive_seconds(input.scan_started_at),
            "flag_count": coverage.get("flag_count").cloned().unwrap_or(integer(0)),
            "unmapped_rows": mapping.get("unmapped_total").cloned().unwrap_or(integer(0)),
            "mapping_coverage": mapping.get("coverage").cloned().unwrap_or(Value::Null),
            "denominator": mapping.get("denominator").cloned().unwrap_or(integer(0)),
        });
        let trend = self
            .coverage_trend
            .entry(input.mode.to_owned())
            .or_default();
        trend.push(point);
        if trend.len() > COVERAGE_TREND_MAX {
            trend.drain(..trend.len() - COVERAGE_TREND_MAX);
        }

        FeedDiagnostics {
            coverage,
            cardinality,
            mapping,
        }
    }

    /// Recompute the served-row pairing summary and append its bounded trend.
    /// Errors are stored as the same compact summary the Python API exposes.
    pub fn refresh_pairing(
        &mut self,
        mode: &str,
        matches: &Value,
        groups: &Value,
        scan_time: f64,
    ) -> Result<Value, String> {
        // No wrapper `json!` object here: it would deep-clone every listing and
        // group just to hand the audit two references it can take directly.
        match pairing_audit_parts(matches, groups, Some(25), None) {
            Ok(pairing) => Ok(self.finish_pairing(mode, pairing, scan_time)),
            Err(error) => Err(self.fail_pairing(mode, error)),
        }
    }

    /// The caller supplies the refresh clock; no wall clock is read implicitly.
    pub fn refresh_pairing_from_cache(
        &mut self,
        mode: &str,
        cache: &Value,
        scan_time: f64,
    ) -> Result<Value, String> {
        match audit(cache) {
            Ok(pairing) => Ok(self.finish_pairing(mode, pairing, scan_time)),
            Err(error) => Err(self.fail_pairing(mode, error)),
        }
    }

    /// Turn one audit product into the served summary and append its trend.
    fn finish_pairing(&mut self, mode: &str, pairing: Value, scan_time: f64) -> Value {
        let keys = [
            "matches",
            "groups",
            "ungrouped",
            "duplicate_listings",
            "strict_misses",
            "strict_miss_rate",
            "strict_miss_group_count",
            "strict_miss_groups",
            "duplicate_book_groups",
        ];
        let summary: Map<String, Value> = keys
            .into_iter()
            .map(|key| {
                (
                    key.to_owned(),
                    pairing.get(key).cloned().unwrap_or(Value::Null),
                )
            })
            .collect();
        let top_groups: Vec<Value> = pairing
            .get("strict_miss_groups")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .take(5)
            .map(|row| {
                json!({
                    "book_pair": row.get("book_pair").cloned().unwrap_or_else(|| json!("")),
                    "league": row.get("league").cloned().unwrap_or_else(|| json!("")),
                    "count": row.get("count").cloned().unwrap_or(integer(0)),
                    "share": row.get("share").cloned().unwrap_or(json!(0.0)),
                })
            })
            .collect();
        let point = json!({
            "scan_time": format_naive_seconds(scan_time),
            "matches": pairing.get("matches").cloned().unwrap_or(integer(0)),
            "strict_misses": pairing.get("strict_misses").cloned().unwrap_or(integer(0)),
            "strict_miss_rate": pairing.get("strict_miss_rate").cloned().unwrap_or(json!(0.0)),
            "strict_miss_group_count": pairing.get("strict_miss_group_count").cloned().unwrap_or(integer(0)),
            "top_groups": top_groups,
        });
        let trend = self.pairing_trend.entry(mode.to_owned()).or_default();
        push_trend_point(trend, point, PAIRING_TREND_MAX);
        let summary = Value::Object(summary);
        self.pairing_summary
            .insert(mode.to_owned(), summary.clone());
        summary
    }

    /// Record the same compact error summary the Python API exposes.
    fn fail_pairing(&mut self, mode: &str, error: String) -> String {
        let message: String = error.chars().take(200).collect();
        self.pairing_summary
            .insert(mode.to_owned(), json!({"error": message}));
        error
    }

    /// Python `_summarize_pricing`: summary plus crossing-lifetime aggregates.
    pub fn summarize_pricing(
        &mut self,
        metrics: &ScanMetrics,
        surebets: &[Surebet],
        price_dropped: &[PriceDrop],
        mode: &str,
        scan_time: f64,
        floor_profit_percent: f64,
    ) -> Value {
        let mut summary = pricing_summary(
            metrics,
            surebets,
            price_dropped,
            mode,
            scan_time,
            floor_profit_percent,
        );
        // Keep this report independent of presentation bugs in a caller's
        // summary helper: Python emits a median whenever boards exist and its
        // ISO clock uses six fractional digits when microseconds are present.
        summary["scan_time"] = Value::String(python_naive_iso(scan_time));
        let margins: Vec<f64> = metrics.boards.iter().map(|board| board.margin).collect();
        let profits: Vec<f64> = metrics
            .boards
            .iter()
            .map(|board| board.profit_percent)
            .collect();
        summary["median_margin"] = if margins.is_empty() {
            Value::Null
        } else {
            rounded(median(&margins), 4)
        };
        summary["median_profit_percent"] = if profits.is_empty() {
            Value::Null
        } else {
            rounded(median(&profits), 2)
        };
        let tracked = self.crossing_lifetimes.entry(mode.to_owned()).or_default();
        update_lifetimes(tracked, &metrics.boards, scan_time);
        summary["lifetime"] = lifetime_distribution(tracked, scan_time);
        summary["tracked_crossings"] = integer(tracked.len() as i64);
        summary
    }

    /// Python `_opportunity_stage`: pricing summary, zero-result streak,
    /// display-only near misses, and the newest-first bounded aggregate history.
    pub fn summarize_scan(
        &mut self,
        metrics: &ScanMetrics,
        surebets: &[Surebet],
        price_dropped: &[PriceDrop],
        mode: &str,
        scan_time: f64,
        floor_profit_percent: f64,
    ) -> Value {
        let mut summary = self.summarize_pricing(
            metrics,
            surebets,
            price_dropped,
            mode,
            scan_time,
            floor_profit_percent,
        );
        let reason = summary
            .get("zero_result_reason")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let streak = track_zero_result(
            self.zero_result_streaks.entry(mode.to_owned()).or_default(),
            reason,
        );
        summary["zero_result_streak"] = integer(streak);
        self.opportunity_by_mode
            .insert(mode.to_owned(), summary.clone());
        self.near_misses_by_mode
            .insert(mode.to_owned(), near_misses(&metrics.boards));
        self.opportunity_history.insert(0, summary.clone());
        self.opportunity_history.truncate(OPPORTUNITY_HISTORY_MAX);
        summary
    }

    pub fn near_misses(&self, mode: &str) -> Vec<Value> {
        self.near_misses_by_mode
            .get(mode)
            .cloned()
            .unwrap_or_default()
    }

    /// Update the display-only surebet age store and stamp served rows.  This
    /// changes no id, odds, stake, verification verdict, or pricing decision.
    pub fn stamp_first_seen(&mut self, mode: &str, surebets: &mut [Surebet], now: f64) {
        let tracked = self.first_seen.entry(mode.to_owned()).or_default();
        let ids: Vec<String> = surebets.iter().map(|surebet| surebet.id.clone()).collect();
        update_first_seen(tracked, &ids, now);
        for surebet in surebets {
            surebet.first_seen_at = tracked
                .get(&surebet.id)
                .and_then(|record| string_field(record, "first"))
                .filter(|first| parse_timestamp(first).is_some());
        }
    }

    /// Exact `cache/coverage_budget.json` shape.
    pub fn coverage_budget_value(&self) -> Value {
        json!({
            "last": self.coverage_budget,
            "history": self.coverage_history,
            "mapping": self.mapping_coverage,
            "trend": self.coverage_trend,
            "streaks": self.zero_result_streaks,
            "cardinality": self.cardinality,
            "cardinality_history": self.cardinality_history,
        })
    }

    /// Restore the same typed/sanitized fields as `_load_coverage_budget`.
    pub fn load_coverage_budget_value(&mut self, value: &Value) {
        let Some(root) = value.as_object() else {
            return;
        };
        if let Some(last) = root.get("last").and_then(Value::as_object) {
            self.coverage_budget = restore_feed_objects(last);
        }
        if let Some(history) = root.get("history").and_then(Value::as_object) {
            self.coverage_history = restore_feed_series(history, HISTORY_SCANS, |sample| {
                sample
                    .iter()
                    .filter_map(|(key, value)| {
                        persisted_integer(value).map(|count| (key.clone(), count))
                    })
                    .collect()
            });
        }
        if let Some(mapping) = root.get("mapping").and_then(Value::as_object) {
            self.mapping_coverage = restore_feed_objects(mapping);
        }
        if let Some(trend) = root.get("trend").and_then(Value::as_object) {
            self.coverage_trend = restore_value_series(trend, COVERAGE_TREND_MAX);
        }
        if let Some(streaks) = root.get("streaks").and_then(Value::as_object) {
            self.zero_result_streaks = IndexMap::new();
            for mode in ["prematch", "live"] {
                let counts = streaks
                    .get(mode)
                    .and_then(Value::as_object)
                    .map(|counts| {
                        counts
                            .iter()
                            .filter_map(|(reason, count)| {
                                persisted_integer(count).map(|count| (reason.clone(), count))
                            })
                            .collect()
                    })
                    .unwrap_or_default();
                self.zero_result_streaks.insert(mode.to_owned(), counts);
            }
        }
        if let Some(cardinality) = root.get("cardinality").and_then(Value::as_object) {
            self.cardinality = restore_feed_objects(cardinality);
        }
        if let Some(history) = root.get("cardinality_history").and_then(Value::as_object) {
            self.cardinality_history =
                restore_feed_series(history, CARDINALITY_HISTORY_SCANS, |sample| {
                    sample
                        .iter()
                        .filter_map(|(key, entry)| {
                            let entry = entry.as_object()?;
                            let fields: IndexMap<String, i64> = entry
                                .iter()
                                .filter_map(|(field, value)| {
                                    persisted_integer(value).map(|value| (field.clone(), value))
                                })
                                .collect();
                            Some((key.clone(), fields))
                        })
                        .collect()
                });
        }
    }

    /// Restore the in-memory pairing trend the server carries across scans.
    /// Python keeps `_pairing_trend` in memory only; the server sends it in
    /// the post-scrape state so a Rust scan appends to it instead of starting
    /// a fresh one-point series every scan.
    pub fn load_pairing_trend_value(&mut self, value: &Value) {
        if let Some(trend) = value.as_object() {
            self.pairing_trend = restore_value_series(trend, PAIRING_TREND_MAX);
        }
    }

    /// Exact `cache/opportunity_metrics.json` shape.  Full boards, matches,
    /// prices and destinations are deliberately absent.
    pub fn opportunity_metrics_value(&self) -> Value {
        json!({
            "last": self.opportunity_by_mode,
            "lifetimes": self.crossing_lifetimes,
            "first_seen": self.first_seen,
            "history": self.opportunity_history,
        })
    }

    /// Restore the same shape checks and bounds as `_load_opportunity_metrics`.
    pub fn load_opportunity_metrics_value(&mut self, value: &Value) {
        let Some(root) = value.as_object() else {
            return;
        };
        if let Some(last) = root.get("last").and_then(Value::as_object) {
            self.opportunity_by_mode = last
                .iter()
                .filter(|(_, value)| value.is_object())
                .map(|(mode, value)| (mode.clone(), value.clone()))
                .collect();
        }
        if let Some(lifetimes) = root.get("lifetimes").and_then(Value::as_object) {
            self.crossing_lifetimes = restore_record_modes(lifetimes);
        }
        if let Some(first_seen) = root.get("first_seen").and_then(Value::as_object) {
            self.first_seen = restore_record_modes(first_seen);
        }
        if let Some(history) = root.get("history").and_then(Value::as_array) {
            self.opportunity_history = history
                .iter()
                .filter(|value| value.is_object())
                .take(OPPORTUNITY_HISTORY_MAX)
                .cloned()
                .collect();
        }
    }

    /// Load both canonical files.  Missing, unreadable or malformed files retain
    /// defaults, matching `server.json_store.read_json` recovery.
    pub fn load(paths: &DiagnosticsPaths) -> Self {
        let mut state = Self::default();
        if let Ok(value) = read_json(&paths.coverage_budget) {
            state.load_coverage_budget_value(&value);
        }
        if let Ok(value) = read_json(&paths.opportunity_metrics) {
            state.load_opportunity_metrics_value(&value);
        }
        state
    }

    pub fn save_coverage_budget(&self, path: impl AsRef<Path>) -> io::Result<()> {
        write_json_atomic(path.as_ref(), &self.coverage_budget_value())
    }

    pub fn save_opportunity_metrics(&self, path: impl AsRef<Path>) -> io::Result<()> {
        write_json_atomic(path.as_ref(), &self.opportunity_metrics_value())
    }

    pub fn save(&self, paths: &DiagnosticsPaths) -> io::Result<()> {
        self.save_coverage_budget(&paths.coverage_budget)?;
        self.save_opportunity_metrics(&paths.opportunity_metrics)
    }
}

fn restore_feed_objects(source: &Map<String, Value>) -> IndexMap<String, Value> {
    ["prematch", "live"]
        .into_iter()
        .filter_map(|mode| {
            source
                .get(mode)
                .filter(|value| value.is_object())
                .map(|value| (mode.to_owned(), value.clone()))
        })
        .collect()
}

fn restore_value_series(source: &Map<String, Value>, cap: usize) -> IndexMap<String, Vec<Value>> {
    let mut restored = IndexMap::new();
    for mode in ["prematch", "live"] {
        let mut values: Vec<Value> = source
            .get(mode)
            .and_then(Value::as_array)
            .map(|values| {
                values
                    .iter()
                    .filter(|value| value.is_object())
                    .cloned()
                    .collect()
            })
            .unwrap_or_default();
        if cap > 0 && values.len() > cap {
            values.drain(..values.len() - cap);
        }
        restored.insert(mode.to_owned(), values);
    }
    restored
}

fn restore_feed_series<V>(
    source: &Map<String, Value>,
    cap: usize,
    parse: impl Fn(&Map<String, Value>) -> V,
) -> IndexMap<String, Vec<V>> {
    let mut restored = IndexMap::new();
    for mode in ["prematch", "live"] {
        let mut values: Vec<V> = source
            .get(mode)
            .and_then(Value::as_array)
            .map(|values| {
                values
                    .iter()
                    .filter(|value| value.is_object())
                    .map(|value| parse(value.as_object().expect("object")))
                    .collect()
            })
            .unwrap_or_default();
        if cap > 0 && values.len() > cap {
            values.drain(..values.len() - cap);
        }
        restored.insert(mode.to_owned(), values);
    }
    restored
}

fn restore_record_modes(source: &Map<String, Value>) -> IndexMap<String, CrossingLifetimeStore> {
    let mut restored = IndexMap::new();
    for mode in ["prematch", "live"] {
        let records = source
            .get(mode)
            .and_then(Value::as_object)
            .map(|records| {
                records
                    .iter()
                    .filter(|(_, value)| value.is_object())
                    .map(|(key, value)| (key.clone(), value.as_object().expect("object").clone()))
                    .collect()
            })
            .unwrap_or_default();
        restored.insert(mode.to_owned(), records);
    }
    restored
}

#[derive(Debug, Clone)]
pub struct DiagnosticsPaths {
    pub coverage_budget: PathBuf,
    pub opportunity_metrics: PathBuf,
}

impl DiagnosticsPaths {
    pub fn new(
        coverage_budget: impl Into<PathBuf>,
        opportunity_metrics: impl Into<PathBuf>,
    ) -> Self {
        Self {
            coverage_budget: coverage_budget.into(),
            opportunity_metrics: opportunity_metrics.into(),
        }
    }
}

fn write_json_atomic(path: &Path, payload: &Value) -> io::Result<()> {
    static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);
    let parent = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let bytes = serde_json::to_vec(payload).map_err(io::Error::other)?;
    let temp_path = loop {
        let nonce = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let candidate = parent.join(format!(".diagnostics.{}.{nonce}.tmp", std::process::id()));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        match options.open(&candidate) {
            Ok(file) => break (candidate, file),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error),
        }
    };
    let (temp_path, mut file) = temp_path;
    let result = (|| {
        file.write_all(&bytes)?;
        file.flush()?;
        file.sync_all()?;
        fs::rename(&temp_path, path)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temp_path);
    }
    result
}

// ---------------------------------------------------------------------------
// Focused ports of the Python diagnostic tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use crate::evidence::{team_alias_key, Evidence, MappingClaim};
    use crate::models::{Market, MatchGroup};
    use serde_json::Value as JsonValue;

    fn match_row(book: &str, sport: &str, markets: usize) -> Match {
        Match {
            bookmaker: book.to_owned(),
            sport: sport.to_owned(),
            home_team: "Home".to_owned(),
            away_team: "Away".to_owned(),
            markets: (0..markets)
                .map(|index| Market {
                    market_type: format!("market_{index}"),
                    odds: Vec::new(),
                    source_id: String::new(),
                    source_context: BTreeMap::new(),
                    outcome_ids: BTreeMap::new(),
                    settlement: "full_time".to_owned(),
                    period: "full_time".to_owned(),
                    source_updated_at: None,
                    stale_price: false,
                    stale_reason: String::new(),
                })
                .collect(),
            home_team_normalized: String::new(),
            away_team_normalized: String::new(),
            home_team_source: String::new(),
            away_team_source: String::new(),
            league: String::new(),
            league_normalized: String::new(),
            country: String::new(),
            country_normalized: String::new(),
            kickoff: None,
            url: String::new(),
            match_code: String::new(),
            event_id: String::new(),
            betradar_id: String::new(),
            leg: String::new(),
            source_context: BTreeMap::new(),
            deep_link_verified: false,
            category_tags: Vec::new(),
            is_swapped: false,
            is_live: false,
            fetched_at: None,
            source_updated_at: None,
        }
    }

    fn counts(entries: &[(&str, i64)]) -> CoverageCounts {
        entries
            .iter()
            .map(|(key, count)| ((*key).to_owned(), *count))
            .collect()
    }

    fn cardinality(entries: &[(&str, i64, i64)]) -> CardinalityCounts {
        entries
            .iter()
            .map(|(key, events, markets)| {
                (
                    (*key).to_owned(),
                    IndexMap::from([
                        ("events".to_owned(), *events),
                        ("markets".to_owned(), *markets),
                    ]),
                )
            })
            .collect()
    }

    fn board(event: &str, margin: f64, profit: f64) -> BoardObservation {
        BoardObservation {
            event_key: event.to_owned(),
            market_type: "btts".to_owned(),
            line: String::new(),
            period: "full_time".to_owned(),
            settlement: "full_time".to_owned(),
            margin,
            profit_percent: profit,
            bookmakers: vec!["a".to_owned(), "b".to_owned()],
            home_team: "Home".to_owned(),
            away_team: "Away".to_owned(),
            league: "League".to_owned(),
            kickoff: "2026-11-07T18:00:00".to_owned(),
            sport: "football".to_owned(),
        }
    }

    fn cached_match(book: &str, event: &str) -> JsonValue {
        json!({
            "bookmaker": book,
            "home_team": "Alpha",
            "away_team": "Beta",
            "league_normalized": "league",
            "kickoff": "2026-11-07T18:00:00",
            "event_id": event,
        })
    }

    fn cached_group(id: i64, members: &[JsonValue]) -> JsonValue {
        json!({
            "group_id": id,
            "bookmakers": members.iter().map(|member| json!({
                "bookmaker": member["bookmaker"],
                "event_id": member["event_id"],
            })).collect::<Vec<_>>(),
        })
    }

    #[test]
    fn coverage_snapshot_and_material_drop_match_python() {
        let snapshot = coverage_snapshot(&[
            match_row("a", "football", 1),
            match_row("a", "football", 1),
            match_row("b", "football", 1),
        ]);
        assert_eq!(snapshot["a|football|market_0"], 2);
        assert_eq!(snapshot["b|football|market_0"], 1);

        let history = vec![counts(&[
            ("a|football|market_0", 10),
            ("b|football|market_0", 10),
        ])];
        let current = counts(&[("a|football|market_0", 1), ("b|football|market_0", 10)]);
        let report = evaluate_coverage(&current, &history, CoveragePolicy::default());
        assert_eq!(report["flag_count"], 1);
        assert_eq!(report["flags"][0]["kind"], "material_drop");
        assert_eq!(report["flags"][0]["drop_ratio"], 0.9);
        assert_eq!(report["flags"][0]["peer_rows"], 10);
    }

    #[test]
    fn coverage_silent_zero_requires_a_populated_peer() {
        let history = vec![counts(&[
            ("a|football|market_0", 10),
            ("b|football|market_0", 10),
        ])];
        let report = evaluate_coverage(
            &counts(&[("a|football|market_0", 0), ("b|football|market_0", 12)]),
            &history,
            CoveragePolicy::default(),
        );
        assert_eq!(report["flags"][0]["kind"], "silent_zero");
        assert_eq!(report["flags"][0]["peer_books"], 1);
        let empty = evaluate_coverage(
            &counts(&[("a|football|market_0", 0), ("b|football|market_0", 0)]),
            &history,
            CoveragePolicy::default(),
        );
        assert_eq!(empty["flag_count"], 0);
        let thin = evaluate_coverage(
            &counts(&[("a|football|market_0", 0)]),
            &[counts(&[("a|football|market_0", 1)])],
            CoveragePolicy::default(),
        );
        assert_eq!(thin["flag_count"], 0);
    }

    #[test]
    fn coverage_history_is_bounded_and_zero_cap_matches_python() {
        let mut history = Vec::new();
        for value in 0..30 {
            history = push_history(
                history,
                &counts(&[("a|football|market_0", value)]),
                HISTORY_SCANS,
            );
        }
        assert_eq!(history.len(), 20);
        assert_eq!(history[19]["a|football|market_0"], 29);
        let unbounded = push_history(history, &counts(&[("a|football|market_0", 30)]), 0);
        assert_eq!(unbounded.len(), 21);
    }

    #[test]
    fn cardinality_event_drop_and_quarantine_match_python() {
        let history = vec![
            cardinality(&[("a|football", 40, 200), ("b|football", 40, 200)]),
            cardinality(&[("a|football", 40, 200), ("b|football", 40, 200)]),
            cardinality(&[("a|football", 40, 200), ("b|football", 40, 200)]),
        ];
        let current = cardinality(&[("a|football", 4, 20), ("b|football", 40, 200)]);
        let report = evaluate_cardinality(&current, &history, CardinalityPolicy::default());
        assert_eq!(report["flag_count"], 1);
        assert_eq!(report["flags"][0]["kind"], "event_drop");
        assert_eq!(report["flags"][0]["drop_ratio"], 0.9);
        assert_eq!(
            cardinality_book_reasons(&report),
            IndexMap::from([("a".to_owned(), vec!["cardinality_drop".to_owned()])])
        );
    }

    #[test]
    fn cardinality_thin_markets_and_shared_dip_match_python() {
        let history = vec![cardinality(&[
            ("a|football", 40, 200),
            ("b|football", 40, 200),
        ])];
        let thin = evaluate_cardinality(
            &cardinality(&[("a|football", 40, 80), ("b|football", 40, 200)]),
            &history,
            CardinalityPolicy::default(),
        );
        assert_eq!(thin["flags"][0]["kind"], "market_thin");
        assert_eq!(thin["flags"][0]["baseline_per_event"], 5.0);
        assert_eq!(thin["flags"][0]["observed_per_event"], 2.0);

        let shared = evaluate_cardinality(
            &cardinality(&[("a|football", 4, 20), ("b|football", 5, 25)]),
            &history,
            CardinalityPolicy::default(),
        );
        assert_eq!(shared["flag_count"], 0);
        let normal = evaluate_cardinality(
            &cardinality(&[("a|football", 30, 150), ("b|football", 40, 200)]),
            &history,
            CardinalityPolicy::default(),
        );
        assert_eq!(normal["flag_count"], 0);
    }

    #[test]
    fn cardinality_short_baseline_and_history_bound_match_python() {
        let history = vec![cardinality(&[("a|football", 4, 20), ("b|football", 4, 20)])];
        let report = evaluate_cardinality(
            &cardinality(&[("a|football", 1, 5), ("b|football", 4, 20)]),
            &history,
            CardinalityPolicy::default(),
        );
        assert_eq!(report["flag_count"], 0);

        let mut bounded = Vec::new();
        for value in 0..30 {
            bounded = push_cardinality_history(
                bounded,
                &cardinality(&[("a|football", value, value * 2)]),
                CARDINALITY_HISTORY_SCANS,
            );
        }
        assert_eq!(bounded.len(), 20);
        assert_eq!(bounded[19]["a|football"]["events"], 29);
    }

    #[test]
    fn cardinality_tennis_is_reported_but_never_quarantined() {
        let history = vec![cardinality(&[
            ("a|tennis", 352, 700),
            ("b|tennis", 240, 480),
        ])];
        let report = evaluate_cardinality(
            &cardinality(&[("a|tennis", 54, 108), ("b|tennis", 245, 490)]),
            &history,
            CardinalityPolicy::default(),
        );
        assert_eq!(report["flag_count"], 1);
        assert_eq!(report["flags"][0]["sport"], "tennis");
        assert!(cardinality_book_reasons(&report).is_empty());
    }

    #[test]
    fn mapping_coverage_uses_attributed_positive_deltas_only() {
        let matches = vec![match_row("a", "football", 20)];
        let after = MarketCounters::from([
            ("a:priced".to_owned(), 5),
            ("a:long_tail".to_owned(), 9),
            ("b:reset".to_owned(), 1),
        ]);
        let before = MarketCounters::from([
            ("a:priced".to_owned(), 2),
            ("a:long_tail".to_owned(), 9),
            ("b:reset".to_owned(), 8),
        ]);
        let attributed_after =
            MarketCounters::from([("a:priced".to_owned(), 5), ("b:reset".to_owned(), 0)]);
        let attributed_before =
            MarketCounters::from([("a:priced".to_owned(), 2), ("b:reset".to_owned(), 8)]);
        let report = mapping_coverage(
            &matches,
            &before,
            &after,
            &attributed_before,
            &attributed_after,
            MappingPolicy::default(),
        );
        assert_eq!(report["numerator"], 20);
        assert_eq!(report["denominator"], 23);
        assert_eq!(report["unmapped_total"], 3);
        assert_eq!(report["attributed_unmapped"], 3);
        assert_eq!(report["unpriced_unmapped"], 0);
        assert_eq!(report["coverage"], 0.8696);
        assert_eq!(report["below_floor"], true);
        assert_eq!(report["per_book"]["a"]["unmapped_observed"], 3);
    }

    #[test]
    fn mapping_coverage_empty_and_unpriced_long_tail_are_not_failures() {
        let empty = mapping_coverage(
            &[],
            &MarketCounters::new(),
            &MarketCounters::new(),
            &MarketCounters::new(),
            &MarketCounters::new(),
            MappingPolicy::default(),
        );
        assert_eq!(empty["coverage"], Value::Null);
        assert_eq!(empty["below_floor"], false);

        let observed = MarketCounters::from([("a:999".to_owned(), 2)]);
        let report = mapping_coverage(
            &[match_row("a", "football", 90)],
            &MarketCounters::new(),
            &observed,
            &MarketCounters::new(),
            &MarketCounters::new(),
            MappingPolicy::default(),
        );
        assert_eq!(report["unmapped_total"], 2);
        assert_eq!(report["unpriced_unmapped"], 2);
        assert_eq!(report["denominator"], 90);
        assert_eq!(report["coverage"], 1.0);
        assert_eq!(report["below_floor"], false);
    }

    #[test]
    fn mapping_coverage_tiny_scan_has_a_ratio_but_cannot_alert() {
        let before = MarketCounters::from([("a:999".to_owned(), 7)]);
        let after = MarketCounters::from([("a:999".to_owned(), 8)]);
        let report = mapping_coverage(
            &[match_row("a", "football", 2)],
            &before,
            &after,
            &before,
            &after,
            MappingPolicy::default(),
        );
        assert_eq!(report["unmapped_total"], 1);
        assert_eq!(report["denominator"], 3);
        assert_eq!(report["coverage"], 0.6667);
        assert_eq!(report["below_floor"], false);
    }

    #[test]
    fn ledger_coverage_counts_quarantine_staleness_and_cached_rows() {
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let mut ledger = MappingLedger::new("unused.json");
        let accepted_key = team_alias_key("A", "B");
        ledger
            .accept_at(
                "team_alias",
                &accepted_key,
                &[Evidence::new("betradar_shared_id")],
                "proven",
                now,
            )
            .unwrap();
        let quarantined_key = team_alias_key("C", "D");
        ledger
            .quarantine_at(
                "team_alias",
                &quarantined_key,
                &[Evidence::new("similarity")],
                "similarity_only",
                true,
                now,
            )
            .unwrap();
        ledger.claims.insert(
            "team_alias:old".to_owned(),
            MappingClaim {
                kind: "team_alias".to_owned(),
                key: "old".to_owned(),
                status: ACCEPTED.to_owned(),
                last_seen: "2020-01-01T00:00:00".to_owned(),
                ..MappingClaim::new("team_alias", "old")
            },
        );
        let rows = vec![match_row("a", "football", 1), match_row("b", "football", 0)];
        let report = build_mapping_coverage(
            &ledger,
            &rows,
            &[
                json!({"status": "verified"}),
                json!({"status": "suggested"}),
            ],
            "prematch",
            Some(&MarketCounters::from([("a:999".to_owned(), 2)])),
            now,
        );
        assert_eq!(report["generated_at"], "2026-11-08T12:00:00Z");
        assert_eq!(report["books"]["a"]["markets"], 1);
        assert_eq!(report["books"]["b"]["matches"], 1);
        assert_eq!(report["groups"], json!({"total": 2, "verified": 1}));
        assert_eq!(report["claims"]["by_status"]["accepted"], 2);
        assert_eq!(report["claims"]["by_status"]["quarantined"], 1);
        assert_eq!(report["quarantined"][0]["reason"], "similarity_only");
        assert_eq!(report["stale"][0]["key"], "old");

        let cached = vec![json!({
            "bookmaker": "a",
            "markets": [{"market_type": "1x2"}, {"market_type": "btts"}],
        })];
        let cached_report = build_mapping_coverage(&ledger, &cached, &[], "live", None, now);
        assert_eq!(cached_report["books"]["a"]["markets"], 2);
    }

    #[test]
    fn pairing_audit_finds_strict_misses_and_duplicate_listings() {
        let a = cached_match("a", "1");
        let b = cached_match("b", "2");
        let c = cached_match("c", "3");
        let cache = json!({
            "scan_time": "2026-11-07T18:00:00",
            "matches": [a, b, c],
            "match_groups": [cached_group(1, &[cached_match("a", "1"), cached_match("b", "2")])],
        });
        let report = audit(&cache).unwrap();
        assert_eq!(report["matches"], 3);
        assert_eq!(report["groups"], 1);
        assert_eq!(report["strict_misses"], 1);
        assert_eq!(report["strict_miss_examples"][0]["bookmaker"], "c");
        assert_eq!(report["strict_miss_rate"], 0.3333);
        assert_eq!(report["group_sizes"], json!({"2": 1}));
        assert_eq!(report["strict_miss_group_count"], 1);

        let duplicate = json!({
            "matches": [cached_match("a", "1"), cached_match("b", "2"), cached_match("a", "3")],
            "match_groups": [cached_group(1, &[cached_match("a", "1"), cached_match("b", "2")])],
        });
        let duplicate_report = audit(&duplicate).unwrap();
        assert_eq!(duplicate_report["strict_misses"], 0);
        assert_eq!(duplicate_report["duplicate_listings"], 1);
    }

    #[test]
    fn pairing_audit_reports_duplicate_book_groups_and_example_cap() {
        let members = vec![cached_match("a", "1"), cached_match("a", "2")];
        let cache = json!({
            "matches": members,
            "match_groups": [cached_group(7, &members)],
        });
        let report = audit(&cache).unwrap();
        assert_eq!(report["duplicate_book_groups"], json!([7]));
        let matches = vec![
            cached_match("a", "1"),
            cached_match("b", "2"),
            cached_match("c", "3"),
            cached_match("d", "4"),
        ];
        let cache = json!({
            "matches": matches,
            "match_groups": [cached_group(1, &[cached_match("a", "1"), cached_match("b", "2")])],
        });
        assert_eq!(
            pairing_audit(&cache, Some(1), None).unwrap()["strict_miss_examples"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        assert_eq!(
            pairing_audit(&cache, None, None).unwrap()["strict_miss_examples"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
    }

    #[test]
    fn pairing_summary_trend_replaces_a_refresh_of_the_same_second() {
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let mut state = DiagnosticsState::default();
        let empty = json!([]);
        state
            .refresh_pairing("prematch", &empty, &empty, now)
            .unwrap();
        state
            .refresh_pairing("prematch", &empty, &empty, now + 0.5)
            .unwrap();
        assert_eq!(state.pairing_trend["prematch"].len(), 1);
        assert_eq!(
            state.pairing_trend["prematch"][0]["scan_time"],
            "2026-11-08T12:00:00"
        );
        assert_eq!(state.pairing_summary["prematch"]["matches"], 0);
        assert_eq!(state.pairing_summary["prematch"]["strict_miss_rate"], 0.0);
    }

    #[test]
    fn near_misses_are_banded_deduplicated_sorted_and_price_free() {
        let boards = vec![
            board("a", 0.98, 2.0),
            board("b", 1.0, -0.1),
            board("c", 1.005, -0.1),
            board("d", 1.01, -0.1),
            board("e", 1.0101, -0.1),
            board("c", 1.002, -0.1),
        ];
        let rows = near_misses(&boards);
        assert_eq!(
            rows.iter()
                .map(|row| row["event_key"].as_str().unwrap())
                .collect::<Vec<_>>(),
            vec!["b", "c", "d"]
        );
        assert_eq!(rows[1]["margin"], 1.002);
        for forbidden in ["odds", "stake", "url", "destination"] {
            assert!(rows[0].get(forbidden).is_none());
        }
        let many = (0..60)
            .map(|index| board(&format!("event:{index}"), 1.005, -0.1))
            .collect::<Vec<_>>();
        assert_eq!(near_misses(&many).len(), 50);
    }

    #[test]
    fn opportunity_reasons_rates_and_streak_match_python() {
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let mut state = DiagnosticsState::default();
        let metrics = ScanMetrics {
            groups_total: 1,
            groups_verified: 1,
            boards: vec![board("event", 1.01, -0.5)],
            ..ScanMetrics::default()
        };
        let summary = state.summarize_scan(&metrics, &[], &[], "prematch", now, 0.5);
        assert_eq!(summary["boards"], 1);
        assert_eq!(summary["crossed"], 0);
        assert_eq!(summary["zero_result_reason"], "no_crossing");
        assert_eq!(summary["crossing_rate_percent"], 0.0);
        assert_eq!(summary["median_margin"], 1.01);
        assert_eq!(summary["median_profit_percent"], -0.5);
        assert_eq!(summary["zero_result_streak"], 0);

        let below_floor = ScanMetrics {
            groups_total: 1,
            groups_verified: 1,
            boards: vec![board("event", 0.999, 0.1)],
            ..ScanMetrics::default()
        };
        let summary = state.summarize_scan(&below_floor, &[], &[], "prematch", now, 0.5);
        assert_eq!(summary["crossed"], 1);
        assert_eq!(summary["crossed_above_floor"], 0);
        assert_eq!(summary["zero_result_reason"], "crossing_below_floor");

        let stale = ScanMetrics {
            groups_total: 1,
            groups_stale: 1,
            ..ScanMetrics::default()
        };
        for expected in [1, 2] {
            let summary = state.summarize_scan(&stale, &[], &[], "prematch", now, 0.5);
            assert_eq!(summary["zero_result_reason"], "stale_data");
            assert_eq!(summary["zero_result_streak"], expected);
        }
        let unverified = ScanMetrics {
            groups_total: 2,
            groups_unverified: 2,
            ..ScanMetrics::default()
        };
        let summary = state.summarize_scan(&unverified, &[], &[], "prematch", now, 0.5);
        assert_eq!(summary["zero_result_reason"], "unverified_data");
        assert_eq!(summary["zero_result_streak"], 0);
        assert_eq!(state.zero_result_streaks["prematch"]["stale_data"], 0);
    }

    #[test]
    fn crossing_lifetimes_record_disappearance_and_distribution() {
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let mut tracked = CrossingLifetimeStore::new();
        let observation = board("event:1", 0.99, 1.01);
        update_lifetimes(&mut tracked, std::slice::from_ref(&observation), now);
        let key = board_key(&observation);
        assert_eq!(tracked[&key]["first_crossed_at"], "2026-11-08T12:00:00");
        assert_eq!(tracked[&key]["disappeared_at"], Value::Null);
        let later = now + 300.0;
        update_lifetimes(&mut tracked, &[], later);
        assert_eq!(tracked[&key]["disappeared_at"], "2026-11-08T12:05:00");
        let distribution = lifetime_distribution(&tracked, later);
        assert_eq!(distribution["samples"], 1);
        assert_eq!(distribution["alive"], 0);
        assert_eq!(distribution["p50_sec"], 300.0);
        assert_eq!(distribution["p90_sec"], 300.0);
    }

    #[test]
    fn fixed_clock_formatting_uses_seconds_or_six_microseconds() {
        let whole = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let fractional = parse_timestamp("2026-11-08T12:00:00.123456").unwrap();
        let one_micro = parse_timestamp("2026-11-08T12:00:00.000001").unwrap();
        assert_eq!(python_naive_iso(whole), "2026-11-08T12:00:00");
        assert_eq!(python_naive_iso(fractional), "2026-11-08T12:00:00.123456");
        assert_eq!(python_naive_iso(one_micro), "2026-11-08T12:00:00.000001");
        assert_eq!(format_naive_seconds(fractional), "2026-11-08T12:00:00");

        let observation = board("fractional", 0.99, 1.0);
        let mut tracked = CrossingLifetimeStore::new();
        update_lifetimes(&mut tracked, std::slice::from_ref(&observation), fractional);
        let later = fractional + 300.123456;
        update_lifetimes(&mut tracked, &[], later);
        let distribution = lifetime_distribution(&tracked, later);
        assert_eq!(distribution["p50_sec"], 300.123456);
        assert_eq!(
            tracked[&board_key(&observation)]["disappeared_at"],
            "2026-11-08T12:05:00.246912"
        );
    }

    #[test]
    fn lifetime_store_is_bounded_and_first_seen_forgives_one_miss() {
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let boards = (0..5)
            .map(|index| board(&format!("event:{index}"), 0.99, 1.0))
            .collect::<Vec<_>>();
        let mut tracked = CrossingLifetimeStore::new();
        update_lifetimes_with_limits(&mut tracked, &boards, now, 604_800.0, 2);
        assert_eq!(tracked.len(), 2);

        let mut first_seen = FirstSeenStore::new();
        update_first_seen(&mut first_seen, &["sb-1".to_owned()], now);
        update_first_seen(&mut first_seen, &[], now + 600.0);
        assert_eq!(first_seen["sb-1"]["missed"], 1);
        update_first_seen(&mut first_seen, &["sb-1".to_owned()], now + 1_200.0);
        assert_eq!(first_seen["sb-1"]["missed"], 0);
        assert_eq!(first_seen["sb-1"]["first"], "2026-11-08T12:00:00");
        update_first_seen(&mut first_seen, &[], now + 1_800.0);
        update_first_seen(&mut first_seen, &[], now + 2_400.0);
        assert!(first_seen.is_empty());

        let mut surebet: Surebet = serde_json::from_value(json!({
            "id": "sb-1",
            "home_team": "Home",
            "away_team": "Away",
            "market_type": "btts",
            "profit_percent": 1.0,
            "total_margin": 0.99,
            "stakes": [],
            "found_at": "2026-11-08T12:00:00",
        }))
        .unwrap();
        let mut state = DiagnosticsState::default();
        state.stamp_first_seen("prematch", std::slice::from_mut(&mut surebet), now);
        assert_eq!(
            surebet.first_seen_at.as_deref(),
            Some("2026-11-08T12:00:00")
        );
        state.stamp_first_seen("prematch", std::slice::from_mut(&mut surebet), now + 600.0);
        assert_eq!(
            surebet.first_seen_at.as_deref(),
            Some("2026-11-08T12:00:00")
        );
    }

    #[test]
    fn canonical_state_files_round_trip_with_bounds_and_no_boards() {
        let directory = tempfile::tempdir().unwrap();
        let paths = DiagnosticsPaths::new(
            directory.path().join("cache/coverage_budget.json"),
            directory.path().join("cache/opportunity_metrics.json"),
        );
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let mut state = DiagnosticsState::default();
        let metrics = ScanMetrics {
            groups_total: 1,
            groups_verified: 1,
            boards: vec![board("event", 1.005, -0.5)],
            ..ScanMetrics::default()
        };
        state.summarize_scan(&metrics, &[], &[], "prematch", now, 0.5);
        let empty = MarketCounters::new();
        state.evaluate_feed_diagnostics(FeedDiagnosticsInput {
            mode: "prematch",
            matches: &[match_row("a", "football", 1)],
            unmapped_before: &empty,
            unmapped_now: &empty,
            attributed_before: &empty,
            attributed_now: &empty,
            scan_started_at: now,
            mapping_policy: MappingPolicy::default(),
        });
        state.save(&paths).unwrap();
        let restored = DiagnosticsState::load(&paths);
        assert_eq!(
            restored.coverage_budget_value(),
            state.coverage_budget_value()
        );
        assert_eq!(
            restored.opportunity_metrics_value(),
            state.opportunity_metrics_value()
        );
        let saved = fs::read_to_string(&paths.opportunity_metrics).unwrap();
        assert!(!saved.contains("\"boards\":["));
        assert!(!saved.contains("\"matches\""));
        assert_eq!(
            fs::read_dir(directory.path().join("cache"))
                .unwrap()
                .count(),
            2
        );
    }

    #[test]
    fn feed_diagnostic_histories_and_trend_are_bounded() {
        let now = parse_timestamp("2026-11-08T12:00:00").unwrap();
        let matches = vec![match_row("a", "football", 1)];
        let empty = MarketCounters::new();
        let mut state = DiagnosticsState::default();
        for index in 0..35 {
            state.evaluate_feed_diagnostics(FeedDiagnosticsInput {
                mode: "prematch",
                matches: &matches,
                unmapped_before: &empty,
                unmapped_now: &empty,
                attributed_before: &empty,
                attributed_now: &empty,
                scan_started_at: now + index as f64,
                mapping_policy: MappingPolicy::default(),
            });
        }
        assert_eq!(state.coverage_history["prematch"].len(), HISTORY_SCANS);
        assert_eq!(
            state.cardinality_history["prematch"].len(),
            CARDINALITY_HISTORY_SCANS
        );
        assert_eq!(state.coverage_trend["prematch"].len(), COVERAGE_TREND_MAX);
        assert_eq!(
            state.coverage_trend["prematch"][0]["scan_time"],
            "2026-11-08T12:00:05"
        );
    }

    #[test]
    fn malformed_state_is_ignored_and_history_is_bounded_on_restore() {
        let mut state = DiagnosticsState::default();
        state.load_coverage_budget_value(&json!({
            "last": [],
            "history": {
                "prematch": (0..30).map(|value| json!({
                    "a|football|market": value,
                    "bad_float": 1.5,
                    "bad_bool": true,
                })).collect::<Vec<_>>(),
            },
            "streaks": {"prematch": {"stale_data": 2, "bad": 1.5}},
            "cardinality_history": {"prematch": [{
                "a|football": {"events": true, "markets": 1.5, "custom": 7},
            }]},
        }));
        assert_eq!(state.coverage_history["prematch"].len(), 20);
        assert_eq!(
            state.coverage_history["prematch"][0]["a|football|market"],
            10
        );
        assert_eq!(state.coverage_history["prematch"][0].len(), 2);
        assert_eq!(state.coverage_history["prematch"][0]["bad_bool"], 1);
        assert_eq!(state.zero_result_streaks["prematch"].len(), 1);
        assert_eq!(
            state.cardinality_history["prematch"][0]["a|football"],
            IndexMap::from([("events".to_owned(), 1), ("custom".to_owned(), 7),])
        );
        assert!(state.coverage_budget["prematch"]
            .as_object()
            .unwrap()
            .is_empty());

        state.load_opportunity_metrics_value(&json!({
            "last": {"prematch": {"boards": 3}, "bad": []},
            "lifetimes": {"prematch": {"good": {"first_crossed_at": "x"}, "bad": []}},
            "history": [json!({"boards": 1}), null],
        }));
        assert_eq!(state.opportunity_by_mode.len(), 1);
        assert_eq!(state.crossing_lifetimes["prematch"].len(), 1);
        assert_eq!(state.opportunity_history, vec![json!({"boards": 1})]);
    }

    #[test]
    fn capability_admissibility_has_no_hardcoded_books_or_markets() {
        let capabilities: Capabilities = serde_json::from_value(json!({
            "schema": 1,
            "thresholds": {
                "kickoff_window_minutes": 120,
                "verified_kickoff_minutes": 15,
                "team_match_min_percent": 70,
                "group_min_confidence_percent": 80,
                "alias_window_minutes": 5,
                "similarity_floor": 0.9,
                "min_profit_percent": 0.5,
                "dust_profit_percent": 0.2,
                "max_surebet_profit_percent": 20.0,
                "max_two_source_profit_percent": 10.0,
                "expiry_buffer_minutes": 15,
                "prematch_expiry_buffer_minutes": 2,
                "odds_ttl_seconds": 600,
                "live_odds_ttl_seconds": 60,
                "stale_unchanged_scans": 3,
                "auto_learn_mappings": false,
                "min_learn_matches": 50,
                "default_investment": 100.0,
                "price_guard_threshold": 0.1,
            },
            "books": {"arbitrary-book": {"rank": 0, "price_source": "source"}},
            "sports": {
                "football": {
                    "label": "Football", "aliases": ["soccer"],
                    "families": ["custom_market"], "settlement": "full_time",
                },
            },
            "markets": {"custom_market": {"family": "fixed", "labels": ["yes", "no"]}},
        }))
        .unwrap();
        let admissibility = CapabilityMarkets::new(&capabilities);
        assert!(admissibility.admits("prematch", "arbitrary-book", "soccer", "custom_market"));
        assert!(!admissibility.admits("prematch", "arbitrary-book", "football", "other"));
        let enabled = BTreeSet::from(["other".to_owned()]);
        assert!(!admissibility.with_enabled(&enabled).admits(
            "prematch",
            "arbitrary-book",
            "football",
            "custom_market"
        ));
    }

    struct FakeGate {
        pair: GateVerdict,
        group: GateVerdict,
    }

    impl PairingGate for FakeGate {
        fn evaluate_pair(&self, _left: &Match, _right: &Match) -> GateVerdict {
            self.pair.clone()
        }

        fn evaluate(&self, _match_row: &Match, _group: &MatchGroup) -> GateVerdict {
            self.group.clone()
        }
    }

    impl PairingRebuilder for FakeGate {
        fn rebuild(&self, matches: &[Match]) -> Vec<MatchGroup> {
            if matches.len() < 2 {
                return Vec::new();
            }
            vec![MatchGroup {
                canonical_home: matches[0].home_team.clone(),
                canonical_away: matches[0].away_team.clone(),
                sport: matches[0].sport.clone(),
                league: matches[0].league_normalized.clone(),
                kickoff: matches[0].kickoff.clone(),
                matches: matches[..2].to_vec(),
                status: "suggested".to_owned(),
                evidence: Vec::new(),
            }]
        }

        fn confidence(&self, _match_row: &Match, _group: &MatchGroup) -> f64 {
            0.95
        }
    }

    #[test]
    fn miss_classification_preserves_gate_decision_order() {
        let left = match_row("c", "football", 0);
        let right = match_row("b", "football", 0);
        let group = MatchGroup {
            canonical_home: "home".to_owned(),
            canonical_away: "away".to_owned(),
            sport: "football".to_owned(),
            league: String::new(),
            kickoff: None,
            matches: vec![match_row("a", "football", 0), right.clone()],
            status: "verified".to_owned(),
            evidence: Vec::new(),
        };
        let gate = FakeGate {
            pair: GateVerdict::suggested(vec![
                "team_unresolved:null".to_owned(),
                "league_mismatch:x".to_owned(),
            ]),
            group: GateVerdict::verified(),
        };
        assert_eq!(
            classify_miss(&left, &right, &group, &gate, 0.9, 0.8).0,
            "pair_refused:league_mismatch,team_unresolved"
        );
        let gate = FakeGate {
            pair: GateVerdict::verified(),
            group: GateVerdict::verified(),
        };
        assert_eq!(
            classify_miss(&left, &right, &group, &gate, 0.5, 0.8).0,
            "pruned_by_confidence"
        );
        assert_eq!(
            classify_miss(&left, &right, &group, &gate, 0.9, 0.8).0,
            "would_verify_now"
        );
    }

    #[test]
    fn pairing_explain_classifies_every_miss_without_authorizing_a_merge() {
        let a = cached_match("a", "1");
        let b = cached_match("b", "2");
        let c = cached_match("c", "3");
        let cache = json!({
            "scan_time": "2026-11-07T18:00:00",
            "matches": [a, b, c],
            "match_groups": [cached_group(1, &[cached_match("a", "1"), cached_match("b", "2")])],
        });
        let gate = FakeGate {
            pair: GateVerdict::verified(),
            group: GateVerdict::verified(),
        };
        let report = explain(&cache, &gate, 0.8).unwrap();
        assert_eq!(report["strict_misses"], 1);
        assert_eq!(report["explained"], 1);
        assert_eq!(report["classes"], json!({"would_verify_now": 1}));
        assert_eq!(report["rows"][0]["group_books"], json!(["a", "b"]));
        assert_eq!(report["rows"][0]["group_anchor"], "Alpha - Beta");
        assert!(report["note"]
            .as_str()
            .unwrap()
            .contains("not permission to merge"));
    }
}
