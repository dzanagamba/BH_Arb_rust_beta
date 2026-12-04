//! Skin, stale-price, feed-integrity and price guards.
//!
//! This is a port of BH_Arb's post-grouping safety layer. The guards can remove
//! a price source or refuse a price; they never make an event-identity decision.
//! All feed state is supplied by the caller so the pipeline can persist it in
//! the same JSON shapes as the Python service.

use crate::capabilities::Capabilities;
use crate::models::{Market, Match, MatchGroup, Surebet};
use crate::time::{datetime_utc, parse_timestamp, py_round};
use indexmap::IndexMap;
use rustc_hash::{FxHashMap, FxHashSet};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::time::Instant;

pub const MIN_SHARED_OUTCOMES: usize = 200;
pub const TWIN_RATE: f64 = 0.99;
pub const SUSPICIOUS_RATE: f64 = 0.95;

pub const STALE_PRICE_UNCHANGED_SCANS: usize = 3;
pub const STALE_PRICE_MAX_ROWS: usize = 50_000;
pub const STALE_PRICE_RETENTION_SECONDS: i64 = 7 * 24 * 3600;
pub const PRICE_EPSILON: f64 = 1e-9;
pub const REASON_SOURCE_TIMESTAMP: &str = "source_timestamp_stale";
pub const REASON_FROZEN: &str = "frozen_while_peers_moved";
pub const REASON_LABEL: &str = "price frozen";

pub const FEED_INTEGRITY_RECOVERY_SCANS: i64 = 3;
pub const FEED_INTEGRITY_HISTORY: usize = 20;
pub const FEED_INTEGRITY_MISSING_DEGRADED_RATE: f64 = 0.35;
pub const FEED_INTEGRITY_OUTLIER_DEGRADED_RATE: f64 = 0.10;
pub const FEED_INTEGRITY_OUTLIER_QUARANTINE_RATE: f64 = 0.25;
pub const NOT_OBSERVED: &str = "not_observed";
pub const PRICE_GUARD_THRESHOLD: f64 = 0.10;

/// Runtime overrides written by [`apply_measured_twins`]. A measured override
/// takes precedence over the source declared in engine capabilities.
pub type MeasuredTwins = BTreeMap<String, String>;

/// Resolve bookmakers through capabilities plus the caller's measured twins.
#[derive(Debug, Clone, Copy)]
pub struct GuardSources<'a> {
    pub capabilities: &'a Capabilities,
    pub measured_twins: &'a MeasuredTwins,
}

impl<'a> GuardSources<'a> {
    pub fn new(capabilities: &'a Capabilities, measured_twins: &'a MeasuredTwins) -> Self {
        Self {
            capabilities,
            measured_twins,
        }
    }

    pub fn price_source(&self, bookmaker: &str) -> String {
        self.measured_twins
            .get(bookmaker)
            .cloned()
            .unwrap_or_else(|| self.capabilities.price_source(bookmaker))
    }
}

fn iso_naive(epoch: f64) -> String {
    crate::time::format_naive_iso(epoch)
}

fn elapsed_ms(started: Instant) -> f64 {
    started.elapsed().as_secs_f64() * 1000.0
}

fn python_datetime_text(epoch: f64) -> String {
    let datetime = datetime_utc(epoch);
    let mut text = datetime.format("%Y-%m-%d %H:%M:%S").to_string();
    let micros = datetime.timestamp_subsec_micros();
    if micros != 0 {
        text.push_str(&format!(".{micros:06}"));
    }
    text
}

fn json_number(value: &Value) -> Option<f64> {
    match value {
        Value::Number(number) => number.as_f64(),
        Value::Bool(boolean) => Some(if *boolean { 1.0 } else { 0.0 }),
        _ => None,
    }
}

fn json_integer(value: Option<&Value>) -> i64 {
    match value {
        Some(Value::Number(number)) => number
            .as_i64()
            .or_else(|| number.as_u64().map(|value| value as i64))
            .or_else(|| number.as_f64().map(|value| value.trunc() as i64))
            .unwrap_or(0),
        Some(Value::String(text)) => text.parse::<i64>().unwrap_or(0),
        Some(Value::Bool(boolean)) => i64::from(*boolean),
        _ => 0,
    }
}

