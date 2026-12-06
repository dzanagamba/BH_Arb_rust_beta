//! End-to-end post-scrape pipeline shared by the CLI, differential harness and
//! the Python integration boundary.

use crate::arbitrage::{ArbitrageEngine, PriceDrop, PricingContext, PricingSettings};
use crate::candidates::collect_candidates;
use crate::capabilities::Capabilities;
use crate::closing_line::capture_closing;
use crate::config::Config;
use crate::destinations::load_destination_coverage;
use crate::diagnostics::DiagnosticsState;
use crate::evidence::MappingLedger;
use crate::guards::{
    apply_measured_twins_with_capabilities, compute_feed_integrity, declared_twin_warnings,
    filter_price_outliers, measure_price_agreement, priceable_groups, quarantined_books,
    register_twin, skin_summary, FeedIntegrityContext, GuardSources, MeasuredTwins,
    StalePricePolicy,
};
use crate::learner;
use crate::matcher::MatchMatcher;
use crate::models::{Match, MatchGroup};
use crate::time::{format_naive_iso, format_naive_seconds, now_epoch, parse_timestamp};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::Instant;

#[derive(Debug, Clone, Deserialize)]
pub struct PipelineInput {
    pub schema: u32,
    #[serde(default)]
    pub scenario: Option<String>,
    pub mode: String,
    pub now: String,
    /// When the integrity/stale-price phase runs. Absent in production, where
    /// the core takes the wall clock at that phase; the differential harness
    /// injects a frozen value so its output stays deterministic.
    #[serde(default)]
    pub integrity_now: Option<String>,
    /// When pricing runs. Same contract as `integrity_now`.
    #[serde(default)]
    pub pricing_now: Option<String>,
    pub matches: Vec<Match>,
    #[serde(default)]
    pub settings: Value,
    #[serde(default)]
    pub state: Value,
    #[serde(default)]
    pub unmapped_markets: BTreeMap<String, i64>,
    #[serde(default)]
    pub unmapped_in_family: BTreeMap<String, i64>,
    #[serde(default)]
    pub unmapped_markets_before: Option<BTreeMap<String, i64>>,
    #[serde(default)]
    pub unmapped_in_family_before: Option<BTreeMap<String, i64>>,
    #[serde(default)]
    pub scrape: Value,
    #[serde(default)]
    pub deeplinks: Option<Value>,
    #[serde(default)]
    pub config_overrides: Value,
    /// stdin read+parse milliseconds, measured by the CLI before it calls
    /// [`run`].  Run metadata only; the differential and shadow harnesses leave
    /// it absent, and no domain decision reads it.
    #[serde(default)]
    pub parse_ms: Option<f64>,
    /// Read the mapping ledger from this file instead of
    /// `state.mapping_evidence` (the CLI does the read).  A missing file is an
    /// absent ledger; an unreadable or malformed one fails the run, so the
    /// caller's Python fallback decides what it means.
    #[serde(default)]
    pub ledger_file: Option<String>,
    /// Write the learned ledger to this file (compact JSON, fsynced) instead of
    /// returning it inline.  The caller owns the file and its atomic rename.
    #[serde(default)]
    pub ledger_out: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PipelineOutput {
    pub schema: u32,
    pub scenario: Option<String>,
    pub mode: String,
    pub now: String,
    /// Serialised once: the same value feeds the pairing audit and the wire.
    pub matches: Value,
    pub surebets: Value,
    pub groups: Value,
    pub candidates: Value,
    pub candidate_totals: Value,
    pub status: Value,
    pub learning: Value,
    pub ledger: Option<Value>,
    /// Set by the CLI when it wrote the learned ledger to the caller's
    /// `ledger_out` file instead of returning it inline.  Absent otherwise, so
    /// the inline contract (and every parity harness) is unchanged.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ledger_file: Option<String>,
    /// `"file"` when the input named a `ledger_file`: the caller's proof that
    /// this binary read the ledger from the file (a binary that predates the
    /// handoff ignores the field and would run with no ledger at all).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ledger_source: Option<String>,
    /// True when learning ran, i.e. `ledger` is the freshly learned ledger
    /// rather than the input echoed back.  Not on the wire.
    #[serde(skip)]
    pub ledger_learned: bool,
    pub feed_integrity: Value,
    pub stale_price_state: Value,
    pub coverage_budget: Value,
    pub opportunity_metrics: Value,
    pub pairing: Value,
    pub pairing_trend: Value,
    pub skin: Value,
    pub near_misses: Vec<Value>,
    pub per_bookie: BTreeMap<String, usize>,
    pub deep_link_verifications: Option<Value>,
    /// Only the bets whose closing capture changed them.
    pub bets: Vec<Value>,
    pub closing_capture: Value,
    /// Per-phase wall-clock milliseconds. Run metadata, never domain output.
    pub timings: Value,
}

#[derive(Debug, Clone)]
struct EffectiveSettings {
    auto_learn: bool,
    min_learn_matches: usize,
    enabled_markets: BTreeSet<String>,
    price_guard: bool,
    investment: f64,
    dust_profit_percent: f64,
    odds_ttl_seconds: i64,
    live_odds_ttl_seconds: i64,
    stale_unchanged_scans: usize,
    closing_capture_cutoff_minutes: i64,
    candidate_queue_max: Option<usize>,
    measured_twins: MeasuredTwins,
}

impl EffectiveSettings {
    fn from_value(value: &Value, capabilities: &Capabilities) -> Self {
        let enabled = value
            .get("enabled_markets")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_else(|| capabilities.markets.keys().cloned().collect());
        let mut measured_twins = BTreeMap::new();
        if let Some(sources) = value
            .get("measured_price_sources")
            .and_then(Value::as_object)
        {
            // The server's form: the process's effective book -> source map
            // (`config.settings.MEASURED_PRICE_SOURCES`), used as it is.
            for (book, source) in sources {
                if let Some(source) = source.as_str() {
                    measured_twins.insert(book.clone(), source.to_owned());
                }
            }
        } else if let Some(pairs) = value.get("measured_twins").and_then(Value::as_array) {
            // The parity scenarios' form: measured book pairs, registered in
            // order through the same merge the oracle uses.
            for pair in pairs {
                if let Some(items) = pair.as_array() {
                    if items.len() != 2 {
                        continue;
                    }
                    let Some(left) = items[0].as_str() else {
                        continue;
                    };
                    let Some(right) = items[1].as_str() else {
                        continue;
                    };
                    register_twin(&mut measured_twins, Some(capabilities), left, right);
                }
            }
        }
        Self {
            auto_learn: value
                .get("auto_learn")
                .and_then(Value::as_bool)
                .unwrap_or(capabilities.thresholds.auto_learn_mappings),
            min_learn_matches: value
                .get("min_learn_matches")
                .and_then(Value::as_u64)
                .map(|value| value as usize)
                .unwrap_or(capabilities.thresholds.min_learn_matches),
            enabled_markets: enabled,
            price_guard: value
                .get("price_guard")
                .and_then(Value::as_bool)
                .unwrap_or(true),
            investment: value
                .get("investment")
                .and_then(Value::as_f64)
                .unwrap_or(capabilities.thresholds.default_investment),
            dust_profit_percent: value
                .get("dust_profit_percent")
                .and_then(Value::as_f64)
                .unwrap_or(capabilities.thresholds.dust_profit_percent),
            odds_ttl_seconds: value
                .get("odds_ttl_seconds")
                .and_then(Value::as_i64)
                .unwrap_or(capabilities.thresholds.odds_ttl_seconds),
            live_odds_ttl_seconds: value
                .get("live_odds_ttl_seconds")
                .and_then(Value::as_i64)
                .unwrap_or(capabilities.thresholds.live_odds_ttl_seconds),
            stale_unchanged_scans: value
                .get("stale_unchanged_scans")
                .and_then(Value::as_u64)
                .map(|value| value as usize)
                .unwrap_or(capabilities.thresholds.stale_unchanged_scans),
            // Python `CLOSING_CAPTURE_CUTOFF_MINUTES` (env, default 0: "up to
            // kickoff").  The server always sends it.
            closing_capture_cutoff_minutes: value
                .get("closing_capture_cutoff_minutes")
                .and_then(Value::as_i64)
                .unwrap_or(0),
            // Python `CANDIDATE_QUEUE_MAX` is env-overridable; absent keeps
            // the capability registry's value.
            candidate_queue_max: value
                .get("candidate_queue_max")
                .and_then(Value::as_u64)
                .map(|value| value as usize),
            measured_twins,
        }
    }
}

fn empty_modes() -> Map<String, Value> {
    Map::from_iter([
        ("prematch".to_owned(), Value::Object(Map::new())),
        ("live".to_owned(), Value::Object(Map::new())),
    ])
}

fn empty_stale_modes(key: &str) -> Map<String, Value> {
    let empty = match key {
        "evidence" => Value::Array(Vec::new()),
        "checked_at" => Value::String(String::new()),
        _ => Value::Object(Map::new()),
    };
    Map::from_iter([
        ("prematch".to_owned(), empty.clone()),
        ("live".to_owned(), empty),
    ])
}

fn set_mode(root: &mut Map<String, Value>, key: &str, mode: &str, value: Value) {
    let modes = root
        .entry(key.to_owned())
        .or_insert_with(|| Value::Object(empty_modes()));
    if !modes.is_object() {
        *modes = Value::Object(empty_modes());
    }
    modes
        .as_object_mut()
        .expect("mode map was just normalized")
        .insert(mode.to_owned(), value);
}

fn apply_deep_link_proofs(
    matches: &mut [Match],
    stored: Option<Value>,
    mode: &str,
    now: f64,
    ttl_seconds: i64,
) -> Option<Value> {
    let mut output = match stored {
        Some(Value::Object(map)) => map,
        Some(other) => return Some(other),
        None => return None,
    };
    let entries = match output.remove(mode) {
        Some(Value::Object(entries)) => entries,
        Some(other) => {
            output.insert(mode.to_owned(), other);
            return Some(Value::Object(output));
        }
        None => return Some(Value::Object(output)),
    };
    if entries.is_empty() {
        output.insert(mode.to_owned(), Value::Object(entries));
        return Some(Value::Object(output));
    }
    let mut fresh = Map::new();
    for (key, record) in entries {
        let verified = record.get("verified").and_then(Value::as_bool) == Some(true);
        let checked_at = record
            .get("checked_at")
            .and_then(Value::as_str)
            .and_then(parse_timestamp);
        if verified
            && checked_at
                .is_some_and(|checked| (0.0..=ttl_seconds as f64).contains(&(now - checked)))
        {
            fresh.insert(key, record);
        }
    }
    for match_row in matches {
        if match_row.deep_link_verified || match_row.event_id.is_empty() {
            continue;
        }
        let key = format!("{}|{}", match_row.bookmaker, match_row.event_id);
        if fresh.contains_key(&key) {
            match_row.deep_link_verified = true;
        }
    }
    output.insert(mode.to_owned(), Value::Object(fresh));
    Some(Value::Object(output))
}

fn sync_stale_flags(matches: &mut [Match], groups: &[MatchGroup]) {
    // A listing is looked up by (bookmaker, event id): scanning every group for
    // each row is quadratic and the flag copy only needs the matching listing.
    let listings: Vec<&Match> = groups
        .iter()
        .flat_map(|group| group.matches.iter())
        .collect();
    let mut by_event: BTreeMap<(&str, &str), Vec<usize>> = BTreeMap::new();
    for (index, listing) in listings.iter().enumerate() {
        by_event
            .entry((listing.bookmaker.as_str(), listing.event_id.as_str()))
            .or_default()
            .push(index);
    }
    for match_row in matches.iter_mut() {
        let Some(candidates) =
            by_event.get(&(match_row.bookmaker.as_str(), match_row.event_id.as_str()))
        else {
            continue;
        };
        let group_match = candidates
            .iter()
            .map(|index| listings[*index])
            .find(|item| {
                item.home_team == match_row.home_team
                    && item.away_team == match_row.away_team
                    && !item.is_swapped
            })
            .or_else(|| candidates.first().map(|index| listings[*index]));
        let Some(group_match) = group_match else {
            continue;
        };
        for (market, group_market) in match_row.markets.iter_mut().zip(&group_match.markets) {
            market.stale_price = group_market.stale_price;
            market.stale_reason = group_market.stale_reason.clone();
            for (odd, group_odd) in market.odds.iter_mut().zip(&group_market.odds) {
                odd.stale_price = group_odd.stale_price;
                odd.stale_reason = group_odd.stale_reason.clone();
            }
        }
    }
}

fn odds_age_note(matches: &[Match]) -> Option<String> {
    let times: Vec<f64> = matches
        .iter()
        .filter_map(|match_row| match_row.fetched_at.as_deref().and_then(parse_timestamp))
        .collect();
    if times.is_empty() {
        return None;
    }
    let min = times.iter().copied().fold(f64::INFINITY, f64::min);
    let max = times.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let spread = max - min;
    (spread > 90.0).then(|| format!("Odds age spread {spread:.0}s — verify before betting"))
}

fn learning_summary(report: &Value) -> Value {
    let counts = report.get("counts").cloned().unwrap_or_else(|| json!({}));
    let diff = report.get("diff").cloned().unwrap_or_else(|| json!({}));
    let added = diff
        .get("added")
        .and_then(Value::as_array)
        .map_or(0, Vec::len);
    let changed = diff
        .get("changed")
        .and_then(Value::as_array)
        .map_or(0, Vec::len);
    json!({
        "scan": report.get("scan").cloned().unwrap_or(Value::Null),
        "matches": report.get("matches").cloned().unwrap_or(json!(0)),
        "pairs_considered": report.get("pairs_considered").cloned().unwrap_or(json!(0)),
        "counts": counts,
        "diff": {
            "counts": diff.get("counts").cloned().unwrap_or(json!({})),
            "added": added,
            "changed": changed,
        },
    })
}

fn price_drops(values: &[Value]) -> Vec<PriceDrop> {
    values
        .iter()
        .filter_map(|value| {
            let surebet = serde_json::from_value(value.get("surebet")?.clone()).ok()?;
            let reason = value
                .get("outlier")
                .and_then(|outlier| outlier.get("reason"))
                .and_then(Value::as_str)
                .unwrap_or("price_outlier")
                .to_owned();
            Some(PriceDrop { surebet, reason })
        })
        .collect()
}

fn sorted_bets(mut bets: Vec<Value>) -> Vec<Value> {
    bets.sort_by(|left, right| {
        let left_time = left
            .get("created_at")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let right_time = right
            .get("created_at")
            .and_then(Value::as_str)
            .unwrap_or_default();
        left_time.cmp(right_time)
    });
    bets
}

fn mark_phase(timings: &mut Map<String, Value>, mark: &mut Instant, name: &str) {
    let at = Instant::now();
    timings.insert(
        name.to_owned(),
        json!(at.duration_since(*mark).as_secs_f64() * 1000.0),
    );
    *mark = at;
}

/// Read the persisted mapping ledger the caller named.  A missing file is an
/// absent ledger (Python's `read_json` returns `None` for it too).  Anything
/// else that stops the read, including JSON the strict parser refuses, fails
/// the run instead of silently learning over an empty ledger: the caller's
/// fallback then reads the file with its own rules.
fn read_ledger_file(path: &std::path::Path) -> Result<Option<Value>, String> {
    let bytes = match std::fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("read ledger {}: {error}", path.display())),
    };
    serde_json::from_slice(&bytes)
        .map(Some)
        .map_err(|error| format!("parse ledger {}: {error}", path.display()))
}

/// Write the learned ledger as compact JSON and fsync it.  The file is the
/// caller's temporary file next to the real ledger; the caller renames it into
/// place only after its own compare-and-swap check.
fn write_ledger_file(path: &std::path::Path, value: &Value) -> Result<(), String> {
    let file = std::fs::File::create(path)
        .map_err(|error| format!("create ledger {}: {error}", path.display()))?;
    let mut writer = std::io::BufWriter::with_capacity(1 << 20, file);
    serde_json::to_writer(&mut writer, value)
        .map_err(|error| format!("write ledger {}: {error}", path.display()))?;
    let file = writer
        .into_inner()
        .map_err(|error| format!("write ledger {}: {error}", path.display()))?;
    file.sync_all()
        .map_err(|error| format!("sync ledger {}: {error}", path.display()))
}

/// A phase clock: frozen when the envelope carries one, wall clock otherwise.
fn phase_clock(value: Option<&str>, label: &str) -> Result<f64, String> {
    match value {
        Some(text) => parse_timestamp(text).ok_or_else(|| format!("invalid {label} timestamp")),
        None => Ok(now_epoch()),
    }
}

pub fn run(input: PipelineInput, root: &std::path::Path) -> Result<PipelineOutput, String> {
    let PipelineInput {
        schema,
        scenario,
        mode,
        now: now_text,
        integrity_now: integrity_text,
        pricing_now: pricing_text,
        matches,
        settings: settings_value,
        state,
        unmapped_markets,
        unmapped_in_family,
        unmapped_markets_before,
        unmapped_in_family_before,
        scrape,
        deeplinks,
        config_overrides,
        parse_ms,
        ledger_file,
        ledger_out,
    } = input;
    if schema != 1 {
        return Err("unsupported pipeline input schema".to_owned());
    }
    if mode != "prematch" && mode != "live" {
        return Err("mode must be prematch or live".to_owned());
    }
    // File handoff: reading the ledger is input parsing, like `stdin.parse`,
    // so it is timed as `ledger.read` outside `total`.
    let mut state = state;
    let mut ledger_read_ms = None;
    if let Some(path) = ledger_file.as_deref() {
        let read_started = Instant::now();
        let ledger = read_ledger_file(std::path::Path::new(path))?;
        if !state.is_object() {
            state = Value::Object(Map::new());
        }
        if let Value::Object(map) = &mut state {
            match ledger {
                Some(ledger) => map.insert("mapping_evidence".to_owned(), ledger),
                None => map.remove("mapping_evidence"),
            };
        }
        ledger_read_ms = Some(read_started.elapsed().as_secs_f64() * 1000.0);
    }
    let started = Instant::now();
    let mut mark = started;
    let mut timings = Map::new();
    // The CLI parses the envelope before the core starts; report that work in
    // the same map so the phase table is not silently missing it.
    if let Some(parse_ms) = parse_ms {
        timings.insert("stdin.parse".to_owned(), json!(parse_ms));
    }
    if let Some(read_ms) = ledger_read_ms {
        timings.insert("ledger.read".to_owned(), json!(read_ms));
    }
    let now = parse_timestamp(&now_text).ok_or_else(|| "invalid now timestamp".to_owned())?;
    let now_iso = format_naive_iso(now);
    let now_seconds = format_naive_seconds(now);
    let mut config = Config::load(root)?;
    if let Value::Object(overrides) = config_overrides {
        config.files.extend(overrides);
    }
    if let Some(deeplinks) = deeplinks {
        if !deeplinks.is_object() {
            return Err("deeplinks override must be an object".to_owned());
        }
        config.files.insert(
            "config/bookmaker_deeplinks.json".to_owned(),
            deeplinks.clone(),
        );
        config.deeplink_override = Some(deeplinks);
    }
    let settings = EffectiveSettings::from_value(&settings_value, &config.capabilities);
    if let Some(cap) = settings.candidate_queue_max {
        config.capabilities.thresholds.candidate_queue_max = cap;
    }
    let capabilities = &config.capabilities;
    mark_phase(&mut timings, &mut mark, "config");
    // The learn phase owns more than the learner: it also builds the ledger
    // from the persisted state and evaluates feed diagnostics.  Sub-marks keep
    // the learner's own share visible.
    let learn_started = Instant::now();
    let mut learn_mark = learn_started;
    let mut matches = matches;
    // Own the map: fields are moved out of it instead of deep-cloning the
    // whole snapshot, which on the shadow corpus is several megabytes.
    let mut state = match state {
        Value::Object(map) => map,
        _ => Map::new(),
    };
    let deep_link_verifications = apply_deep_link_proofs(
        &mut matches,
        state.remove("deep_link_verifications"),
        &mode,
        now,
        capabilities.thresholds.deep_link_verification_ttl_seconds,
    );
    mark_phase(&mut timings, &mut learn_mark, "learn.deeplinks");

    let mut diagnostics = DiagnosticsState::default();
    if let Some(value) = state.get("coverage_budget") {
        diagnostics.load_coverage_budget_value(value);
    }
    if let Some(value) = state.get("opportunity_metrics") {
        diagnostics.load_opportunity_metrics_value(value);
    }
    if let Some(value) = state.get("pairing_trend") {
        diagnostics.load_pairing_trend_value(value);
    }
    let unmapped_before = unmapped_markets_before
        .as_ref()
        .unwrap_or(&unmapped_markets);
    let attributed_before = unmapped_in_family_before
        .as_ref()
        .unwrap_or(&unmapped_in_family);
    let feed_diagnostics =
        diagnostics.evaluate_feed_diagnostics(crate::diagnostics::FeedDiagnosticsInput {
            mode: &mode,
            matches: &matches,
            unmapped_before,
            unmapped_now: &unmapped_markets,
            attributed_before,
            attributed_now: &unmapped_in_family,
            scan_started_at: now,
            mapping_policy: crate::diagnostics::MappingPolicy::default(),
        });
    mark_phase(&mut timings, &mut learn_mark, "learn.diagnostics");

    let scrape = match scrape {
        Value::Object(map) => map,
        _ => Map::new(),
    };
    let mut notes: Vec<String> = scrape
        .get("notes")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    if let Some(note) = odds_age_note(&matches) {
        if !notes.contains(&note) {
            notes.push(note);
        }
    }
    let errors: Vec<String> = scrape
        .get("errors")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();

    let mut ledger_value = state.remove("mapping_evidence");
    let learning_ran = settings.auto_learn && matches.len() >= settings.min_learn_matches;
    let ledger_is_object = ledger_value.as_ref().is_some_and(Value::is_object);
    // Only the learning path consumes the ledger; it then returns the freshly
    // serialised result, so the persisted value can be handed over field by
    // field instead of deep-copied.  An unlearned scan passes the original
    // value through unchanged.
    let mut ledger = if ledger_is_object && learning_ran {
        let owned = ledger_value.take().expect("checked object ledger");
        MappingLedger::from_owned_value(owned).unwrap_or_default()
    } else if ledger_is_object {
        MappingLedger::from_value(ledger_value.as_ref().expect("checked object ledger"))
            .unwrap_or_default()
    } else {
        MappingLedger::default()
    };
    mark_phase(&mut timings, &mut learn_mark, "learn.state");
    let mut learning = Value::Object(Map::new());
    if learning_ran {
        let report = learner::learn(&mut ledger, &matches, &now_seconds, now);
        if let Value::Object(profile) = report.profile.to_value() {
            for (name, value) in profile {
                timings.insert(format!("learn.{}", name), value);
            }
        }
        mark_phase(&mut timings, &mut learn_mark, "learn.fn");
        ledger.prune(8);
        learning = learning_summary(&report.to_value());
        mark_phase(&mut timings, &mut learn_mark, "learn.post");
    }
    let ledger = Arc::new(ledger);
    timings.insert(
        "learn".to_owned(),
        json!(learn_started.elapsed().as_secs_f64() * 1000.0),
    );
    mark = Instant::now();

    let mut measured_twins = settings.measured_twins.clone();
    let mut matcher =
        MatchMatcher::from_config(&config, Some(ledger.clone()), measured_twins.clone());
    let groups = matcher.group_matches(&mut matches);
    let group_report_started = Instant::now();
    let group_report = matcher.get_match_report(&groups);
    let group_report_ms = group_report_started.elapsed().as_secs_f64() * 1000.0;
    mark_phase(&mut timings, &mut mark, "group");
    if let Value::Object(profile) = matcher.group_profile() {
        for (name, value) in profile {
            timings.insert(format!("group.{name}"), value);
        }
    }
    timings.insert("group.report".to_owned(), json!(group_report_ms));

    let skin_matrix = measure_price_agreement(&groups, 200);
    let new_twins =
        apply_measured_twins_with_capabilities(&skin_matrix, capabilities, &mut measured_twins);
    let skin_entry = json!({
        "matrix": skin_matrix,
        "summary": skin_summary(&skin_matrix),
        "warnings": declared_twin_warnings(&skin_matrix, capabilities),
        "new_twins": new_twins.iter().map(|(left, right)| json!([left, right])).collect::<Vec<_>>(),
    });
    let mut skin = Map::new();
    skin.insert("prematch".to_owned(), json!({}));
    skin.insert("live".to_owned(), json!({}));
    skin.insert(mode.clone(), skin_entry);
    mark_phase(&mut timings, &mut mark, "skin");

    let sources = GuardSources::new(capabilities, &measured_twins);
    let mut stale_state = match state.remove("stale_price_state") {
        Some(Value::Object(map)) => map,
        _ => Map::new(),
    };
    let stale_started = Instant::now();
    let mut stale_mark = stale_started;
    // Hand the stored rows over: the pass starts its next store from them, so
    // taking them out avoids two deep copies of every row.
    let previous_stale = stale_state
        .get_mut("stores")
        .and_then(Value::as_object_mut)
        .and_then(|stores| stores.get_mut(&mode))
        .and_then(Value::as_object_mut)
        .map(std::mem::take)
        .unwrap_or_default();
    mark_phase(&mut timings, &mut stale_mark, "stale.previous");
    let ttl = if mode == "live" {
        settings.live_odds_ttl_seconds
    } else {
        settings.odds_ttl_seconds
    };
    // The integrity phase judges odds age with the clock it runs at, not the
    // scan's start: a long scrape must not make old rows look fresh.
    let integrity_now = phase_clock(integrity_text.as_deref(), "integrity_now")?;
    // Evaluate on the real groups so pricing sees the refused rows.
    let mut groups = groups;
    let (stale_result, stale_profile) = crate::guards::evaluate_stale_prices_with_policy_owned(
        &mut groups,
        previous_stale,
        &mode,
        integrity_now,
        ttl,
        StalePricePolicy {
            unchanged_scans: settings.stale_unchanged_scans,
            ..StalePricePolicy::default()
        },
        sources,
    );
    mark_phase(&mut timings, &mut stale_mark, "stale.evaluate");
    if let Value::Object(profile) = stale_profile.to_value() {
        for (name, value) in profile {
            timings.insert(format!("stale.{}", name), value);
        }
    }
    sync_stale_flags(&mut matches, &groups);
    mark_phase(&mut timings, &mut stale_mark, "stale.sync");
    timings.insert(
        "stale".to_owned(),
        json!(stale_started.elapsed().as_secs_f64() * 1000.0),
    );
    mark = Instant::now();

    for key in ["stores", "evidence", "checked_at"] {
        if !stale_state.get(key).is_some_and(Value::is_object) {
            stale_state.insert(key.to_owned(), Value::Object(empty_stale_modes(key)));
        }
    }
    set_mode(
        &mut stale_state,
        "stores",
        &mode,
        stale_result.store.clone(),
    );
    set_mode(
        &mut stale_state,
        "evidence",
        &mode,
        Value::Array(stale_result.evidence.clone()),
    );
    set_mode(
        &mut stale_state,
        "checked_at",
        &mode,
        Value::String(stale_result.checked_at.clone()),
    );

    let declared_books: Option<Vec<String>> = scrape
        .get("bookmakers")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        });
    let input_books: BTreeSet<String> = declared_books
        .clone()
        .unwrap_or_else(|| {
            matches
                .iter()
                .map(|match_row| match_row.bookmaker.clone())
                .collect()
        })
        .into_iter()
        .collect();
    let mut book_entries: Vec<(&String, &crate::capabilities::BookCapability)> = capabilities
        .books
        .iter()
        .filter(|(book, _)| input_books.contains(*book))
        .collect();
    book_entries.sort_by_key(|(_, capability)| capability.rank);
    for book in &input_books {
        if !capabilities.books.contains_key(book) {
            return Err(format!(
                "enabled bookmaker {book:?} has no Rust capability declaration"
            ));
        }
    }
    let scrape_progress: BTreeMap<String, String> = scrape
        .get("progress")
        .and_then(Value::as_object)
        .map(|items| {
            items
                .iter()
                .filter_map(|(book, value)| {
                    value.as_str().map(|value| (book.clone(), value.to_owned()))
                })
                .collect()
        })
        .unwrap_or_default();
    let scrape_counts: BTreeMap<String, usize> = scrape
        .get("counts")
        .and_then(Value::as_object)
        .map(|items| {
            items
                .iter()
                .filter_map(|(book, value)| {
                    value.as_u64().map(|value| (book.clone(), value as usize))
                })
                .collect()
        })
        .unwrap_or_default();
    let mut bookmakers: IndexMap<String, String> = IndexMap::new();
    let mut progress = BTreeMap::new();
    let mut per_bookie = BTreeMap::new();
    for (book, capability) in book_entries {
        bookmakers.insert(book.clone(), capability.name.clone());
        progress.insert(
            book.clone(),
            scrape_progress
                .get(book)
                .cloned()
                .unwrap_or_else(|| "done".to_owned()),
        );
        per_bookie.insert(
            book.clone(),
            scrape_counts.get(book).copied().unwrap_or_else(|| {
                matches
                    .iter()
                    .filter(|item| item.bookmaker == *book)
                    .count()
            }),
        );
    }
    let not_observed: BTreeSet<String> = scrape
        .get("not_observed")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    let mut feed_integrity = match state.remove("feed_integrity") {
        Some(Value::Object(map)) => map,
        _ => empty_modes(),
    };
    let previous_integrity = feed_integrity
        .get(&mode)
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    let cardinality_flags: BTreeMap<String, Vec<String>> =
        crate::diagnostics::cardinality_book_reasons(&feed_diagnostics.cardinality)
            .into_iter()
            .collect();
    let integrity = compute_feed_integrity(FeedIntegrityContext {
        mode: &mode,
        bookmakers: &bookmakers,
        matches: &matches,
        groups: &groups,
        progress: &progress,
        counts: &per_bookie,
        errors: &errors,
        previous: &Value::Object(previous_integrity),
        now_epoch: integrity_now,
        ttl_sec: ttl,
        stale_rows: &stale_result.by_book,
        cardinality_flags: &cardinality_flags,
        not_observed: &not_observed,
        sources,
    });
    let quarantined = quarantined_books(&integrity);
    let pricing_groups = priceable_groups(&groups, &quarantined);
    feed_integrity.insert(mode.clone(), integrity);
    mark_phase(&mut timings, &mut mark, "integrity");

    let coverage =
        load_destination_coverage(config.root.join("config/bookmaker_destinations.json"));
    // Pricing has its own clock in Python (`ArbitrageEngine` reads `utcnow()`),
    // later than the stale check; the fetched-age TTL and kickoff expiry use it.
    let pricing_now = phase_clock(pricing_text.as_deref(), "pricing_now")?;
    let pricing_context =
        PricingContext::new(capabilities, &measured_twins, pricing_now).with_coverage(&coverage);
    let pricing_settings = PricingSettings {
        min_profit_percent: settings.dust_profit_percent,
        investment: settings.investment,
        allow_past_kickoffs: mode == "live",
        enabled_markets: Some(settings.enabled_markets.clone()),
        mode: mode.clone(),
    };
    let mut pricing =
        ArbitrageEngine.find_surebets(&pricing_groups, &pricing_settings, &pricing_context);
    let dropped_values = if settings.price_guard {
        filter_price_outliers(
            &mut pricing.surebets,
            &pricing_groups,
            capabilities.thresholds.price_guard_threshold,
            sources,
        )
    } else {
        Vec::new()
    };
    let price_dropped = price_drops(&dropped_values);
    if !price_dropped.is_empty() {
        notes.push(format!(
            "{} surebet(s) dropped: a leg was a price outlier",
            price_dropped.len()
        ));
    }
    mark_phase(&mut timings, &mut mark, "pricing");

    let bets = match state.remove("bets") {
        Some(Value::Array(items)) => items,
        _ => Vec::new(),
    };
    let (bet_updates, mut closing_capture) = capture_closing(
        &bets,
        &groups,
        now,
        &mode,
        settings.closing_capture_cutoff_minutes,
        &quarantined,
    );
    let changed_bets = sorted_bets(bet_updates.into_values().collect());
    closing_capture["scan_time"] = Value::String(now_seconds.clone());
    mark_phase(&mut timings, &mut mark, "closing");

    diagnostics.summarize_scan(
        &pricing.metrics,
        &pricing.surebets,
        &price_dropped,
        &mode,
        now,
        settings.dust_profit_percent,
    );
    diagnostics.stamp_first_seen(&mode, &mut pricing.surebets, now);
    mark_phase(&mut timings, &mut mark, "diagnostics");

    let candidate_result = collect_candidates(
        &matches,
        &matcher,
        &groups,
        Some(&ledger),
        state.get("suppressed_candidates").unwrap_or(&Value::Null),
        now,
        capabilities,
    );
    let candidates_value = serde_json::to_value(&candidate_result.candidates)
        .map_err(|error| format!("candidate serialization: {error}"))?;
    mark_phase(&mut timings, &mut mark, "candidates");

    let matches_value =
        serde_json::to_value(&matches).map_err(|error| format!("match serialization: {error}"))?;
    let surebets_value = serde_json::to_value(&pricing.surebets)
        .map_err(|error| format!("surebet serialization: {error}"))?;
    mark_phase(&mut timings, &mut mark, "serialize");
    let pairing = diagnostics.refresh_pairing(&mode, &matches_value, &group_report, now)?;
    let mut pairing_state = Map::new();
    pairing_state.insert(mode.clone(), pairing);
    mark_phase(&mut timings, &mut mark, "pairing");

    let status = json!({
        "mode": mode,
        "is_scanning": false,
        "current_bookmaker": "",
        "bookmakers_done": bookmakers
            .iter()
            .filter(|(book, _)| progress.get(*book).map(String::as_str) == Some("done"))
            .map(|(_, name)| name.clone())
            .collect::<Vec<_>>(),
        "bookmaker_progress": progress,
        "total_matches": matches.len(),
        "surebets_found": pricing.surebets.len(),
        "stage_seconds": {},
        "errors": errors,
        "notes": notes,
        "last_scan_time": now_iso,
    });
    // The two product-shaping serialisations that used to happen inside the
    // return expression.  Both are real work on a large ledger and trend, so
    // they now have clocks of their own instead of hiding behind `total`.
    let ledger_started = Instant::now();
    let mut ledger_output = if learning_ran {
        Some(ledger.to_value_at(now))
    } else {
        None
    };
    timings.insert(
        "ledger".to_owned(),
        json!(ledger_started.elapsed().as_secs_f64() * 1000.0),
    );
    // File handoff: the learned ledger goes to the caller's file and never
    // crosses the pipe; an unlearned scan echoes nothing (the caller already
    // has the file it named).
    let mut ledger_file_written = None;
    if let Some(path) = ledger_out.as_deref() {
        ledger_value = None;
        if let Some(value) = ledger_output.take() {
            let write_started = Instant::now();
            write_ledger_file(std::path::Path::new(path), &value)?;
            timings.insert(
                "ledger.write".to_owned(),
                json!(write_started.elapsed().as_secs_f64() * 1000.0),
            );
            ledger_file_written = Some(path.to_owned());
        }
    }
    let pairing_trend_started = Instant::now();
    let pairing_trend_value = serde_json::to_value(&diagnostics.pairing_trend)
        .map_err(|error| format!("pairing trend serialization: {error}"))?;
    timings.insert(
        "pairing_trend".to_owned(),
        json!(pairing_trend_started.elapsed().as_secs_f64() * 1000.0),
    );
    timings.insert(
        "total".to_owned(),
        json!(started.elapsed().as_secs_f64() * 1000.0),
    );

    Ok(PipelineOutput {
        schema: 1,
        scenario,
        mode: mode.clone(),
        now: now_iso,
        matches: matches_value,
        surebets: surebets_value,
        groups: group_report,
        candidates: candidates_value,
        candidate_totals: candidate_result.totals,
        status,
        learning,
        ledger_learned: learning_ran,
        ledger: ledger_output.or(ledger_value),
        ledger_file: ledger_file_written,
        ledger_source: ledger_file.as_ref().map(|_| "file".to_owned()),
        feed_integrity: Value::Object(feed_integrity),
        stale_price_state: Value::Object(stale_state),
        coverage_budget: diagnostics.coverage_budget_value(),
        opportunity_metrics: diagnostics.opportunity_metrics_value(),
        pairing: Value::Object(pairing_state),
        pairing_trend: pairing_trend_value,
        skin: Value::Object(skin),
        near_misses: diagnostics.near_misses(&mode),
        per_bookie,
        deep_link_verifications,
        bets: changed_bets,
        closing_capture,
        timings: Value::Object(timings),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn input_contract_rejects_unknown_schema_and_mode() {
        let input: PipelineInput = serde_json::from_value(json!({
            "schema": 2,
            "mode": "prematch",
            "now": "2030-01-01T17:00:00",
            "matches": []
        }))
        .unwrap();
        assert!(run(input, std::path::Path::new(env!("CARGO_MANIFEST_DIR"))).is_err());
    }

    #[test]
    fn the_server_source_map_is_used_as_sent() {
        // The server used to send `[book, source]` pairs under
        // `measured_twins`, which this reads as two *books*: a twin measured in
        // an earlier scan arrived as two unrelated sources. The map form is
        // used as it is, and the scenario pairs merge to the same result.
        let capabilities: Capabilities =
            serde_json::from_str(include_str!("../config/engine_capabilities.json")).unwrap();
        let from_map = EffectiveSettings::from_value(
            &json!({"measured_price_sources": {
                "admiralbet": "nsoft", "mdshop": "nsoft", "wwin": "nsoft"
            }}),
            &capabilities,
        )
        .measured_twins;
        let from_pairs = EffectiveSettings::from_value(
            &json!({"measured_twins": [["admiralbet", "wwin"]]}),
            &capabilities,
        )
        .measured_twins;
        assert_eq!(from_map, from_pairs);
        assert_eq!(from_map["wwin"], "nsoft");
    }

    fn late_clock_input(integrity_now: &str, pricing_now: &str) -> PipelineInput {
        let matches: Vec<Value> = [
            ("mbet", [3.20, 1.20, 1.20]),
            ("wwin", [1.20, 3.20, 1.20]),
            ("sportplus", [1.20, 1.20, 3.20]),
        ]
        .iter()
        .map(|(book, odds)| {
            json!({
                "bookmaker": book,
                "sport": "football",
                "home_team": "Late Clock Home",
                "away_team": "Late Clock Away",
                "league": "Test League",
                "kickoff": "2030-01-01T16:30:00",
                "markets": [{
                    "market_type": "1x2",
                    "odds": [
                        {"label": "1", "value": odds[0]},
                        {"label": "X", "value": odds[1]},
                        {"label": "2", "value": odds[2]}
                    ]
                }],
                "event_id": format!("late-clock-{book}"),
                "betradar_id": "br:late-clock",
                "deep_link_verified": true,
                "is_live": true,
                "fetched_at": "2030-01-01T17:00:00"
            })
        })
        .collect();
        serde_json::from_value(json!({
            "schema": 1,
            "mode": "live",
            "now": "2030-01-01T17:00:00",
            "integrity_now": integrity_now,
            "pricing_now": pricing_now,
            "matches": matches,
            "settings": {
                "auto_learn": false,
                "price_guard": false,
                "live_odds_ttl_seconds": 60,
                "odds_ttl_seconds": 60
            },
            "state": {},
            "scrape": {}
        }))
        .unwrap()
    }

    #[test]
    fn late_integrity_and_pricing_clocks_refuse_stale_rows() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
        let fresh = run(
            late_clock_input("2030-01-01T17:00:00", "2030-01-01T17:00:00"),
            root,
        )
        .unwrap();
        assert_eq!(fresh.surebets.as_array().map(Vec::len), Some(1));

        // The same rows, judged when the phases actually ran: the groups still
        // verify, but the fetched age now exceeds the 60 s live TTL and no leg
        // reaches pricing. Either phase clock on its own is enough.
        let late = run(
            late_clock_input("2030-01-01T17:02:00", "2030-01-01T17:03:00"),
            root,
        )
        .unwrap();
        assert!(late.surebets.as_array().is_some_and(Vec::is_empty));
        let groups = late.groups.as_array().unwrap();
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0]["status"], "verified");
        assert!(late.feed_integrity.to_string().contains("stale_prices"));
        for input in [
            late_clock_input("2030-01-01T17:02:00", "2030-01-01T17:00:00"),
            late_clock_input("2030-01-01T17:00:00", "2030-01-01T17:03:00"),
        ] {
            assert!(run(input, root)
                .unwrap()
                .surebets
                .as_array()
                .is_some_and(Vec::is_empty));
        }
    }
}