fn json_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64().is_none_or(|number| number != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

fn string_list(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

fn append_history(history: &mut Vec<Value>, row: Value) {
    history.push(row);
    if history.len() > FEED_INTEGRITY_HISTORY {
        history.drain(..history.len() - FEED_INTEGRITY_HISTORY);
    }
}

// ---------------------------------------------------------------------------
// Measured price-source twins
// ---------------------------------------------------------------------------

type SkinMarketKey = (String, String, String);
type SkinOdds = IndexMap<String, f64>;

/// Measure one row per book pair on shared event/market/settlement/period and
/// outcome labels. The first market for a key wins, as in the Python port.
pub fn measure_price_agreement(groups: &[MatchGroup], min_shared: usize) -> Value {
    let mut counts: BTreeMap<(String, String), (usize, usize)> = BTreeMap::new();

    for group in groups {
        let mut prepared: Vec<(String, IndexMap<SkinMarketKey, SkinOdds>)> = Vec::new();
        for listing in &group.matches {
            let mut markets: IndexMap<SkinMarketKey, SkinOdds> = IndexMap::new();
            for market in &listing.markets {
                let key = (
                    market.market_type.clone(),
                    market.settlement.clone(),
                    market.period.clone(),
                );
                markets.entry(key).or_insert_with(|| {
                    let mut odds = SkinOdds::new();
                    for odd in &market.odds {
                        odds.insert(odd.label.clone(), odd.value);
                    }
                    odds
                });
            }
            prepared.push((listing.bookmaker.clone(), markets));
        }

        for left_index in 0..prepared.len() {
            for right_index in (left_index + 1)..prepared.len() {
                let (left_book, left_markets) = &prepared[left_index];
                let (right_book, right_markets) = &prepared[right_index];
                let pair = if left_book <= right_book {
                    (left_book.clone(), right_book.clone())
                } else {
                    (right_book.clone(), left_book.clone())
                };
                for (market_key, left_odds) in left_markets {
                    let Some(right_odds) = right_markets.get(market_key) else {
                        continue;
                    };
                    for (label, left_value) in left_odds {
                        let Some(right_value) = right_odds.get(label) else {
                            continue;
                        };
                        let entry = counts.entry(pair.clone()).or_insert((0, 0));
                        entry.0 += 1;
                        if (left_value - right_value).abs() <= 0.001 {
                            entry.1 += 1;
                        }
                    }
                }
            }
        }
    }

    let mut matrix = Map::new();
    for ((left, right), (shared, identical)) in counts {
        let rate = if shared == 0 {
            None
        } else {
            Some(identical as f64 / shared as f64)
        };
        let classification = if shared < min_shared {
            "insufficient_data"
        } else if rate.is_some_and(|rate| rate >= TWIN_RATE) {
            "twin"
        } else if rate.is_some_and(|rate| rate >= SUSPICIOUS_RATE) {
            "suspicious"
        } else {
            "independent"
        };
        matrix.insert(
            format!("{left}|{right}"),
            json!({
                "left": left,
                "right": right,
                "shared_outcomes": shared,
                "identical_outcomes": identical,
                "identical_rate": rate.map(|rate| py_round(rate, 4)),
                "min_shared": min_shared,
                "classification": classification,
            }),
        );
    }
    Value::Object(matrix)
}

/// Register measured twins in a caller-owned override map. Books absent from
/// the map are independent unless the caller uses
/// [`apply_measured_twins_with_capabilities`] to account for declared feeds.
pub fn apply_measured_twins(
    matrix: &Value,
    measured_twins: &mut MeasuredTwins,
) -> Vec<(String, String)> {
    apply_measured_twins_inner(matrix, None, measured_twins)
}

/// Capability-aware registration used for exact Python parity: an existing
/// declaration or earlier measured override keeps the pair at one source.
pub fn apply_measured_twins_with_capabilities(
    matrix: &Value,
    capabilities: &Capabilities,
    measured_twins: &mut MeasuredTwins,
) -> Vec<(String, String)> {
    apply_measured_twins_inner(matrix, Some(capabilities), measured_twins)
}

fn apply_measured_twins_inner(
    matrix: &Value,
    capabilities: Option<&Capabilities>,
    measured_twins: &mut MeasuredTwins,
) -> Vec<(String, String)> {
    let mut registered = Vec::new();
    let Some(rows) = matrix.as_object() else {
        return registered;
    };
    for row in rows.values() {
        let Some(row) = row.as_object() else {
            continue;
        };
        if row.get("classification").and_then(Value::as_str) != Some("twin") {
            continue;
        }
        let (Some(left), Some(right)) = (
            row.get("left").and_then(Value::as_str),
            row.get("right").and_then(Value::as_str),
        ) else {
            continue;
        };
        let left_source = measured_twins.get(left).cloned().unwrap_or_else(|| {
            capabilities.map_or_else(|| left.to_owned(), |caps| caps.price_source(left))
        });
        let right_source = measured_twins.get(right).cloned().unwrap_or_else(|| {
            capabilities.map_or_else(|| right.to_owned(), |caps| caps.price_source(right))
        });
        if left_source == right_source {
            continue;
        }
        let mut names = [left.to_owned(), right.to_owned()];
        names.sort();
        let source = format!("twin:{}|{}", names[0], names[1]);
        measured_twins.insert(left.to_owned(), source.clone());
        measured_twins.insert(right.to_owned(), source);
        registered.push((left.to_owned(), right.to_owned()));
    }
    registered
}

pub fn skin_summary(matrix: &Value) -> Value {
    let mut counts = IndexMap::new();
    counts.insert("twin".to_owned(), 0usize);
    counts.insert("suspicious".to_owned(), 0usize);
    counts.insert("independent".to_owned(), 0usize);
    counts.insert("insufficient_data".to_owned(), 0usize);
    if let Some(rows) = matrix.as_object() {
        for row in rows.values() {
            let Some(classification) = row.get("classification").and_then(Value::as_str) else {
                continue;
            };
            if let Some(count) = counts.get_mut(classification) {
                *count += 1;
            }
        }
    }
    Value::Object(
        counts
            .into_iter()
            .map(|(key, value)| (key, json!(value)))
            .collect(),
    )
}

/// Warn when a capability-declared twin measures as independent or suspicious.
/// Insufficient data is deliberately not a disagreement.
pub fn declared_twin_warnings(matrix: &Value, capabilities: &Capabilities) -> Vec<Value> {
    let mut by_source: IndexMap<String, Vec<String>> = IndexMap::new();
    for (book, capability) in &capabilities.books {
        by_source
            .entry(capability.price_source.clone())
            .or_default()
            .push(book.clone());
    }

    let mut warnings = Vec::new();
    for (source, mut books) in by_source {
        if books.len() < 2 {
            continue;
        }
        books.sort();
        for left_index in 0..books.len() {
            for right_index in (left_index + 1)..books.len() {
                let left = &books[left_index];
                let right = &books[right_index];
                let row = matrix
                    .get(format!("{left}|{right}"))
                    .or_else(|| matrix.get(format!("{right}|{left}")));
                let Some(row) = row.and_then(Value::as_object) else {
                    continue;
                };
                let measured = row.get("classification").and_then(Value::as_str);
                if !matches!(measured, Some("independent" | "suspicious")) {
                    continue;
                }
                warnings.push(json!({
                    "declared_source": source,
                    "left": left,
                    "right": right,
                    "measured": measured,
                    "shared_outcomes": row
                        .get("shared_outcomes")
                        .and_then(Value::as_u64)
                        .unwrap_or(0)
                        .to_string(),
                }));
            }
        }
    }
    warnings
}

// ---------------------------------------------------------------------------
// Frozen-price observations
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StalePriceResult {
    pub store: Value,
    pub evidence: Vec<Value>,
    pub by_book: BTreeMap<String, usize>,
    pub checked_at: String,
}

/// Where one frozen-price pass spends its time, and how much work it does.
///
/// Run metadata only: no verdict reads it and it is never serialised as part
/// of the result.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct StaleProfile {
    /// Reading the previous store: board → source → price.
    pub previous_ms: f64,
    /// Walking every group, market and outcome into observations.
    pub observe_ms: f64,
    /// Which peers moved on a shared board.
    pub moved_ms: f64,
    /// Verdicts, stale marks, evidence and the next store's rows.
    pub apply_ms: f64,
    /// Retention/cap pruning of the merged store.
    pub prune_ms: f64,
    pub observations: u64,
    /// Store rows built this scan: rows the cap drops are never built.
    pub rows_written: u64,
    pub evidence: u64,
    pub previous_rows: u64,
}

impl StaleProfile {
    pub fn to_value(&self) -> Value {
        json!({
            "previous": self.previous_ms,
            "observe": self.observe_ms,
            "moved": self.moved_ms,
            "apply": self.apply_ms,
            "prune": self.prune_ms,
            "observations": self.observations,
            "rows_written": self.rows_written,
            "evidence": self.evidence,
            "previous_rows": self.previous_rows,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StalePricePolicy {
    pub unchanged_scans: usize,
    pub max_rows: usize,
    pub retention_seconds: i64,
}

impl Default for StalePricePolicy {
    fn default() -> Self {
        Self {
            unchanged_scans: STALE_PRICE_UNCHANGED_SCANS,
            max_rows: STALE_PRICE_MAX_ROWS,
            retention_seconds: STALE_PRICE_RETENTION_SECONDS,
        }
    }
}

impl StalePricePolicy {
    pub fn from_capabilities(capabilities: &Capabilities) -> Self {
        Self {
            unchanged_scans: capabilities.thresholds.stale_unchanged_scans,
            ..Self::default()
        }
    }
}

#[derive(Debug)]
struct StaleObservation {
    group_index: usize,
    match_index: usize,
    market_index: usize,
    odd_index: usize,
    board: String,
    bookmaker: String,
    price_source: String,
    event: String,
    match_name: String,
    market_type: String,
    settlement: String,
    period: String,
    label: String,
    price: f64,
    source_updated_at: Option<f64>,
    fetched_at: Option<f64>,
}

fn event_identity(group: &MatchGroup) -> String {
    let ids: BTreeSet<&str> = group
        .matches
        .iter()
        .map(|listing| listing.betradar_id.as_str())
        .filter(|id| !id.is_empty())
        .collect();
    if let Some(first) = ids.first() {
        return format!("betradar:{first}");
    }
    let kickoff = group
        .kickoff
        .as_deref()
        .and_then(parse_timestamp)
        .map(|epoch| datetime_utc(epoch).format("%Y-%m-%dT%H:%M").to_string())
        .unwrap_or_default();
    [
        group.sport.as_str(),
        group.canonical_home.as_str(),
        group.canonical_away.as_str(),
        group.league.as_str(),
        kickoff.as_str(),
    ]
    .join("|")
}

fn board_key(event: &str, market: &str, settlement: &str, period: &str, label: &str) -> String {
    [event, market, settlement, period, label].join("|")
}

fn non_empty(value: Option<&String>) -> Option<&str> {
    value.map(String::as_str).filter(|value| !value.is_empty())
}

fn mark_stale(market: &mut Market, odd_index: usize, reasons: &[String]) {
    let odd = &mut market.odds[odd_index];
    odd.stale_price = true;
    odd.stale_reason = reasons.join(",");
    market.stale_price = true;
    let mut combined: Vec<String> = market
        .stale_reason
        .split(',')
        .filter(|reason| !reason.is_empty())
        .map(str::to_owned)
        .collect();
    for reason in reasons {
        if !combined.contains(reason) {
            combined.push(reason.clone());
        }
    }
    market.stale_reason = combined.join(",");
}

/// Update the bounded observation store and mark every refused outcome and its
/// containing market. Existing stale marks are never cleared by a later fresh
/// observation; the caller starts each scan with newly parsed rows.
pub fn evaluate_stale_prices(
    groups: &mut [MatchGroup],
    previous_store: &Value,
    mode: &str,
    now_epoch: f64,
    ttl_sec: i64,
    sources: GuardSources<'_>,
) -> StalePriceResult {
    evaluate_stale_prices_with_policy(
        groups,
        previous_store,
        mode,
        now_epoch,
        ttl_sec,
        StalePricePolicy::default(),
        sources,
    )
}

/// The Python function's test/config seams for the unchanged-scan threshold,
/// store cap and retention window.
pub fn evaluate_stale_prices_with_policy(
    groups: &mut [MatchGroup],
    previous_store: &Value,
    mode: &str,
    now_epoch: f64,
    ttl_sec: i64,
    policy: StalePricePolicy,
    sources: GuardSources<'_>,
) -> StalePriceResult {
    evaluate_stale_prices_with_policy_profiled(
        groups,
        previous_store,
        mode,
        now_epoch,
        ttl_sec,
        policy,
        sources,
    )
    .0
}

/// [`evaluate_stale_prices_with_policy`] plus where it spent its time.
pub fn evaluate_stale_prices_with_policy_profiled(
    groups: &mut [MatchGroup],
    previous_store: &Value,
    mode: &str,
    now_epoch: f64,
    ttl_sec: i64,
    policy: StalePricePolicy,
    sources: GuardSources<'_>,
) -> (StalePriceResult, StaleProfile) {
    evaluate_stale_prices_with_policy_owned(
        groups,
        previous_store.as_object().cloned().unwrap_or_default(),
        mode,
        now_epoch,
        ttl_sec,
        policy,
        sources,
    )
}

/// The pass with the previous store handed over instead of borrowed: the next
/// store starts as the previous rows themselves, so a full scan moves 50,000
/// row objects instead of deep-copying them.
pub fn evaluate_stale_prices_with_policy_owned(
    groups: &mut [MatchGroup],
    previous_store: Map<String, Value>,
    mode: &str,
    now_epoch: f64,
    ttl_sec: i64,
    policy: StalePricePolicy,
    sources: GuardSources<'_>,
) -> (StalePriceResult, StaleProfile) {
    let mut profile = StaleProfile::default();
    let started = Instant::now();
    let threshold = policy.unchanged_scans.max(1);
    let reference = iso_naive(now_epoch);
    // Only four previous fields are ever read back.  Keeping them in a small
    // view leaves the row values free to move into the next store untouched.
    let mut previous: FxHashMap<String, Option<PreviousRow>> = FxHashMap::default();
    for (key, value) in &previous_store {
        let view = value.as_object().map(|row| PreviousRow {
            last_price: row.get("last_price").and_then(json_number),
            unchanged_scans: json_integer(row.get("unchanged_scans")),
            unchanged_since: row
                .get("unchanged_since")
                .and_then(Value::as_str)
                .filter(|value| !value.is_empty())
                .map(str::to_owned),
            last_changed_at: row
                .get("last_changed_at")
                .and_then(Value::as_str)
                .filter(|value| !value.is_empty())
                .map(str::to_owned),
        });
        previous.insert(key.clone(), view);
    }
    let mut previous_board: FxHashMap<String, FxHashMap<String, f64>> = FxHashMap::default();
    profile.previous_rows = previous.len() as u64;
    for row in previous_store.values() {
        let Some(row) = row.as_object() else {
            continue;
        };
        let Some(board) = row.get("board").and_then(Value::as_str) else {
            continue;
        };
        let source = row
            .get("price_source")
            .and_then(Value::as_str)
            .filter(|source| !source.is_empty())
            .or_else(|| row.get("bookmaker").and_then(Value::as_str));
        let Some(source) = source else {
            continue;
        };
        let Some(price) = row.get("last_price").and_then(json_number) else {
            continue;
        };
        previous_board
            .entry(board.to_owned())
            .or_default()
            .insert(source.to_owned(), price);
    }
    profile.previous_ms = elapsed_ms(started);

    let started = Instant::now();
    let mut observations = Vec::new();
    let mut current_board: BTreeMap<String, BTreeMap<String, f64>> = BTreeMap::new();
    for (group_index, group) in groups.iter().enumerate() {
        let event = event_identity(group);
        let match_name = format!("{} - {}", group.canonical_home, group.canonical_away);
        for (match_index, listing) in group.matches.iter().enumerate() {
            // The listing-level timestamps are the same for every outcome, so
            // parse them once per listing instead of once per odd (101k parses
            // became 6k on the measured corpus).  The fallback chain keeps its
            // exact semantics: the first non-empty *string* wins, and only that
            // string is parsed.
            let listing_fetched = listing.fetched_at.as_deref().and_then(parse_timestamp);
            let listing_source_updated =
                non_empty(listing.source_updated_at.as_ref()).and_then(parse_timestamp);
            for (market_index, market) in listing.markets.iter().enumerate() {
                let market_source_updated = match non_empty(market.source_updated_at.as_ref()) {
                    Some(raw) => parse_timestamp(raw),
                    None => listing_source_updated,
                };
                let settlement = if market.settlement.is_empty() {
                    "full_time"
                } else {
                    market.settlement.as_str()
                };
                let period = if market.period.is_empty() {
                    "full_time"
                } else {
                    market.period.as_str()
                };
                for (odd_index, odd) in market.odds.iter().enumerate() {
                    if odd.value <= 1.0 {
                        continue;
                    }
                    let board =
                        board_key(&event, &market.market_type, settlement, period, &odd.label);
                    let source = sources.price_source(&listing.bookmaker);
                    current_board
                        .entry(board.clone())
                        .or_default()
                        .insert(source.clone(), odd.value);
                    observations.push(StaleObservation {
                        group_index,
                        match_index,
                        market_index,
                        odd_index,
                        board,
                        bookmaker: listing.bookmaker.clone(),
                        price_source: source,
                        event: event.clone(),
                        match_name: match_name.clone(),
                        market_type: market.market_type.clone(),
                        settlement: settlement.to_owned(),
                        period: period.to_owned(),
                        label: odd.label.clone(),
                        price: odd.value,
                        source_updated_at: match non_empty(odd.source_updated_at.as_ref()) {
                            Some(raw) => parse_timestamp(raw),
                            None => market_source_updated,
                        },
                        fetched_at: listing_fetched,
                    });
                }
            }
        }
    }
    profile.observations = observations.len() as u64;
    profile.observe_ms = elapsed_ms(started);

    let started = Instant::now();
    let mut moved_sources: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for (board, prices) in &current_board {
        let moved = prices
            .iter()
            .filter_map(|(source, price)| {
                previous_board
                    .get(board)
                    .and_then(|previous| previous.get(source))
                    .filter(|previous| (price - *previous).abs() > PRICE_EPSILON)
                    .map(|_| source.clone())
            })
            .collect();
        moved_sources.insert(board.clone(), moved);
    }
    profile.moved_ms = elapsed_ms(started);

    let started = Instant::now();
    let mut rows: Map<String, Value> = previous_store;
    rows.retain(|_, row| row.is_object());
    let mut observed_keys: FxHashSet<String> = FxHashSet::default();
    // The order a key first appears in this scan, which is the order it takes
    // in the next store when it was not already there.
    let mut first_seen: Vec<String> = Vec::new();
    // The last observation for each key wins the row, as a later insert did.
    let mut latest: FxHashMap<String, usize> = FxHashMap::default();
    // Per observation, aligned by index: the unchanged-scan counters its row
    // carries.  They borrow the previous row's strings or the scan reference,
    // so they cost no allocation until a row is actually written.
    let mut verdicts: Vec<StaleVerdict<'_>> = Vec::with_capacity(observations.len());
    let mut evidence = Vec::new();
    let mut by_book: BTreeMap<String, usize> = BTreeMap::new();

    for (index, observation) in observations.iter().enumerate() {
        let key = format!("{}|{}", observation.bookmaker, observation.board);
        if !observed_keys.contains(&key) {
            first_seen.push(key.clone());
            observed_keys.insert(key.clone());
        }
        latest.insert(key.clone(), index);
        let old = previous.get(&key).and_then(Option::as_ref);
        let price_unchanged = old
            .and_then(|row| row.last_price)
            .is_some_and(|previous| (observation.price - previous).abs() <= PRICE_EPSILON);
        let unchanged = if price_unchanged {
            old.map_or(0, |row| row.unchanged_scans) + 1
        } else {
            0
        };
        let unchanged_since: &str = if price_unchanged {
            old.and_then(|row| row.unchanged_since.as_deref())
                .unwrap_or(&reference)
        } else {
            &reference
        };
        let last_changed_at: &str = if price_unchanged {
            old.and_then(|row| row.last_changed_at.as_deref())
                .unwrap_or(&reference)
        } else {
            &reference
        };
        let source_age = observation.source_updated_at.map(|value| now_epoch - value);
        let source_stale = source_age.is_some_and(|age| age > ttl_sec as f64);
        let peer_moved = moved_sources.get(&observation.board).is_some_and(|moved| {
            moved
                .iter()
                .any(|source| source != &observation.price_source)
        });
        let frozen = unchanged >= threshold as i64 && peer_moved;
        verdicts.push(StaleVerdict {
            unchanged,
            unchanged_since,
            last_changed_at,
        });
        let mut reasons = Vec::new();
        if source_stale {
            reasons.push(REASON_SOURCE_TIMESTAMP.to_owned());
        }
        if frozen {
            reasons.push(REASON_FROZEN.to_owned());
        }

        if reasons.is_empty() {
            continue;
        }
        {
            let market = &mut groups[observation.group_index].matches[observation.match_index]
                .markets[observation.market_index];
            mark_stale(market, observation.odd_index, &reasons);
        }
        *by_book.entry(observation.bookmaker.clone()).or_insert(0) += 1;
        profile.evidence += 1;
        evidence.push(json!({
            "bookmaker": observation.bookmaker,
            "event": observation.event,
            "match": observation.match_name,
            "market": observation.market_type,
            "settlement": observation.settlement,
            "period": observation.period,
            "label": observation.label,
            "price": observation.price,
            "reason": reasons[0],
            "reasons": reasons,
            "reason_label": REASON_LABEL,
            "unchanged_scans": unchanged,
            "unchanged_since": unchanged_since,
            "last_changed_at": last_changed_at,
            "source_updated_at": observation.source_updated_at.map(iso_naive).unwrap_or_default(),
            "fetched_at": observation.fetched_at.map(iso_naive).unwrap_or_default(),
            "source_age_sec": source_age.map(|age| py_round(age, 1)),
            "peer_moved": peer_moved,
            "threshold_scans": threshold,
            "ttl_sec": ttl_sec,
            "mode": mode,
        }));
    }
    profile.apply_ms = elapsed_ms(started);

    let started = Instant::now();
    let new_keys: BTreeSet<&str> = first_seen
        .iter()
        .map(String::as_str)
        .filter(|key| !previous.contains_key(*key))
        .collect();
    let store = merge_stale_store(
        rows,
        &reference,
        now_epoch,
        policy,
        &new_keys,
        &first_seen,
        &latest,
        &observations,
        &verdicts,
        &mut profile,
    );
    profile.prune_ms = elapsed_ms(started);
    (
        StalePriceResult {
            store,
            evidence,
            by_book,
            checked_at: reference,
        },
        profile,
    )
}

/// The four stored fields a later scan reads back.
#[derive(Debug, Clone)]
struct PreviousRow {
    last_price: Option<f64>,
    unchanged_scans: i64,
    unchanged_since: Option<String>,
    last_changed_at: Option<String>,
}

/// What one observation says about its row's unchanged-scan counters.  Both
/// stamps borrow the previous row's string or the scan reference.
#[derive(Debug, Clone, Copy)]
struct StaleVerdict<'a> {
    unchanged: i64,
    unchanged_since: &'a str,
    last_changed_at: &'a str,
}

/// Merge this scan's observations into the previous rows, apply the retention
/// window and the row cap, and materialise the rows that survive.  Rows the cap
/// drops are never built: a real scan observes more rows than the cap keeps.
#[allow(clippy::too_many_arguments)]
fn merge_stale_store(
    previous_rows: Map<String, Value>,
    reference: &str,
    now_epoch: f64,
    policy: StalePricePolicy,
    new_keys: &BTreeSet<&str>,
    first_seen: &[String],
    latest: &FxHashMap<String, usize>,
    observations: &[StaleObservation],
    verdicts: &[StaleVerdict<'_>],
    profile: &mut StaleProfile,
) -> Value {
    // Store order: every previous row in its stored order (an observed key
    // replaces its row in place), then each key seen for the first time.
    let mut slots: Vec<(String, Option<usize>)> =
        Vec::with_capacity(previous_rows.len() + first_seen.len());
    for key in previous_rows.keys() {
        slots.push((key.clone(), latest.get(key).copied()));
    }
    for key in first_seen {
        if !previous_rows.contains_key(key) {
            slots.push((key.clone(), latest.get(key).copied()));
        }
    }
    let cutoff = now_epoch - policy.retention_seconds.max(1) as f64;
    let kept: Vec<(String, Option<usize>)> = slots
        .into_iter()
        .filter(|(key, observed)| {
            if observed.is_some() {
                return true;
            }
            previous_rows
                .get(key)
                .and_then(|row| row.get("last_seen_at"))
                .and_then(Value::as_str)
                .and_then(parse_timestamp)
                .is_some_and(|seen| seen >= cutoff)
        })
        .collect();
    let row_cap = policy.max_rows.max(1);
    let survivors: Vec<bool> = if kept.len() > row_cap {
        let ranks: Vec<u8> = kept
            .iter()
            .map(|(key, observed)| {
                if observed.is_some() {
                    u8::from(!new_keys.contains(key.as_str()))
                } else if new_keys.contains(key.as_str()) {
                    2
                } else {
                    3
                }
            })
            .collect();
        let seen: Vec<&str> = kept
            .iter()
            .map(|(key, observed)| {
                if observed.is_some() {
                    return reference;
                }
                previous_rows
                    .get(key)
                    .and_then(|row| row.get("last_seen_at"))
                    .and_then(Value::as_str)
                    .unwrap_or_default()
            })
            .collect();
        let mut order: Vec<usize> = (0..kept.len()).collect();
        order.sort_by(|left, right| {
            ranks[*left]
                .cmp(&ranks[*right])
                .then_with(|| seen[*right].cmp(seen[*left]))
        });
        let mut flags = vec![false; kept.len()];
        for index in order.into_iter().take(row_cap) {
            flags[index] = true;
        }
        flags
    } else {
        vec![true; kept.len()]
    };

    let mut merged: Map<String, Value> = Map::with_capacity(kept.len());
    let mut previous_rows = previous_rows;
    for ((key, observed), survive) in kept.into_iter().zip(survivors) {
        if !survive {
            continue;
        }
        match observed {
            Some(index) => {
                profile.rows_written += 1;
                merged.insert(
                    key,
                    stale_row(&observations[index], &verdicts[index], reference),
                );
            }
            None => {
                if let Some(row) = previous_rows.swap_remove(&key) {
                    merged.insert(key, row);
                }
            }
        }
    }
    Value::Object(merged)
}

/// One store row for a fresh observation.
fn stale_row(observation: &StaleObservation, verdict: &StaleVerdict<'_>, reference: &str) -> Value {
    json!({
        "bookmaker": observation.bookmaker,
        "price_source": observation.price_source,
        "event": observation.event,
        "match": observation.match_name,
        "market": observation.market_type,
        "settlement": observation.settlement,
        "period": observation.period,
        "label": observation.label,
        "board": observation.board,
        "last_price": observation.price,
        "unchanged_scans": verdict.unchanged,
        "unchanged_since": verdict.unchanged_since,
        "last_changed_at": verdict.last_changed_at,
        "last_seen_at": reference,
        "source_updated_at": observation.source_updated_at.map(iso_naive).unwrap_or_default(),
        "fetched_at": observation.fetched_at.map(iso_naive).unwrap_or_default(),
    })
}

// ---------------------------------------------------------------------------
// Cross-book market consensus and outlier diagnostics
// ---------------------------------------------------------------------------

/// Half-time total lines supported for `first_half_ou` and `second_half_ou`.
pub const HALF_OU_LINES: [&str; 3] = ["0.5", "1.5", "2.5"];

#[derive(Debug, Clone, Copy)]
pub struct CompleteMarketSpec {
    pub labels: &'static [&'static str],
    pub winners: usize,
}

pub fn complete_market_spec(market_type: &str) -> Option<CompleteMarketSpec> {
    let (labels, winners) = match market_type {
        "1x2" => (&["1", "X", "2"][..], 1),
        "double_chance" => (&["1X", "12", "X2"][..], 2),
        "btts" => (&["GG", "NG"][..], 1),
        "over_under_0_5" => (&["Over 0.5", "Under 0.5"][..], 1),
        "over_under_1_5" => (&["Over 1.5", "Under 1.5"][..], 1),
        "over_under_2_5" => (&["Over 2.5", "Under 2.5"][..], 1),
        "over_under_3_5" => (&["Over 3.5", "Under 3.5"][..], 1),
        "over_under_4_5" => (&["Over 4.5", "Under 4.5"][..], 1),
        "over_under_5_5" => (&["Over 5.5", "Under 5.5"][..], 1),
        "first_half_1x2" => (&["1", "X", "2"][..], 1),
        "moneyline" => (&["1", "2"][..], 1),
        "moneyline_3way" => (&["1", "X", "2"][..], 1),
        _ => return None,
    };
    Some(CompleteMarketSpec { labels, winners })
}

fn is_half_ou(market_type: &str) -> bool {
    matches!(market_type, "first_half_ou" | "second_half_ou")
}

/// The line a half-time total market is quoted at, else `""`.
///
/// Mirrors `engine.market_consensus.market_line`: a half-time market is
/// complete only as one exact Over/Under pair of one supported line.
pub fn market_line(market: &Market) -> String {
    if !is_half_ou(&market.market_type) {
        return String::new();
    }
    let labels: BTreeSet<&str> = market.odds.iter().map(|odd| odd.label.as_str()).collect();
    for line in HALF_OU_LINES {
        let over = format!("Over {line}");
        let under = format!("Under {line}");
        if labels.len() == 2 && labels.contains(over.as_str()) && labels.contains(under.as_str()) {
            return line.to_owned();
        }
    }
    String::new()
}

/// The complete label set for this market, including half-time lines.
fn complete_labels(market: &Market) -> Option<(Vec<String>, usize)> {
    if is_half_ou(&market.market_type) {
        let line = market_line(market);
        if line.is_empty() {
            return None;
        }
        return Some((vec![format!("Over {line}"), format!("Under {line}")], 1));
    }
    complete_market_spec(&market.market_type).map(|spec| {
        (
            spec.labels
                .iter()
                .map(|label| (*label).to_owned())
                .collect(),
            spec.winners,
        )
    })
}

fn has_complete_labels(market: &Market, labels: &[String]) -> bool {
    let present: BTreeSet<&str> = market.odds.iter().map(|odd| odd.label.as_str()).collect();
    present.len() == labels.len()
        && labels
            .iter()
            .all(|required| present.contains(required.as_str()))
}

/// De-vig a complete market. Double chance normalises to two, every other
/// admitted complete shape to one. Incomplete and dead sets return `None`.
pub fn devigged(market: &Market) -> Option<IndexMap<String, f64>> {
    let (spec_labels, winners) = complete_labels(market)?;
    let mut odds = IndexMap::new();
    for odd in &market.odds {
        odds.insert(odd.label.clone(), odd.value);
    }
    let labels: BTreeSet<&str> = odds.keys().map(String::as_str).collect();
    if labels.len() != spec_labels.len()
        || !spec_labels
            .iter()
            .all(|required| labels.contains(required.as_str()))
        || odds.values().any(|value| *value < 1.01)
    {
        return None;
    }
    let total: f64 = odds.values().map(|value| 1.0 / value).sum();
    Some(
        odds.into_iter()
            .map(|(label, value)| (label, (1.0 / value) / total * winners as f64))
            .collect(),
    )
}

fn median(values: &mut [f64]) -> f64 {
    values.sort_by(f64::total_cmp);
    let middle = values.len() / 2;
    if values.len() % 2 == 0 {
        (values[middle - 1] + values[middle]) / 2.0
    } else {
        values[middle]
    }
}

fn upper_median(values: &mut [f64]) -> f64 {
    values.sort_by(f64::total_cmp);
    values[values.len() / 2]
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConsensusResult {
    pub status: String,
    pub market_type: String,
    pub compared_books: usize,
    pub gaps: Vec<Value>,
    pub evidence: String,
}

/// Compare one candidate mapping with complete mappings of the same market
/// from at least two other books. This is evidence for mapping review, not a
/// certainty-gate vote.
pub fn compare_market_consensus(
    candidate: &Market,
    others: &[Market],
    threshold: f64,
    min_other_books: usize,
) -> ConsensusResult {
    let Some(candidate_probs) = devigged(candidate) else {
        return ConsensusResult {
            status: "insufficient_evidence".to_owned(),
            market_type: candidate.market_type.clone(),
            compared_books: 0,
            gaps: Vec::new(),
            evidence: "candidate set incomplete".to_owned(),
        };
    };
    let candidate_labels: BTreeSet<&str> = candidate_probs.keys().map(String::as_str).collect();
    let mut reference: Vec<IndexMap<String, f64>> = Vec::new();
    for market in others {
        if market.market_type != candidate.market_type {
            continue;
        }
        let Some(probs) = devigged(market) else {
            continue;
        };
        let labels: BTreeSet<&str> = probs.keys().map(String::as_str).collect();
        if labels == candidate_labels {
            reference.push(probs);
        }
    }
    if reference.len() < min_other_books {
        return ConsensusResult {
            status: "insufficient_evidence".to_owned(),
            market_type: candidate.market_type.clone(),
            compared_books: reference.len(),
            gaps: Vec::new(),
            evidence: format!(
                "needs {min_other_books} other books, has {}",
                reference.len()
            ),
        };
    }

    let mut gaps = Vec::new();
    for (label, probability) in candidate_probs {
        let mut values: Vec<f64> = reference
            .iter()
            .filter_map(|probs| probs.get(&label).copied())
            .collect();
        let median_others = median(&mut values);
        let gap = probability - median_others;
        if gap.abs() > threshold {
            gaps.push(json!({
                "label": label,
                "prob": py_round(probability, 4),
                "median_others": py_round(median_others, 4),
                "gap": py_round(gap, 4),
            }));
        }
    }
    let (status, evidence) = if gaps.is_empty() {
        (
            "accepted",
            format!(
                "all outcomes within {threshold} of {} books",
                reference.len()
            ),
        )
    } else {
        (
            "outlier",
            format!("{} outcome(s) outside {threshold}", gaps.len()),
        )
    };
    ConsensusResult {
        status: status.to_owned(),
        market_type: candidate.market_type.clone(),
        compared_books: reference.len(),
        gaps,
        evidence: evidence.to_owned(),
    }
}

type ConsensusMarketKey = (String, String, String);
type OutlierMarketKey = (String, String, String, String);

/// Return outlier rows and the number of group/market comparisons. A comparison
/// needs three distinct price sources; books sharing a feed vote once.
pub fn find_outliers(
    groups: &[MatchGroup],
    threshold: f64,
    sources: GuardSources<'_>,
) -> (Vec<Value>, usize) {
    let mut outliers = Vec::new();
    let mut compared = 0usize;
    for group in groups {
        let mut names: IndexMap<String, Vec<String>> = IndexMap::new();
        for listing in &group.matches {
            let source = sources.price_source(&listing.bookmaker);
            let books = names.entry(source).or_default();
            if !books.contains(&listing.bookmaker) {
                books.push(listing.bookmaker.clone());
            }
        }

        let mut by_market: IndexMap<OutlierMarketKey, IndexMap<String, IndexMap<String, f64>>> =
            IndexMap::new();
        for listing in &group.matches {
            for market in &listing.markets {
                let Some(probs) = devigged(market) else {
                    continue;
                };
                // A half-time total is one market per line, so the line is
                // part of the identity; `""` for every other type.
                let key = (
                    market.market_type.clone(),
                    market.settlement.clone(),
                    market.period.clone(),
                    market_line(market),
                );
                by_market
                    .entry(key)
                    .or_default()
                    .entry(sources.price_source(&listing.bookmaker))
                    .or_insert(probs);
            }
        }

        for ((market_type, settlement, period, _line), per_source) in by_market {
            if per_source.len() < 3 {
                continue;
            }
            compared += 1;
            for (source, probs) in &per_source {
                for (label, probability) in probs {
                    let mut others: Vec<f64> = per_source
                        .iter()
                        .filter(|(other_source, _)| *other_source != source)
                        .filter_map(|(_, other)| other.get(label).copied())
                        .collect();
                    if others.len() < 2 {
                        continue;
                    }
                    let median_others = median(&mut others);
                    let gap = *probability - median_others;
                    if gap.abs() > threshold {
                        outliers.push(json!({
                            "match": format!("{} - {}", group.canonical_home, group.canonical_away),
                            "league": group.league,
                            "market": market_type,
                            "settlement": settlement,
                            "period": period,
                            "bookmaker": names.get(source).cloned().unwrap_or_default().join("+"),
                            "label": label,
                            "prob": py_round(*probability, 3),
                            "median_others": py_round(median_others, 3),
                            "gap": py_round(gap, 3),
                        }));
                    }
                }
            }
        }
    }
    (outliers, compared)
}

fn own_margin_violations<'a>(matches: impl IntoIterator<Item = &'a Match>) -> (usize, usize) {
    let mut violations = 0usize;
    let mut complete = 0usize;
    for listing in matches {
        for market in &listing.markets {
            let Some((spec_labels, _winners)) = complete_labels(market) else {
                continue;
            };
            let mut odds: IndexMap<String, f64> = IndexMap::new();
            for odd in &market.odds {
                if odd.value > 1.01 {
                    odds.insert(odd.label.clone(), odd.value);
                }
            }
            let labels: BTreeSet<&str> = odds.keys().map(String::as_str).collect();
            if labels.len() != spec_labels.len()
                || !spec_labels
                    .iter()
                    .all(|required| labels.contains(required.as_str()))
            {
                continue;
            }
            complete += 1;
            if odds.values().map(|value| 1.0 / value).sum::<f64>() < 1.0 {
                violations += 1;
            }
        }
    }
    (violations, complete)
}

fn missing_and_expected(
    groups: &[MatchGroup],
    sources: GuardSources<'_>,
) -> (BTreeMap<String, usize>, BTreeMap<String, usize>) {
    let mut missing = BTreeMap::new();
    let mut expected = BTreeMap::new();
    for group in groups {
        let mut sources_by_type: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        let mut book_types: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for listing in &group.matches {
            let source = sources.price_source(&listing.bookmaker);
            for market in &listing.markets {
                sources_by_type
                    .entry(market.market_type.clone())
                    .or_default()
                    .insert(source.clone());
                book_types
                    .entry(listing.bookmaker.clone())
                    .or_default()
                    .insert(market.market_type.clone());
            }
        }
        let expected_types: BTreeSet<String> = sources_by_type
            .into_iter()
            .filter(|(_, sources)| sources.len() >= 2)
            .map(|(market_type, _)| market_type)
            .collect();
        for listing in &group.matches {
            let book = &listing.bookmaker;
            *expected.entry(book.clone()).or_insert(0) += expected_types.len();
            let present = book_types.get(book);
            *missing.entry(book.clone()).or_insert(0) += expected_types
                .iter()
                .filter(|market_type| !present.is_some_and(|types| types.contains(*market_type)))
                .count();
        }
    }
    (missing, expected)
}

fn comparable_market_counts(
    groups: &[MatchGroup],
    sources: GuardSources<'_>,
) -> BTreeMap<String, usize> {
    let mut comparable = BTreeMap::new();
    for group in groups {
        let mut sources_by_type: BTreeMap<(String, String), BTreeSet<String>> = BTreeMap::new();
        let mut complete_by_book: BTreeMap<String, BTreeSet<(String, String)>> = BTreeMap::new();
        for listing in &group.matches {
            for market in &listing.markets {
                let Some((spec_labels, _winners)) = complete_labels(market) else {
                    continue;
                };
                if !has_complete_labels(market, &spec_labels) {
                    continue;
                }
                let key = (market.market_type.clone(), market_line(market));
                sources_by_type
                    .entry(key.clone())
                    .or_default()
                    .insert(sources.price_source(&listing.bookmaker));
                complete_by_book
                    .entry(listing.bookmaker.clone())
                    .or_default()
                    .insert(key);
            }
        }
        for (market_key, market_sources) in sources_by_type {
            if market_sources.len() < 3 {
                continue;
            }
            for (book, types) in &complete_by_book {
                if types.contains(&market_key) {
                    *comparable.entry(book.clone()).or_insert(0) += 1;
                }
            }
        }
    }
    comparable
}

fn outlier_counts(groups: &[MatchGroup], sources: GuardSources<'_>) -> BTreeMap<String, usize> {
    let (outliers, _) = find_outliers(groups, PRICE_GUARD_THRESHOLD, sources);
    let mut counts = BTreeMap::new();
    for row in outliers {
        let Some(books) = row.get("bookmaker").and_then(Value::as_str) else {
            continue;
        };
        for book in books.split('+').filter(|book| !book.is_empty()) {
            *counts.entry(book.to_owned()).or_insert(0) += 1;
        }
    }
    counts
}

// ---------------------------------------------------------------------------
// Per-book feed integrity and quarantine
// ---------------------------------------------------------------------------

pub trait CardinalityFlags {
    fn reasons_for(&self, bookmaker: &str) -> Option<&[String]>;
}

impl CardinalityFlags for BTreeMap<String, Vec<String>> {
    fn reasons_for(&self, bookmaker: &str) -> Option<&[String]> {
        self.get(bookmaker).map(Vec::as_slice)
    }
}

impl CardinalityFlags for IndexMap<String, Vec<String>> {
    fn reasons_for(&self, bookmaker: &str) -> Option<&[String]> {
        self.get(bookmaker).map(Vec::as_slice)
    }
}

pub struct FeedIntegrityContext<'a> {
    pub mode: &'a str,
    pub bookmakers: &'a IndexMap<String, String>,
    pub matches: &'a [Match],
    pub groups: &'a [MatchGroup],
    pub progress: &'a BTreeMap<String, String>,
    pub counts: &'a BTreeMap<String, usize>,
    pub errors: &'a [String],
    pub previous: &'a Value,
    pub now_epoch: f64,
    pub ttl_sec: i64,
    pub stale_rows: &'a BTreeMap<String, usize>,
    pub cardinality_flags: &'a dyn CardinalityFlags,
    pub not_observed: &'a BTreeSet<String>,
    pub sources: GuardSources<'a>,
}

fn why(
    _book: &str,
    count: usize,
    progress: &str,
    errors: &[String],
    name: &str,
    oldest_age_sec: Option<f64>,
    ttl_sec: i64,
    missing_rate: Option<f64>,
    own_violations: usize,
    outlier_rate: Option<f64>,
    comparable_markets: usize,
) -> (Vec<String>, Vec<String>) {
    let mut critical = Vec::new();
    let mut warnings = Vec::new();
    let error_text = errors.join(" ").to_lowercase();
    if progress == "error" || error_text.contains(&name.to_lowercase()) {
        critical.push("parse_error".to_owned());
    }
    if count == 0 {
        critical.push(
            if progress == "skipped" {
                "skipped_backoff"
            } else {
                "empty_feed"
            }
            .to_owned(),
        );
    }
    if count > 0 && oldest_age_sec.is_none_or(|age| age > ttl_sec as f64) {
        critical.push("stale_prices".to_owned());
    }
    if own_violations > 0 {
        critical.push("own_margin_below_one".to_owned());
    }
    if outlier_rate.is_some_and(|rate| rate > FEED_INTEGRITY_OUTLIER_QUARANTINE_RATE) {
        if comparable_markets >= 10 {
            critical.push("outlier_rate".to_owned());
        } else {
            warnings.push("outlier_rate".to_owned());
        }
    } else if outlier_rate.is_some_and(|rate| rate > FEED_INTEGRITY_OUTLIER_DEGRADED_RATE) {
        warnings.push("outlier_rate".to_owned());
    }
    if missing_rate.is_some_and(|rate| rate > FEED_INTEGRITY_MISSING_DEGRADED_RATE) {
        warnings.push("missing_markets".to_owned());
    }
    (critical, warnings)
}

fn oldest_fetch(matches: &[&Match], now_epoch: f64) -> (Option<f64>, Option<f64>) {
    let mut oldest = None;
    let mut invalid = false;
    for listing in matches {
        let Some(value) = listing.fetched_at.as_deref() else {
            continue;
        };
        if let Some(epoch) = parse_timestamp(value) {
            oldest = Some(oldest.map_or(epoch, |current: f64| current.min(epoch)));
        } else {
            // A present but unreadable feed clock cannot make the book fresh.
            invalid = true;
        }
    }
    if invalid {
        (None, None)
    } else {
        // Python subtracts two `datetime`s, so the age is an exact whole number
        // of microseconds.  An f64 epoch subtraction carries ~1e-8 of
        // representation error; rounding to the microsecond recovers exactly
        // the value Python reports (and compares against the TTL).
        (oldest, oldest.map(|value| py_round(now_epoch - value, 6)))
    }
}

fn carried_forward(old: &Value, now: &str) -> Value {
    let mut entry = old.as_object().cloned().unwrap_or_default();
    let previous_reasons: Vec<Value> = string_list(old.get("reasons"))
        .into_iter()
        .filter(|reason| reason != NOT_OBSERVED)
        .map(Value::String)
        .collect();
    let mut reasons = vec![Value::String(NOT_OBSERVED.to_owned())];
    reasons.extend(previous_reasons);
    let reason_text = reasons
        .iter()
        .filter_map(Value::as_str)
        .collect::<Vec<_>>()
        .join(", ");
    let mut history = old
        .get("history")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    append_history(
        &mut history,
        json!({
            "scan_time": now,
            "state": old.get("state"),
            "reasons": reasons,
            "matches": 0,
            "oldest_age_sec": null,
            "own_margin_violations": 0,
            "outlier_rate": null,
            "missing_rate": null,
            "cardinality_flags": 0,
        }),
    );
    let mut metrics = old
        .get("metrics")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    metrics.insert("matches".to_owned(), json!(0));
    entry.insert("reason".to_owned(), Value::String(reason_text.clone()));
    entry.insert("reasons".to_owned(), Value::Array(reasons));
    entry.insert("history".to_owned(), Value::Array(history));
    entry.insert("scan_time".to_owned(), Value::String(now.to_owned()));
    entry.insert("metrics".to_owned(), Value::Object(metrics));
    entry.insert("stale_price_rows".to_owned(), json!(0));
    Value::Object(entry)
}

/// Build one integrity scorecard per enabled book. Cardinality flags are lists
/// of reason strings: duplicate flags do not duplicate a critical reason, while
/// the metrics retain the caller's original list length.
pub fn compute_feed_integrity(context: FeedIntegrityContext<'_>) -> Value {
    let (missing, expected) = missing_and_expected(context.groups, context.sources);
    let outliers = outlier_counts(context.groups, context.sources);
    let comparable = comparable_market_counts(context.groups, context.sources);
    let now = iso_naive(context.now_epoch);
    let empty = Value::Object(Map::new());
    let mut result = Map::new();

    for (bookmaker, name) in context.bookmakers {
        let book_matches: Vec<&Match> = context
            .matches
            .iter()
            .filter(|listing| listing.bookmaker == *bookmaker)
            .collect();
        let count = context
            .counts
            .get(bookmaker)
            .copied()
            .unwrap_or(book_matches.len());
        let old = context
            .previous
            .get(bookmaker)
            .filter(|entry| entry.is_object())
            .unwrap_or(&empty);
        if context.not_observed.contains(bookmaker) && old.get("state").is_some_and(json_truthy) {
            result.insert(bookmaker.clone(), carried_forward(old, &now));
            continue;
        }

        let (oldest, oldest_age) = oldest_fetch(&book_matches, context.now_epoch);
        let (own_violations, complete_sets) = own_margin_violations(book_matches.iter().copied());
        let missing_count = missing.get(bookmaker).copied().unwrap_or(0);
        let expected_count = expected.get(bookmaker).copied().unwrap_or(0);
        let missing_rate =
            (expected_count > 0).then(|| missing_count as f64 / expected_count as f64);
        let outlier_count = outliers.get(bookmaker).copied().unwrap_or(0);
        let comparable_count = comparable.get(bookmaker).copied().unwrap_or(0);
        let outlier_rate =
            (comparable_count > 0).then(|| outlier_count as f64 / comparable_count as f64);
        let book_progress = context.progress.get(bookmaker).map_or("", String::as_str);
        let (mut critical, warnings) = why(
            bookmaker,
            count,
            book_progress,
            context.errors,
            name,
            oldest_age,
            context.ttl_sec,
            missing_rate,
            own_violations,
            outlier_rate,
            comparable_count,
        );
        let cardinality = context
            .cardinality_flags
            .reasons_for(bookmaker)
            .unwrap_or_default();
        for reason in cardinality {
            if !critical.contains(reason) {
                critical.push(reason.clone());
            }
        }

        let was_quarantined = old.get("state").and_then(Value::as_str) == Some("quarantined");
        let healthy_scan = critical.is_empty() && warnings.is_empty();
        let previous_healthy = json_integer(old.get("consecutive_healthy_scans"));
        let previous_unhealthy = json_integer(old.get("consecutive_unhealthy_scans"));
        let mut reasons: Vec<String> = critical.clone();
        reasons.extend(warnings.clone());

        let (state, healthy_streak, unhealthy_streak) = if !critical.is_empty() {
            ("quarantined", 0, previous_unhealthy + 1)
        } else if was_quarantined {
            let healthy_streak = if healthy_scan {
                previous_healthy + 1
            } else {
                0
            };
            if healthy_streak >= FEED_INTEGRITY_RECOVERY_SCANS {
                ("healthy", healthy_streak, 0)
            } else {
                reasons = vec!["recovering".to_owned()];
                reasons.extend(warnings);
                ("quarantined", healthy_streak, 0)
            }
        } else if healthy_scan {
            ("healthy", previous_healthy + 1, 0)
        } else {
            ("degraded", 0, 0)
        };
        if state == "healthy" && was_quarantined && healthy_streak >= FEED_INTEGRITY_RECOVERY_SCANS
        {
            reasons.clear();
        }

        let mut last_successful = old
            .get("last_successful_scan")
            .cloned()
            .unwrap_or(Value::Null);
        if count > 0
            && !critical.contains(&"parse_error".to_owned())
            && !critical.contains(&"empty_feed".to_owned())
        {
            last_successful = Value::String(now.clone());
        }
        let mut history = old
            .get("history")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        append_history(
            &mut history,
            json!({
                "scan_time": now,
                "state": state,
                "reasons": reasons,
                "matches": count,
                "oldest_age_sec": oldest_age,
                "own_margin_violations": own_violations,
                "outlier_rate": outlier_rate,
                "missing_rate": missing_rate,
                "cardinality_flags": cardinality.len(),
            }),
        );

        result.insert(
            bookmaker.clone(),
            json!({
                "bookmaker": bookmaker,
                "name": name,
                "mode": context.mode,
                "state": state,
                "reasons": reasons,
                "reason": if reasons.is_empty() { "healthy feed".to_owned() } else { reasons.join(", ") },
                "metrics": {
                    "matches": count,
                    "oldest_fetched_at": oldest.map(iso_naive),
                    "oldest_age_sec": oldest_age,
                    "ttl_sec": context.ttl_sec,
                    "complete_sets": complete_sets,
                    "own_margin_violations": own_violations,
                    "missing_markets": missing_count,
                    "expected_markets": expected_count,
                    "missing_rate": missing_rate.map(|rate| py_round(rate, 4)),
                    "outlier_markets": outlier_count,
                    "comparable_markets": comparable_count,
                    "outlier_rate": outlier_rate.map(|rate| py_round(rate, 4)),
                    "cardinality_flags": cardinality.len(),
                },
                "consecutive_healthy_scans": healthy_streak,
                "consecutive_unhealthy_scans": unhealthy_streak,
                "stale_price_rows": context.stale_rows.get(bookmaker).copied().unwrap_or(0),
                "last_successful_scan": last_successful,
                "scan_time": now,
                "history": history,
            }),
        );
    }
    Value::Object(result)
}

pub fn is_recovering(entry: &Value) -> bool {
    entry.get("state").and_then(Value::as_str) == Some("quarantined")
        && entry
            .get("reasons")
            .and_then(Value::as_array)
            .and_then(|reasons| reasons.first())
            .and_then(Value::as_str)
            == Some("recovering")
}

/// End a recovery streak by operator action. A current fault is not liftable.
pub fn lift_recovery(entry: &Value, now_epoch: f64) -> Option<Value> {
    if !is_recovering(entry) {
        return None;
    }
    let mut lifted = entry.as_object()?.clone();
    let stamp = iso_naive(now_epoch);
    lifted.insert("state".to_owned(), json!("healthy"));
    lifted.insert("reasons".to_owned(), json!([]));
    lifted.insert(
        "reason".to_owned(),
        json!("healthy feed (recovery lifted by the operator)"),
    );
    lifted.insert(
        "consecutive_healthy_scans".to_owned(),
        json!(
            json_integer(entry.get("consecutive_healthy_scans")).max(FEED_INTEGRITY_RECOVERY_SCANS)
        ),
    );
    lifted.insert("lifted_at".to_owned(), Value::String(stamp.clone()));
    let mut history = entry
        .get("history")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    append_history(
        &mut history,
        json!({"scan_time": stamp, "state": "healthy", "reasons": ["manual_lift"]}),
    );
    lifted.insert("history".to_owned(), Value::Array(history));
    Some(Value::Object(lifted))
}

pub fn quarantined_books(scorecard: &Value) -> BTreeSet<String> {
    scorecard
        .as_object()
        .map(|books| {
            books
                .iter()
                .filter(|(_, entry)| {
                    entry.get("state").and_then(Value::as_str) == Some("quarantined")
                })
                .map(|(book, _)| book.clone())
                .collect()
        })
        .unwrap_or_default()
}

/// Copy groups without quarantined legs. The input groups and their evidence
/// are never mutated.
pub fn priceable_groups(groups: &[MatchGroup], quarantined: &BTreeSet<String>) -> Vec<MatchGroup> {
    if quarantined.is_empty() {
        return groups.to_vec();
    }
    groups
        .iter()
        .filter_map(|group| {
            let remaining: Vec<Match> = group
                .matches
                .iter()
                .filter(|listing| !quarantined.contains(&listing.bookmaker))
                .cloned()
                .collect();
            (!remaining.is_empty()).then(|| MatchGroup {
                matches: remaining,
                ..group.clone()
            })
        })
        .collect()
}

fn leg_matches(row: &Value, stake: &crate::models::SurebetStake) -> bool {
    if row.get("label").and_then(Value::as_str) != Some(stake.outcome_label.as_str()) {
        return false;
    }
    let books = row
        .get("bookmaker")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if !books.split('+').any(|book| book == stake.bookmaker) {
        return false;
    }
    for (field, stake_value) in [
        ("settlement", stake.settlement.as_str()),
        ("period", stake.period.as_str()),
    ] {
        let row_value = row.get(field).and_then(Value::as_str).unwrap_or_default();
        if !stake_value.is_empty() && !row_value.is_empty() && stake_value != row_value {
            return false;
        }
    }
    true
}

/// Drop surebets with an outlier leg, returning the Python diagnostic shape
/// `{surebet, outlier}` for each drop. Kept surebets remain in the input vector.
pub fn filter_price_outliers(
    surebets: &mut Vec<Surebet>,
    groups: &[MatchGroup],
    threshold: f64,
    sources: GuardSources<'_>,
) -> Vec<Value> {
    let (outliers, _) = find_outliers(groups, threshold, sources);
    if outliers.is_empty() {
        return Vec::new();
    }
    let mut dropped = Vec::new();
    surebets.retain(|surebet| {
        let match_name = format!("{} - {}", surebet.home_team, surebet.away_team);
        let mut reason = None;
        for row in &outliers {
            if row.get("match").and_then(Value::as_str) != Some(match_name.as_str())
                || row.get("market").and_then(Value::as_str) != Some(surebet.market_type.as_str())
            {
                continue;
            }
            if surebet.stakes.iter().any(|stake| leg_matches(row, stake)) {
                reason = Some(row.clone());
                break;
            }
        }
        if let Some(reason) = reason {
            dropped.push(json!({"surebet": surebet.clone(), "outlier": reason}));
            false
        } else {
            true
        }
    });
    dropped
}

// ---------------------------------------------------------------------------
// Operator-facing outlier explanations (scripts/price_check.py --explain)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct ExplanationEntry {
    source: String,
    book: String,
    home: String,
    away: String,
    probs: IndexMap<String, f64>,
    fetched_at: Option<f64>,
    source_updated_at: Option<f64>,
}

fn line_of(market_type: &str) -> Option<f64> {
    let tail = market_type
        .strip_prefix("over_under_")
        .or_else(|| market_type.strip_prefix("first_half_over_under_"))?;
    let parts: Vec<&str> = tail.rsplit('_').take(2).collect();
    (parts.len() == 2)
        .then(|| format!("{}.{}", parts[1], parts[0]).parse::<f64>().ok())
        .flatten()
}

/// Explain each outlier with its source, timestamps and deterministic flags.
/// These classifications are diagnostics only; they never excuse a price.
pub fn explain_outliers(
    groups: &[MatchGroup],
    threshold: f64,
    sources: GuardSources<'_>,
) -> Vec<Value> {
    let mut explained = Vec::new();
    for group in groups {
        let mut boards: IndexMap<ConsensusMarketKey, Vec<ExplanationEntry>> = IndexMap::new();
        for listing in &group.matches {
            for market in &listing.markets {
                let Some(probs) = devigged(market) else {
                    continue;
                };
                let key = (
                    market.market_type.clone(),
                    market.settlement.clone(),
                    market.period.clone(),
                );
                boards.entry(key).or_default().push(ExplanationEntry {
                    source: sources.price_source(&listing.bookmaker),
                    book: listing.bookmaker.clone(),
                    home: listing.home_team.clone(),
                    away: listing.away_team.clone(),
                    probs,
                    fetched_at: listing.fetched_at.as_deref().and_then(parse_timestamp),
                    source_updated_at: market
                        .source_updated_at
                        .as_deref()
                        .and_then(parse_timestamp),
                });
            }
        }

        for (key, entries) in &boards {
            let source_count = entries
                .iter()
                .map(|entry| entry.source.as_str())
                .collect::<BTreeSet<_>>()
                .len();
            if source_count < 3 {
                continue;
            }
            let labels: BTreeSet<&str> = entries
                .iter()
                .flat_map(|entry| entry.probs.keys().map(String::as_str))
                .collect();
            let mut medians: IndexMap<String, f64> = IndexMap::new();
            for label in &labels {
                let mut values: Vec<f64> = entries
                    .iter()
                    .filter_map(|entry| entry.probs.get(*label).copied())
                    .collect();
                medians.insert((*label).to_owned(), upper_median(&mut values));
            }
            let mut gapped: Vec<(usize, String)> = Vec::new();
            for (entry_index, entry) in entries.iter().enumerate() {
                for (label, probability) in &entry.probs {
                    if (probability - medians[label]).abs() > threshold {
                        gapped.push((entry_index, label.clone()));
                    }
                }
            }
            if gapped.is_empty() {
                continue;
            }
            let mut board_times: Vec<f64> = entries
                .iter()
                .filter_map(|entry| entry.fetched_at)
                .collect();
            let board_time = (!board_times.is_empty()).then(|| upper_median(&mut board_times));
            let newest_updated = entries
                .iter()
                .filter_map(|entry| entry.source_updated_at)
                .max_by(f64::total_cmp);
            let own_line = line_of(&key.0);
            let adjacent: Vec<ConsensusMarketKey> = boards
                .keys()
                .filter(|other| {
                    own_line.is_some_and(|own_line| {
                        other.1 == key.1
                            && other.2 == key.2
                            && line_of(&other.0).is_some_and(|line| {
                                let difference = (line - own_line).abs();
                                (0.5..=1.0).contains(&difference)
                            })
                    })
                })
                .cloned()
                .collect();
            let board_sources: BTreeSet<&str> = gapped
                .iter()
                .map(|(index, _)| entries[*index].source.as_str())
                .collect();

            for (entry_index, label) in gapped {
                let entry = &entries[entry_index];
                let mut flags = Vec::new();
                if matches!(
                    key.0.as_str(),
                    "1x2" | "double_chance" | "handicap" | "moneyline"
                ) && labels.len() == 2
                {
                    let other = labels.iter().find(|name| **name != label).copied();
                    if let Some(other) = other {
                        let median_swap = medians[other];
                        if (entry.probs[&label] - median_swap).abs() <= threshold
                            && (entry.probs[other] - medians[&label]).abs() <= threshold
                            && (entry.probs[other] - medians[other]).abs() > threshold
                        {
                            flags.push("swap_suspect".to_owned());
                        }
                    }
                }
                if board_sources.len() == 1 && board_sources.contains(entry.source.as_str()) {
                    flags.push("lone_source".to_owned());
                }
                if entries.iter().enumerate().any(|(index, other)| {
                    index != entry_index
                        && other.source == entry.source
                        && other.probs.get(&label).is_some_and(|probability| {
                            (probability - entry.probs[&label]).abs() < 1e-9
                        })
                }) {
                    flags.push("twin_agrees".to_owned());
                }
                if board_time.is_some_and(|board_time| {
                    entry
                        .fetched_at
                        .is_some_and(|fetched| board_time - fetched > 60.0)
                }) || newest_updated.is_some_and(|newest| {
                    entry
                        .source_updated_at
                        .is_some_and(|updated| updated < newest)
                }) {
                    flags.push("stale_suspect".to_owned());
                }
                let side = label
                    .split_once(' ')
                    .map_or(label.as_str(), |(side, _)| side);
                'adjacent: for other_key in &adjacent {
                    for other in &boards[other_key] {
                        let twin_label = other
                            .probs
                            .keys()
                            .find(|name| {
                                name.split_once(' ').map_or(name.as_str(), |(side, _)| side) == side
                            })
                            .cloned();
                        let Some(twin_label) = twin_label else {
                            continue;
                        };
                        let mut neighbours: Vec<f64> = boards[other_key]
                            .iter()
                            .filter_map(|board| board.probs.get(&twin_label).copied())
                            .collect();
                        if !neighbours.is_empty()
                            && (entry.probs[&label] - median(&mut neighbours)).abs() <= threshold
                        {
                            flags.push("line_suspect".to_owned());
                            break 'adjacent;
                        }
                    }
                }
                explained.push(json!({
                    "match": format!("{} - {}", group.canonical_home, group.canonical_away),
                    "league": group.league,
                    "market": key.0,
                    "settlement": key.1,
                    "period": key.2,
                    "bookmaker": entry.book,
                    "source": entry.source,
                    "label": label,
                    "prob": py_round(entry.probs[&label], 3),
                    "median_others": py_round(medians[&label], 3),
                    "gap": py_round(entry.probs[&label] - medians[&label], 3),
                    "flags": flags,
                    "listing": {"home": entry.home, "away": entry.away},
                    "fetched_at": entry.fetched_at.map(python_datetime_text).unwrap_or_default(),
                    "source_updated_at": entry.source_updated_at.map(python_datetime_text).unwrap_or_default(),
                    "sources": entries.iter().map(|item| json!({
                        "book": item.book,
                        "source": item.source,
                        "probs": item.probs.iter().map(|(name, value)| (name.clone(), json!(py_round(*value, 3)))).collect::<IndexMap<_, _>>(),
                    })).collect::<Vec<_>>(),
                }));
            }
        }
    }
    explained
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::OddsValue;

    const NOW: f64 = 1_795_867_200.0; // 2026-11-28T12:00:00Z
    const FRESH: &str = "2026-11-28T11:59:40";

    fn capabilities() -> Capabilities {
        serde_json::from_str(include_str!("../config/engine_capabilities.json")).unwrap()
    }

    fn odds(values: &[(&str, f64)]) -> Vec<OddsValue> {
        values
            .iter()
            .map(|(label, value)| OddsValue {
                label: (*label).to_owned(),
                value: *value,
                source_updated_at: None,
                stale_price: false,
                stale_reason: String::new(),
            })
            .collect()
    }

    fn market(market_type: &str, values: &[(&str, f64)]) -> Market {
        serde_json::from_value(json!({
            "market_type": market_type,
            "odds": odds(values),
        }))
        .unwrap()
    }

    fn market_with_odds(market_type: &str, odds: Vec<OddsValue>) -> Market {
        Market {
            market_type: market_type.to_owned(),
            odds,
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

    fn listing(book: &str, markets: Vec<Market>) -> Match {
        serde_json::from_value(json!({
            "bookmaker": book,
            "home_team": "Alpha",
            "away_team": "Beta",
            "league": "Test League",
            "kickoff": "2026-11-28T15:00:00",
            "fetched_at": FRESH,
            "markets": markets,
        }))
        .unwrap()
    }

    #[test]
    fn feed_age_matches_python_microsecond_arithmetic() {
        // Python subtracts datetimes, so the age is exact to the microsecond.
        // An f64 epoch subtraction leaves ~1e-8 of representation error, which
        // must not leak into `oldest_age_sec`.
        let mut row = listing("mbet", Vec::new());
        row.fetched_at = Some("2026-11-28T11:59:35.574244".to_owned());
        let now = NOW + 0.787244;
        let (_, age) = oldest_fetch(&[&row], now);
        assert_eq!(age, Some(25.213));
    }

    fn group(matches: Vec<Match>) -> MatchGroup {
        serde_json::from_value(json!({
            "canonical_home": "alpha",
            "canonical_away": "beta",
            "league": "test league",
            "kickoff": "2026-11-28T15:00:00",
            "status": "verified",
            "matches": matches,
        }))
        .unwrap()
    }

    fn sources<'a>(capabilities: &'a Capabilities, twins: &'a MeasuredTwins) -> GuardSources<'a> {
        GuardSources::new(capabilities, twins)
    }

    fn close(actual: f64, expected: f64) {
        assert!((actual - expected).abs() < 1e-9, "{actual} != {expected}");
    }

    fn score_books(
        capabilities: &Capabilities,
        twins: &MeasuredTwins,
        books: &[(&str, &str)],
        matches: &[Match],
        groups: &[MatchGroup],
        previous: &Value,
        now: f64,
    ) -> Value {
        let bookmakers: IndexMap<String, String> = books
            .iter()
            .map(|(book, name)| ((*book).to_owned(), (*name).to_owned()))
            .collect();
        let progress = bookmakers
            .keys()
            .map(|book| (book.clone(), "done".to_owned()))
            .collect();
        let counts = bookmakers
            .keys()
            .map(|book| {
                (
                    book.clone(),
                    matches
                        .iter()
                        .filter(|listing| listing.bookmaker == *book)
                        .count(),
                )
            })
            .collect();
        compute_feed_integrity(FeedIntegrityContext {
            mode: "prematch",
            bookmakers: &bookmakers,
            matches,
            groups,
            progress: &progress,
            counts: &counts,
            errors: &[],
            previous,
            now_epoch: now,
            ttl_sec: 600,
            stale_rows: &BTreeMap::new(),
            cardinality_flags: &BTreeMap::new(),
            not_observed: &BTreeSet::new(),
            sources: sources(capabilities, twins),
        })
    }

    fn surebet(book: &str, settlement: &str, period: &str) -> Surebet {
        serde_json::from_value(json!({
            "id": "test",
            "home_team": "alpha",
            "away_team": "beta",
            "market_type": "moneyline_3way",
            "profit_percent": 1.0,
            "total_margin": 0.99,
            "found_at": FRESH,
            "stakes": [{
                "bookmaker": book,
                "outcome_label": "1",
                "odds": 2.0,
                "stake": 50.0,
                "potential_return": 100.0,
                "settlement": settlement,
                "period": period,
            }],
        }))
        .unwrap()
    }

    #[test]
    fn skin_measurement_preserves_thresholds_and_classes() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let same = group(vec![
            listing("maxbet", vec![market("btts", &[("GG", 2.4), ("NG", 1.9)])]),
            listing("wwin", vec![market("btts", &[("GG", 2.4), ("NG", 1.9)])]),
        ]);
        let matrix = measure_price_agreement(std::slice::from_ref(&same), 2);
        let row = &matrix["maxbet|wwin"];
        assert_eq!(row["classification"], "twin");
        assert_eq!(row["shared_outcomes"], 2);
        assert_eq!(row["identical_rate"], 1.0);
        assert_eq!(skin_summary(&matrix)["twin"], 1);

        let different = group(vec![
            listing("maxbet", vec![market("btts", &[("GG", 2.4), ("NG", 1.9)])]),
            listing("wwin", vec![market("btts", &[("GG", 1.9), ("NG", 2.4)])]),
        ]);
        assert_eq!(
            measure_price_agreement(&[different], 2)["maxbet|wwin"]["classification"],
            "independent"
        );
        assert_eq!(
            measure_price_agreement(&[same], 200)["maxbet|wwin"]["classification"],
            "insufficient_data"
        );
        let _ = sources(&capabilities, &twins);
    }

    #[test]
    fn skin_measurement_uses_first_market_and_full_market_identity() {
        let mut left = listing(
            "a",
            vec![
                market("btts", &[("GG", 2.0), ("NG", 1.8)]),
                market("btts", &[("GG", 3.0), ("NG", 1.2)]),
            ],
        );
        left.markets.push(Market {
            settlement: "regulation".to_owned(),
            ..market("btts", &[("GG", 2.2), ("NG", 1.7)])
        });
        let mut right = listing("b", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]);
        right.markets.push(Market {
            settlement: "regulation".to_owned(),
            ..market("btts", &[("GG", 2.2), ("NG", 1.7)])
        });
        let matrix = measure_price_agreement(&[group(vec![left, right])], 4);
        assert_eq!(matrix["a|b"]["shared_outcomes"], 4);
        assert_eq!(matrix["a|b"]["identical_outcomes"], 4);
    }

    #[test]
    fn skin_measurement_omits_unshared_pairs_and_marks_suspicious_rates() {
        let disjoint = group(vec![
            listing("a", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]),
            listing(
                "b",
                vec![market("1x2", &[("1", 2.0), ("X", 3.0), ("2", 4.0)])],
            ),
        ]);
        assert!(measure_price_agreement(&[disjoint], 1)
            .as_object()
            .unwrap()
            .is_empty());

        let left = (0..20)
            .map(|index| OddsValue {
                label: index.to_string(),
                value: 2.0,
                source_updated_at: None,
                stale_price: false,
                stale_reason: String::new(),
            })
            .collect();
        let right = (0..20)
            .map(|index| OddsValue {
                label: index.to_string(),
                value: if index == 19 { 2.002 } else { 2.0 },
                source_updated_at: None,
                stale_price: false,
                stale_reason: String::new(),
            })
            .collect();
        let matches = vec![
            listing("a", vec![market_with_odds("btts", left)]),
            listing("b", vec![market_with_odds("btts", right)]),
        ];
        let matrix = measure_price_agreement(&[group(matches)], 20);
        assert_eq!(matrix["a|b"]["identical_outcomes"], 19);
        assert_eq!(matrix["a|b"]["identical_rate"], 0.95);
        assert_eq!(matrix["a|b"]["classification"], "suspicious");

        let matches = vec![
            listing("a", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]),
            listing("b", vec![market("btts", &[("GG", 2.001), ("NG", 1.8)])]),
        ];
        assert_eq!(
            measure_price_agreement(&[group(matches)], 2)["a|b"]["classification"],
            "twin"
        );
    }

    #[test]
    fn measured_twins_register_once_and_declared_twins_warn() {
        let capabilities = capabilities();
        let mut twins = MeasuredTwins::new();
        let matrix = measure_price_agreement(
            &[group(vec![
                listing("maxbet", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]),
                listing("wwin", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]),
            ])],
            2,
        );
        assert_eq!(
            apply_measured_twins(&matrix, &mut twins),
            vec![("maxbet".to_owned(), "wwin".to_owned())]
        );
        assert_eq!(twins["maxbet"], "twin:maxbet|wwin");
        assert_eq!(twins["wwin"], "twin:maxbet|wwin");
        assert_eq!(
            sources(&capabilities, &twins).price_source("maxbet"),
            twins["wwin"]
        );
        assert!(apply_measured_twins(&matrix, &mut twins).is_empty());

        let declared = measure_price_agreement(
            &[group(vec![
                listing("mdshop", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]),
                listing(
                    "admiralbet",
                    vec![market("btts", &[("GG", 1.8), ("NG", 2.0)])],
                ),
            ])],
            2,
        );
        let warnings = declared_twin_warnings(&declared, &capabilities);
        assert_eq!(warnings.len(), 1);
        assert_eq!(warnings[0]["left"], "admiralbet");
        assert_eq!(warnings[0]["right"], "mdshop");
        assert_eq!(warnings[0]["measured"], "independent");
        assert!(
            apply_measured_twins_with_capabilities(&declared, &capabilities, &mut twins).is_empty()
        );
    }

    #[test]
    fn stale_feed_timestamp_marks_rows_and_market() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let mut matches = vec![listing(
            "mbet",
            vec![market("1x2", &[("1", 2.0), ("X", 3.5), ("2", 4.0)])],
        )];
        for odd in &mut matches[0].markets[0].odds {
            odd.source_updated_at = Some("2026-11-28T11:49:59".to_owned());
        }
        let mut groups = vec![group(matches)];
        let result = evaluate_stale_prices(
            &mut groups,
            &json!({}),
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        assert_eq!(result.evidence.len(), 3);
        assert_eq!(result.by_book["mbet"], 3);
        assert_eq!(result.evidence[0]["reason"], REASON_SOURCE_TIMESTAMP);
        assert_eq!(result.evidence[0]["reason_label"], REASON_LABEL);
        assert_eq!(result.evidence[0]["source_age_sec"], 601.0);
        assert!(groups[0].matches[0].markets[0].stale_price);
        assert!(groups[0].matches[0].markets[0]
            .odds
            .iter()
            .all(|odd| odd.stale_price));
    }

    #[test]
    fn stale_timestamp_precedence_and_missing_timestamp_fail_safe() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let mut fresh = listing("mbet", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]);
        fresh.markets[0].source_updated_at = Some("2026-11-28T11:00:00".to_owned());
        for odd in &mut fresh.markets[0].odds {
            odd.source_updated_at = Some(FRESH.to_owned());
        }
        let mut groups = vec![group(vec![fresh])];
        let result = evaluate_stale_prices(
            &mut groups,
            &json!({}),
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        assert!(result.evidence.is_empty());

        let mut missing = listing("mbet", vec![market("btts", &[("GG", 2.0), ("NG", 1.8)])]);
        missing.source_updated_at = Some("2026-11-28T11:00:00".to_owned());
        let mut groups = vec![group(vec![missing])];
        let result = evaluate_stale_prices(
            &mut groups,
            &json!({}),
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        assert_eq!(result.evidence.len(), 2);
        assert!(result
            .evidence
            .iter()
            .all(|row| row["reason"] == REASON_SOURCE_TIMESTAMP));
    }

    #[test]
    fn stable_peers_never_freeze_and_changed_prices_reset_the_counter() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let prices = [("mbet", 2.0), ("wwin", 2.1), ("sportplus", 2.2)];
        let mut store = json!({});
        for _ in 0..5 {
            let matches: Vec<Match> = prices
                .iter()
                .map(|(book, price)| listing(book, vec![market("1x2", &[("1", *price)])]))
                .collect();
            let mut groups = vec![group(matches)];
            let result = evaluate_stale_prices(
                &mut groups,
                &store,
                "prematch",
                NOW,
                600,
                sources(&capabilities, &twins),
            );
            assert!(result.evidence.is_empty());
            store = result.store;
        }
        let key = store
            .as_object()
            .unwrap()
            .keys()
            .find(|key| key.starts_with("mbet|"))
            .unwrap()
            .clone();
        store[&key]["last_price"] = json!(2.0);
        store[&key]["unchanged_scans"] = json!(9);
        let mut groups = vec![group(vec![listing(
            "mbet",
            vec![market("1x2", &[("1", 2.05)])],
        )])];
        let result = evaluate_stale_prices(
            &mut groups,
            &store,
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        assert_eq!(result.store[&key]["unchanged_scans"], 0);
        assert_eq!(result.store[&key]["unchanged_since"], iso_naive(NOW));
        assert_eq!(result.store[&key]["last_changed_at"], iso_naive(NOW));
    }

    #[test]
    fn frozen_price_requires_threshold_and_an_independent_moving_peer() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let make_group = |wwin: f64| {
            group(vec![
                listing("mbet", vec![market("1x2", &[("1", 2.0)])]),
                listing("wwin", vec![market("1x2", &[("1", wwin)])]),
                listing("sportplus", vec![market("1x2", &[("1", 2.2)])]),
            ])
        };
        let mut groups = vec![make_group(2.1)];
        let first = evaluate_stale_prices(
            &mut groups,
            &json!({}),
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        let mut store = first.store;
        for wwin in [2.2, 2.3] {
            let mut groups = vec![make_group(wwin)];
            let result = evaluate_stale_prices(
                &mut groups,
                &store,
                "prematch",
                NOW,
                600,
                sources(&capabilities, &twins),
            );
            assert!(result.evidence.is_empty());
            store = result.store;
        }
        let mut groups = vec![make_group(2.4)];
        let result = evaluate_stale_prices(
            &mut groups,
            &store,
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        let frozen = result
            .evidence
            .iter()
            .find(|row| row["bookmaker"] == "mbet")
            .unwrap();
        assert_eq!(frozen["reason"], REASON_FROZEN);
        assert_eq!(frozen["unchanged_scans"], 3);
        assert_eq!(frozen["peer_moved"], true);
    }

    #[test]
    fn movement_by_a_books_own_twin_is_not_independent_peer_movement() {
        let capabilities = capabilities();
        let mut twins = MeasuredTwins::new();
        twins.insert("mbet".to_owned(), "twin:mbet|wwin".to_owned());
        twins.insert("wwin".to_owned(), "twin:mbet|wwin".to_owned());
        let make_group = |wwin: f64| {
            group(vec![
                listing("mbet", vec![market("1x2", &[("1", 2.0)])]),
                listing("wwin", vec![market("1x2", &[("1", wwin)])]),
                listing("sportplus", vec![market("1x2", &[("1", 2.2)])]),
            ])
        };
        let mut groups = vec![make_group(2.1)];
        let first = evaluate_stale_prices(
            &mut groups,
            &json!({}),
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        let mut store = first.store;
        for wwin in [2.2, 2.3, 2.4] {
            let mut groups = vec![make_group(wwin)];
            let result = evaluate_stale_prices(
                &mut groups,
                &store,
                "prematch",
                NOW,
                600,
                sources(&capabilities, &twins),
            );
            assert!(result.evidence.iter().all(|row| row["bookmaker"] != "mbet"));
            store = result.store;
        }
    }

    #[test]
    fn stale_store_cap_keeps_new_boards_and_prunes_old_or_invalid_rows() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let old_row = |book: &str, seen: &str| {
            json!({
                "bookmaker": book,
                "price_source": book,
                "board": format!("{book}|board"),
                "last_price": 2.0,
                "last_seen_at": seen,
            })
        };
        let previous = json!({
            "old0|board0": old_row("old0", "2026-11-28T11:30:00"),
            "old1|board1": old_row("old1", "2026-11-28T11:40:00"),
            "old2|board2": old_row("old2", "2026-11-28T11:50:00"),
            "invalid|board": old_row("invalid", "not-a-time"),
        });
        let mut groups = vec![group(vec![listing(
            "newbook",
            vec![market("1x2", &[("1", 2.0)])],
        )])];
        let result = evaluate_stale_prices_with_policy(
            &mut groups,
            &previous,
            "prematch",
            NOW,
            600,
            StalePricePolicy {
                max_rows: 2,
                ..StalePricePolicy::default()
            },
            sources(&capabilities, &twins),
        );
        let store = result.store.as_object().unwrap();
        assert_eq!(store.len(), 2);
        assert!(store.keys().any(|key| key.starts_with("newbook|")));
        assert!(!store.contains_key("old0|board0"));
        assert!(!store.contains_key("invalid|board"));
    }

    #[test]
    fn stale_mutation_merges_market_reasons_but_overwrites_the_outcome_reason() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let mut first = listing("mbet", vec![market("1x2", &[("1", 2.0)])]);
        first.markets[0].source_updated_at = Some("2026-11-28T11:00:00".to_owned());
        let mut groups = vec![group(vec![
            first,
            listing("wwin", vec![market("1x2", &[("1", 2.1)])]),
        ])];
        let initial = evaluate_stale_prices(
            &mut groups,
            &json!({}),
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        let key = initial
            .store
            .as_object()
            .unwrap()
            .keys()
            .find(|key| key.starts_with("mbet|"))
            .unwrap()
            .clone();
        let mut previous = initial.store;
        previous[&key]["unchanged_scans"] = json!(2);
        let mut frozen = listing("mbet", vec![market("1x2", &[("1", 2.0)])]);
        frozen.markets[0].source_updated_at = Some("2026-11-28T11:00:00".to_owned());
        frozen.markets[0].stale_price = true;
        frozen.markets[0].stale_reason = "existing,,frozen_while_peers_moved".to_owned();
        let mut groups = vec![group(vec![
            frozen,
            listing("wwin", vec![market("1x2", &[("1", 2.2)])]),
        ])];
        let result = evaluate_stale_prices(
            &mut groups,
            &previous,
            "prematch",
            NOW,
            600,
            sources(&capabilities, &twins),
        );
        assert_eq!(result.evidence[0]["reason"], REASON_SOURCE_TIMESTAMP);
        assert_eq!(
            groups[0].matches[0].markets[0].odds[0].stale_reason,
            "source_timestamp_stale,frozen_while_peers_moved"
        );
        assert_eq!(
            groups[0].matches[0].markets[0].stale_reason,
            "existing,frozen_while_peers_moved,source_timestamp_stale"
        );
    }

    #[test]
    fn event_identity_prefers_sorted_betradar_id_then_minute_fallback() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let _ = sources(&capabilities, &twins);
        let mut with_ids = group(vec![listing("a", vec![]), listing("b", vec![])]);
        with_ids.matches[0].betradar_id = "20".to_owned();
        with_ids.matches[1].betradar_id = "10".to_owned();
        assert_eq!(event_identity(&with_ids), "betradar:10");
        with_ids.matches[0].betradar_id.clear();
        with_ids.matches[1].betradar_id.clear();
        assert_eq!(
            event_identity(&with_ids),
            "football|alpha|beta|test league|2026-11-28T15:00"
        );
    }

    #[test]
    fn complete_market_devig_and_outlier_math_match_python() {
        let market_value = market("1x2", &[("1", 2.0), ("X", 3.5), ("2", 4.0)]);
        let probs = devigged(&market_value).unwrap();
        close(probs.values().sum(), 1.0);
        let double = devigged(&market(
            "double_chance",
            &[("1X", 1.3), ("12", 1.4), ("X2", 2.2)],
        ))
        .unwrap();
        close(double.values().sum(), 2.0);
        assert!(devigged(&market("1x2", &[("1", 2.0), ("X", 3.5)])).is_none());
        assert!(devigged(&market("btts", &[("GG", 1.0), ("NG", 1.9)])).is_none());
        // Half-time totals are complete one line at a time, in either half.
        for kind in ["first_half_ou", "second_half_ou"] {
            let half = market(kind, &[("Over 1.5", 2.0), ("Under 1.5", 1.9)]);
            assert_eq!(market_line(&half), "1.5");
            close(devigged(&half).unwrap().values().sum(), 1.0);
            assert!(devigged(&market(kind, &[("Over 1.5", 2.0)])).is_none());
            assert!(devigged(&market(kind, &[("Over 1.5", 2.0), ("Under 2.5", 1.9)])).is_none());
        }
        let accepted = compare_market_consensus(
            &market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.6)]),
            &[
                market("1x2", &[("1", 2.05), ("X", 3.3), ("2", 3.5)]),
                market("1x2", &[("1", 1.95), ("X", 3.5), ("2", 3.7)]),
            ],
            0.10,
            2,
        );
        assert_eq!(accepted.status, "accepted");
        assert_eq!(accepted.compared_books, 2);
        let outlier = compare_market_consensus(
            &market("1x2", &[("1", 1.2), ("X", 6.0), ("2", 12.0)]),
            &[
                market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.6)]),
                market("1x2", &[("1", 2.05), ("X", 3.3), ("2", 3.5)]),
            ],
            0.10,
            2,
        );
        assert_eq!(outlier.status, "outlier");
        assert!(!outlier.gaps.is_empty());
        assert_eq!(
            compare_market_consensus(
                &market("1x2", &[("1", 2.0)]),
                &[
                    market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.6)]),
                    market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.6)]),
                ],
                0.10,
                2,
            )
            .status,
            "insufficient_evidence"
        );

        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let agree = group(vec![
            listing(
                "a",
                vec![market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.9)])],
            ),
            listing(
                "b",
                vec![market("1x2", &[("1", 2.05), ("X", 3.3), ("2", 3.8)])],
            ),
            listing(
                "c",
                vec![market("1x2", &[("1", 1.95), ("X", 3.5), ("2", 4.0)])],
            ),
        ]);
        assert_eq!(
            find_outliers(&[agree], 0.10, sources(&capabilities, &twins)),
            (vec![], 1)
        );

        let swapped = group(vec![
            listing(
                "a",
                vec![market("1x2", &[("1", 1.5), ("X", 4.0), ("2", 6.0)])],
            ),
            listing(
                "b",
                vec![market("1x2", &[("1", 1.48), ("X", 4.1), ("2", 6.2)])],
            ),
            listing(
                "c",
                vec![market("1x2", &[("1", 1.52), ("X", 3.9), ("2", 5.8)])],
            ),
            listing(
                "d",
                vec![market("1x2", &[("1", 6.0), ("X", 4.0), ("2", 1.5)])],
            ),
        ]);
        let (outliers, compared) = find_outliers(&[swapped], 0.10, sources(&capabilities, &twins));
        assert_eq!(compared, 1);
        assert!(outliers.iter().all(|row| row["bookmaker"] == "d"));
    }

    #[test]
    fn two_sources_are_insufficient_and_declared_skins_vote_once() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let two = group(vec![
            listing(
                "a",
                vec![market("1x2", &[("1", 1.5), ("X", 4.0), ("2", 6.0)])],
            ),
            listing(
                "b",
                vec![market("1x2", &[("1", 6.0), ("X", 4.0), ("2", 1.5)])],
            ),
        ]);
        assert_eq!(
            find_outliers(&[two], 0.10, sources(&capabilities, &twins)),
            (vec![], 0)
        );
        let skins = group(vec![
            listing(
                "mdshop",
                vec![market("1x2", &[("1", 6.0), ("X", 4.0), ("2", 1.5)])],
            ),
            listing(
                "admiralbet",
                vec![market("1x2", &[("1", 6.0), ("X", 4.0), ("2", 1.5)])],
            ),
            listing(
                "a",
                vec![market("1x2", &[("1", 1.5), ("X", 4.0), ("2", 6.0)])],
            ),
            listing(
                "b",
                vec![market("1x2", &[("1", 1.48), ("X", 4.1), ("2", 6.2)])],
            ),
            listing(
                "c",
                vec![market("1x2", &[("1", 1.52), ("X", 3.9), ("2", 5.8)])],
            ),
        ]);
        let (outliers, compared) = find_outliers(&[skins], 0.10, sources(&capabilities, &twins));
        assert_eq!(compared, 1);
        assert!(outliers
            .iter()
            .all(|row| row["bookmaker"] == "mdshop+admiralbet"));
    }

    #[test]
    fn settlement_is_part_of_each_outlier_comparison() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let winner = |book: &str, values: &[(&str, f64)], settlement: &str| {
            listing(
                book,
                vec![Market {
                    settlement: settlement.to_owned(),
                    ..market("moneyline_3way", values)
                }],
            )
        };
        let matches = vec![
            winner("mbet", &[("1", 1.2), ("X", 6.0), ("2", 12.0)], "regulation"),
            winner("wwin", &[("1", 2.05), ("X", 3.3), ("2", 3.5)], "regulation"),
            winner(
                "sportplus",
                &[("1", 2.1), ("X", 3.2), ("2", 3.4)],
                "regulation",
            ),
            winner(
                "mbet",
                &[("1", 2.1), ("X", 3.3), ("2", 3.5)],
                "full_time_incl_ot",
            ),
            winner(
                "wwin",
                &[("1", 2.05), ("X", 3.3), ("2", 3.5)],
                "full_time_incl_ot",
            ),
            winner(
                "sportplus",
                &[("1", 2.1), ("X", 3.2), ("2", 3.4)],
                "full_time_incl_ot",
            ),
        ];
        let (outliers, compared) = find_outliers(
            &[group(matches.clone())],
            0.10,
            sources(&capabilities, &twins),
        );
        assert_eq!(compared, 2);
        assert!(outliers.iter().all(|row| row["settlement"] == "regulation"));

        let mut bets = vec![
            surebet("mbet", "full_time_incl_ot", "full_time"),
            surebet("mbet", "regulation", "full_time"),
        ];
        let dropped = filter_price_outliers(
            &mut bets,
            &[group(matches)],
            0.10,
            sources(&capabilities, &twins),
        );
        assert_eq!(bets.len(), 1);
        assert_eq!(bets[0].stakes[0].settlement, "full_time_incl_ot");
        assert_eq!(dropped.len(), 1);
        assert_eq!(dropped[0]["outlier"]["settlement"], "regulation");
    }

    #[test]
    fn price_guard_keeps_consistent_legs_and_matches_unknown_settlement_legacy() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let matches = vec![
            listing(
                "mbet",
                vec![market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.6)])],
            ),
            listing(
                "wwin",
                vec![market("1x2", &[("1", 2.05), ("X", 3.3), ("2", 3.5)])],
            ),
            listing(
                "sportplus",
                vec![market("1x2", &[("1", 1.2), ("X", 6.0), ("2", 12.0)])],
            ),
        ];
        let mut outlier_bet = surebet("sportplus", "", "");
        outlier_bet.market_type = "1x2".to_owned();
        let mut bets = vec![outlier_bet];
        let dropped = filter_price_outliers(
            &mut bets,
            &[group(matches)],
            0.10,
            sources(&capabilities, &twins),
        );
        assert!(bets.is_empty());
        assert_eq!(dropped.len(), 1);
        assert_eq!(dropped[0]["outlier"]["bookmaker"], "sportplus");

        let matches = vec![
            listing(
                "mbet",
                vec![market("1x2", &[("1", 2.0), ("X", 3.4), ("2", 3.6)])],
            ),
            listing(
                "wwin",
                vec![market("1x2", &[("1", 2.05), ("X", 3.3), ("2", 3.5)])],
            ),
            listing(
                "sportplus",
                vec![market("1x2", &[("1", 1.95), ("X", 3.5), ("2", 3.7)])],
            ),
        ];
        let mut consistent_bet = surebet("mbet", "", "");
        consistent_bet.market_type = "1x2".to_owned();
        let mut bets = vec![consistent_bet];
        assert!(filter_price_outliers(
            &mut bets,
            &[group(matches)],
            0.10,
            sources(&capabilities, &twins),
        )
        .is_empty());
        assert_eq!(bets.len(), 1);
    }

    #[test]
    fn feed_integrity_quarantines_stale_or_broken_books_without_mutating_groups() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let mut stale = listing("mbet", vec![market("btts", &[("GG", 2.1), ("NG", 1.9)])]);
        stale.fetched_at = Some("2026-11-28T11:30:00".to_owned());
        let fresh = listing("wwin", vec![market("btts", &[("GG", 1.9), ("NG", 2.1)])]);
        let original = group(vec![stale.clone(), fresh.clone()]);
        let score = score_books(
            &capabilities,
            &twins,
            &[("mbet", "MBet"), ("wwin", "WWIN")],
            &[stale, fresh],
            std::slice::from_ref(&original),
            &json!({}),
            NOW,
        );
        assert_eq!(score["mbet"]["state"], "quarantined");
        assert_eq!(score["mbet"]["reasons"], json!(["stale_prices"]));
        assert_eq!(score["wwin"]["state"], "healthy");
        let quarantined = quarantined_books(&score);
        assert_eq!(quarantined, BTreeSet::from(["mbet".to_owned()]));
        let priced = priceable_groups(std::slice::from_ref(&original), &quarantined);
        assert_eq!(priced[0].matches.len(), 1);
        assert_eq!(priced[0].matches[0].bookmaker, "wwin");
        assert_eq!(original.matches.len(), 2);

        let broken = listing("mbet", vec![market("btts", &[("GG", 2.1), ("NG", 2.1)])]);
        let peer = listing("wwin", vec![market("btts", &[("GG", 1.9), ("NG", 1.9)])]);
        let score = score_books(
            &capabilities,
            &twins,
            &[("mbet", "MBet"), ("wwin", "WWIN")],
            &[broken, peer],
            &[],
            &json!({}),
            NOW,
        );
        assert_eq!(score["mbet"]["metrics"]["own_margin_violations"], 1);
        assert_eq!(score["mbet"]["state"], "quarantined");
    }

    #[test]
    fn feed_recovery_requires_three_consecutive_clean_scans() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let healthy = listing("mbet", vec![market("btts", &[("GG", 1.9), ("NG", 1.9)])]);
        let group = group(vec![healthy.clone()]);
        let mut previous = json!({"mbet": {
            "state": "quarantined",
            "consecutive_healthy_scans": 0,
            "consecutive_unhealthy_scans": 2,
        }});
        for expected in 1..=3 {
            let score = score_books(
                &capabilities,
                &twins,
                &[("mbet", "MBet")],
                std::slice::from_ref(&healthy),
                std::slice::from_ref(&group),
                &previous,
                NOW + expected as f64 * 60.0,
            );
            assert_eq!(score["mbet"]["consecutive_healthy_scans"], expected);
            if expected < 3 {
                assert_eq!(score["mbet"]["state"], "quarantined");
                assert_eq!(score["mbet"]["reasons"], json!(["recovering"]));
            } else {
                assert_eq!(score["mbet"]["state"], "healthy");
                assert_eq!(score["mbet"]["reasons"], json!([]));
            }
            previous = score;
        }
    }

    #[test]
    fn not_observed_carries_state_and_streaks_but_without_history_uses_today() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let bookmakers: IndexMap<String, String> =
            IndexMap::from([("wwin".to_owned(), "WWIN".to_owned())]);
        let progress = BTreeMap::from([("wwin".to_owned(), "error".to_owned())]);
        let counts = BTreeMap::from([("wwin".to_owned(), 0usize)]);
        let previous = json!({"wwin": {
            "state": "quarantined",
            "reasons": ["not_observed", "recovering"],
            "reason": "not_observed, recovering",
            "consecutive_healthy_scans": 1,
            "consecutive_unhealthy_scans": 0,
            "last_successful_scan": FRESH,
            "metrics": {"matches": 4, "oldest_age_sec": 2.0},
            "history": [{"state": "quarantined"}],
        }});
        let score = compute_feed_integrity(FeedIntegrityContext {
            mode: "prematch",
            bookmakers: &bookmakers,
            matches: &[],
            groups: &[],
            progress: &progress,
            counts: &counts,
            errors: &["WWIN: browser launch failed".to_owned()],
            previous: &previous,
            now_epoch: NOW,
            ttl_sec: 600,
            stale_rows: &BTreeMap::new(),
            cardinality_flags: &BTreeMap::new(),
            not_observed: &BTreeSet::from(["wwin".to_owned()]),
            sources: sources(&capabilities, &twins),
        });
        assert_eq!(score["wwin"]["state"], "quarantined");
        assert_eq!(score["wwin"]["consecutive_healthy_scans"], 1);
        assert_eq!(
            score["wwin"]["reasons"],
            json!(["not_observed", "recovering"])
        );
        assert_eq!(score["wwin"]["metrics"]["matches"], 0);
        assert_eq!(score["wwin"]["metrics"]["oldest_age_sec"], 2.0);
        assert_eq!(score["wwin"]["last_successful_scan"], FRESH);

        let no_previous = json!({});
        let score = compute_feed_integrity(FeedIntegrityContext {
            mode: "prematch",
            bookmakers: &bookmakers,
            matches: &[],
            groups: &[],
            progress: &progress,
            counts: &counts,
            errors: &["WWIN: browser launch failed".to_owned()],
            previous: &no_previous,
            now_epoch: NOW,
            ttl_sec: 600,
            stale_rows: &BTreeMap::new(),
            cardinality_flags: &BTreeMap::new(),
            not_observed: &BTreeSet::from(["wwin".to_owned()]),
            sources: sources(&capabilities, &twins),
        });
        assert_eq!(score["wwin"]["state"], "quarantined");
        assert_eq!(
            score["wwin"]["reasons"],
            json!(["parse_error", "empty_feed"])
        );
    }

    #[test]
    fn integrity_reason_thresholds_and_cardinality_lists_are_exact() {
        let (critical, warnings) = why(
            "a",
            1,
            "done",
            &[],
            "A",
            Some(0.0),
            600,
            None,
            0,
            Some(0.25),
            10,
        );
        assert!(critical.is_empty());
        assert_eq!(warnings, ["outlier_rate"]);
        let (critical, warnings) = why(
            "a",
            1,
            "done",
            &[],
            "A",
            Some(0.0),
            600,
            None,
            0,
            Some(0.2501),
            9,
        );
        assert!(critical.is_empty());
        assert_eq!(warnings, ["outlier_rate"]);
        let (critical, warnings) = why(
            "a",
            1,
            "done",
            &[],
            "A",
            Some(0.0),
            600,
            None,
            0,
            Some(0.2501),
            10,
        );
        assert_eq!(critical, ["outlier_rate"]);
        assert!(warnings.is_empty());
        let (_, warnings) = why(
            "a",
            1,
            "done",
            &[],
            "A",
            Some(0.0),
            600,
            Some(0.3501),
            0,
            Some(0.1001),
            3,
        );
        assert_eq!(warnings, ["outlier_rate", "missing_markets"]);
        assert_eq!(
            why("a", 0, "skipped", &[], "A", None, 600, None, 0, None, 0).0,
            ["skipped_backoff"]
        );
        assert_eq!(
            why(
                "a",
                0,
                "done",
                &["A: HTTP 503".to_owned()],
                "A",
                None,
                600,
                None,
                0,
                None,
                0
            )
            .0[0],
            "parse_error"
        );

        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let matches = [listing(
            "mbet",
            vec![market("btts", &[("GG", 1.9), ("NG", 1.9)])],
        )];
        let bookmakers = IndexMap::from([("mbet".to_owned(), "MBet".to_owned())]);
        let progress = BTreeMap::from([("mbet".to_owned(), "done".to_owned())]);
        let counts = BTreeMap::from([("mbet".to_owned(), 1usize)]);
        let flags = BTreeMap::from([(
            "mbet".to_owned(),
            vec!["cardinality_drop".to_owned(), "cardinality_drop".to_owned()],
        )]);
        let score = compute_feed_integrity(FeedIntegrityContext {
            mode: "prematch",
            bookmakers: &bookmakers,
            matches: &matches,
            groups: &[],
            progress: &progress,
            counts: &counts,
            errors: &[],
            previous: &json!({}),
            now_epoch: NOW,
            ttl_sec: 600,
            stale_rows: &BTreeMap::from([("mbet".to_owned(), 2usize)]),
            cardinality_flags: &flags,
            not_observed: &BTreeSet::new(),
            sources: sources(&capabilities, &twins),
        });
        assert_eq!(score["mbet"]["reasons"], json!(["cardinality_drop"]));
        assert_eq!(score["mbet"]["metrics"]["cardinality_flags"], 2);
        assert_eq!(score["mbet"]["stale_price_rows"], 2);
    }

    #[test]
    fn integrity_history_is_bounded_and_manual_lift_only_ends_recovery() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let healthy = listing("mbet", vec![market("btts", &[("GG", 1.9), ("NG", 1.9)])]);
        let group = group(vec![healthy]);
        let mut previous = json!({});
        for scan in 0..25 {
            previous = score_books(
                &capabilities,
                &twins,
                &[("mbet", "MBet")],
                &group.matches,
                std::slice::from_ref(&group),
                &previous,
                NOW + scan as f64,
            );
        }
        assert_eq!(previous["mbet"]["history"].as_array().unwrap().len(), 20);
        let lifted = lift_recovery(
            &json!({
                "state": "quarantined",
                "reasons": ["recovering"],
                "consecutive_healthy_scans": 1,
                "history": [],
            }),
            NOW,
        )
        .unwrap();
        assert_eq!(lifted["state"], "healthy");
        assert_eq!(lifted["reasons"], json!([]));
        assert_eq!(lifted["consecutive_healthy_scans"], 3);
        assert_eq!(lifted["history"][0]["reasons"], json!(["manual_lift"]));
        assert!(lift_recovery(
            &json!({"state": "quarantined", "reasons": ["stale_prices"]}),
            NOW
        )
        .is_none());
    }

    #[test]
    fn outlier_explanations_classify_without_excusing() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let moneyline = |book: &str, one: f64, two: f64, fetched: &str| {
            let mut value = listing(book, vec![market("moneyline", &[("1", one), ("2", two)])]);
            value.fetched_at = Some(fetched.to_owned());
            value
        };
        let clean = group(vec![
            moneyline("mdshop", 2.0, 2.0, FRESH),
            moneyline("mbet", 2.0, 2.0, FRESH),
            moneyline("betole", 2.0, 2.0, FRESH),
        ]);
        assert!(explain_outliers(&[clean], 0.10, sources(&capabilities, &twins)).is_empty());

        let swapped = group(vec![
            moneyline("mbet", 1.4, 6.0, FRESH),
            moneyline("mdshop", 6.0, 1.4, FRESH),
            moneyline("betole", 6.1, 1.4, FRESH),
        ]);
        let rows = explain_outliers(&[swapped], 0.10, sources(&capabilities, &twins));
        let row = rows.iter().find(|row| row["bookmaker"] == "mbet").unwrap();
        assert!(row["flags"]
            .as_array()
            .unwrap()
            .contains(&json!("swap_suspect")));
        assert!(row["flags"]
            .as_array()
            .unwrap()
            .contains(&json!("lone_source")));

        let twin = group(vec![
            moneyline("mdshop", 1.4, 6.0, FRESH),
            moneyline("admiralbet", 1.4, 6.0, FRESH),
            moneyline("betole", 2.5, 2.5, FRESH),
            moneyline("mbet", 2.5, 2.5, FRESH),
        ]);
        let rows = explain_outliers(&[twin], 0.10, sources(&capabilities, &twins));
        assert!(rows
            .iter()
            .filter(|row| row["bookmaker"] == "mdshop")
            .all(|row| {
                row["flags"]
                    .as_array()
                    .unwrap()
                    .contains(&json!("twin_agrees"))
            }));

        let stale = group(vec![
            moneyline("mbet", 1.4, 6.0, "2026-11-28T11:50:00"),
            moneyline("mdshop", 2.5, 2.5, FRESH),
            moneyline("betole", 2.5, 2.5, FRESH),
        ]);
        let rows = explain_outliers(&[stale], 0.10, sources(&capabilities, &twins));
        assert!(
            rows.iter().find(|row| row["bookmaker"] == "mbet").unwrap()["flags"]
                .as_array()
                .unwrap()
                .contains(&json!("stale_suspect"))
        );
    }

    #[test]
    fn outlier_explanation_detects_an_adjacent_line_mixup() {
        let capabilities = capabilities();
        let twins = MeasuredTwins::new();
        let total = |book: &str, line: &str, over: f64, under: f64| {
            let number = line.strip_prefix("over_under_").unwrap().replace('_', ".");
            let over_label = format!("Over {number}");
            let under_label = format!("Under {number}");
            listing(
                book,
                vec![serde_json::from_value(json!({
                    "market_type": line,
                    "odds": [
                        {"label": over_label, "value": over},
                        {"label": under_label, "value": under},
                    ],
                }))
                .unwrap()],
            )
        };
        let matches = vec![
            listing(
                "mbet",
                vec![market(
                    "over_under_2_5",
                    &[("Over 2.5", 2.1), ("Under 2.5", 1.6)],
                )],
            ),
            listing(
                "mdshop",
                vec![market(
                    "over_under_2_5",
                    &[("Over 2.5", 3.4), ("Under 2.5", 1.22)],
                )],
            ),
            listing(
                "betole",
                vec![market(
                    "over_under_2_5",
                    &[("Over 2.5", 3.4), ("Under 2.5", 1.22)],
                )],
            ),
            total("mbet", "over_under_3_5", 2.1, 1.6),
            total("mdshop", "over_under_3_5", 2.1, 1.6),
            total("betole", "over_under_3_5", 2.1, 1.6),
        ];
        let rows = explain_outliers(&[group(matches)], 0.10, sources(&capabilities, &twins));
        let row = rows
            .iter()
            .find(|row| row["bookmaker"] == "mbet" && row["market"] == "over_under_2_5")
            .unwrap();
        assert!(row["flags"]
            .as_array()
            .unwrap()
            .contains(&json!("line_suspect")));
    }
}
