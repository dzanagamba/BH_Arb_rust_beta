//! Arbitrage pricing, stake rounding, opportunity identity, and metrics.
//!
//! This is a behaviour-preserving port of `engine/arbitrage.py`,
//! `engine/pricing_invariant.py`, `engine/ah_labels.py`, and the pricing-facing
//! parts of `engine/opportunity_metrics.py`. Market behaviour comes from
//! [`Capabilities`] families (`fixed`, `total`, `handicap`, `cross_partition`),
//! never from a list of bookmaker or market names.

use crate::capabilities::Capabilities;
use crate::destinations::attach_destinations_with_coverage;
use crate::models::{
    Market, Match, MatchEvidence, MatchGroup, RoundingSummary, Surebet, SurebetStake,
};
use crate::time::{datetime_utc, format_naive_iso, parse_timestamp, py_round, py_round_int};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

/// The odds supplied by each book, in first-seen book/label order.
pub type BookieOdds = IndexMap<String, IndexMap<String, f64>>;

/// One best cross-book combination. `odds_map` is in outcome-label order.
#[derive(Debug, Clone, PartialEq)]
pub struct BestCombination {
    pub total_implied: f64,
    pub odds_map: IndexMap<String, (String, f64)>,
}

/// Inputs that can change between scans or callers.
#[derive(Debug, Clone, PartialEq)]
pub struct PricingSettings {
    pub min_profit_percent: f64,
    pub investment: f64,
    pub allow_past_kickoffs: bool,
    pub enabled_markets: Option<BTreeSet<String>>,
    pub mode: String,
}

impl PricingSettings {
    /// Build settings without duplicating thresholds from the Python defaults.
    pub fn from_capabilities(capabilities: &Capabilities) -> Self {
        Self {
            min_profit_percent: capabilities.thresholds.min_profit_percent,
            investment: capabilities.thresholds.default_investment,
            allow_past_kickoffs: false,
            enabled_markets: None,
            mode: "prematch".to_owned(),
        }
    }
}

/// Scan clock, capability data, caller-measured feed twins, and optional
/// destination coverage. `now` is Unix seconds, matching [`crate::time`].
#[derive(Debug, Clone)]
pub struct PricingContext<'a> {
    pub capabilities: &'a Capabilities,
    /// Book -> independently measured price source. Entries override the
    /// declarative capability source, so newly observed twins fail closed.
    pub measured_price_sources: &'a BTreeMap<String, String>,
    pub now: f64,
    pub coverage: Option<&'a Value>,
}

impl<'a> PricingContext<'a> {
    pub fn new(
        capabilities: &'a Capabilities,
        measured_price_sources: &'a BTreeMap<String, String>,
        now: f64,
    ) -> Self {
        Self {
            capabilities,
            measured_price_sources,
            now,
            coverage: None,
        }
    }

    pub fn with_coverage(mut self, coverage: &'a Value) -> Self {
        self.coverage = Some(coverage);
        self
    }

    /// Resolve a book to its price source, with caller measurements taking
    /// precedence over declarations. Unknown books remain independent.
    pub fn price_source(&self, bookmaker: &str) -> String {
        self.measured_price_sources
            .get(bookmaker)
            .cloned()
            .unwrap_or_else(|| self.capabilities.price_source(bookmaker))
    }
}

/// A raw priced candidate withheld by a later price guard. The pricing engine
/// does not run that guard; it leaves this list empty for the guard owner.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PriceDrop {
    pub surebet: Surebet,
    pub reason: String,
}

/// One evaluated market board, recorded before profit/display filters.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BoardObservation {
    pub event_key: String,
    pub market_type: String,
    pub line: String,
    pub period: String,
    pub settlement: String,
    pub margin: f64,
    pub profit_percent: f64,
    pub bookmakers: Vec<String>,
    #[serde(default)]
    pub home_team: String,
    #[serde(default)]
    pub away_team: String,
    #[serde(default)]
    pub league: String,
    #[serde(default)]
    pub kickoff: String,
    #[serde(default)]
    pub sport: String,
}

/// Counters and boards produced by one pricing pass.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct ScanMetrics {
    pub groups_total: usize,
    pub groups_verified: usize,
    pub groups_stale: usize,
    pub groups_expired: usize,
    pub groups_unverified: usize,
    pub boards: Vec<BoardObservation>,
}

/// Raw pricing output. Price-guard drops are deliberately not decided here.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct PricingResult {
    pub surebets: Vec<Surebet>,
    pub metrics: ScanMetrics,
    pub price_dropped: Vec<PriceDrop>,
}

/// Verification/recalculate-friendly evaluation of one current market.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct EvaluatedLeg {
    pub bookmaker: String,
    pub odds: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct MarketEvaluation {
    pub margin: f64,
    pub profit_percent: f64,
    pub odds: IndexMap<String, EvaluatedLeg>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ConsensusGap {
    pub label: String,
    pub prob: f64,
    pub median_others: f64,
    pub gap: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ConsensusResult {
    pub status: String,
    pub market_type: String,
    pub compared_books: usize,
    pub gaps: Vec<ConsensusGap>,
    pub evidence: String,
}

/// Stateless arbitrage engine. All clocks and runtime configuration are passed
/// in, which keeps scans deterministic and tests offline.
#[derive(Debug, Default, Clone, Copy)]
pub struct ArbitrageEngine;

/// Below this many groups the scoped pricing threads cost more than they save.
const PARALLEL_PRICING_GROUPS: usize = 64;

/// Combine per-chunk pricing output in group order. Counters add up and boards
/// concatenate, which is exactly the single-threaded append order.
fn merge_pricing(partials: Vec<(Vec<Surebet>, ScanMetrics)>) -> PricingResult {
    let mut merged = PricingResult::default();
    for (surebets, metrics) in partials {
        merged.surebets.extend(surebets);
        merged.metrics.groups_total += metrics.groups_total;
        merged.metrics.groups_verified += metrics.groups_verified;
        merged.metrics.groups_stale += metrics.groups_stale;
        merged.metrics.groups_expired += metrics.groups_expired;
        merged.metrics.groups_unverified += metrics.groups_unverified;
        merged.metrics.boards.extend(metrics.boards);
    }
    merged
}

impl ArbitrageEngine {
    /// Price verified, fresh groups and return raw surebets plus board metrics.
    ///
    /// Exact signature:
    /// `pub fn find_surebets(&self, groups: &[MatchGroup], settings:
    /// &PricingSettings, context: &PricingContext<'_>) -> PricingResult`.
    pub fn find_surebets(
        &self,
        groups: &[MatchGroup],
        settings: &PricingSettings,
        context: &PricingContext<'_>,
    ) -> PricingResult {
        let ttl = if settings.allow_past_kickoffs {
            context.capabilities.thresholds.live_odds_ttl_seconds
        } else {
            context.capabilities.thresholds.odds_ttl_seconds
        };
        let threads = std::thread::available_parallelism().map_or(1, |value| value.get());
        let mut result = if threads > 1 && groups.len() >= PARALLEL_PRICING_GROUPS {
            let chunk_size = groups.len().div_ceil(threads);
            let partials = std::thread::scope(|scope| {
                let handles = groups
                    .chunks(chunk_size)
                    .map(|chunk| {
                        scope.spawn(move || self.price_chunk(chunk, settings, context, ttl))
                    })
                    .collect::<Vec<_>>();
                handles
                    .into_iter()
                    .map(|handle| handle.join().expect("pricing chunk panicked"))
                    .collect::<Vec<_>>()
            });
            // Chunks are joined in group order, so the merged sequences and the
            // stable profit sort below match the single-threaded walk exactly.
            merge_pricing(partials)
        } else {
            let (surebets, metrics) = self.price_chunk(groups, settings, context, ttl);
            PricingResult {
                surebets,
                metrics,
                price_dropped: Vec::new(),
            }
        };

        result
            .surebets
            .sort_by(|left, right| right.profit_percent.total_cmp(&left.profit_percent));
        dedupe_surebet_ids(&mut result.surebets);
        result
    }

    /// Price one contiguous slice of groups: the single-group loop, unchanged.
    fn price_chunk(
        &self,
        groups: &[MatchGroup],
        settings: &PricingSettings,
        context: &PricingContext<'_>,
        ttl: i64,
    ) -> (Vec<Surebet>, ScanMetrics) {
        let mut result = PricingResult {
            metrics: ScanMetrics {
                groups_total: groups.len(),
                ..ScanMetrics::default()
            },
            ..PricingResult::default()
        };

        for group in groups {
            if group.status != "verified" {
                result.metrics.groups_unverified += 1;
                continue;
            }
            result.metrics.groups_verified += 1;

            let latest_kickoff = latest_kickoff(group);
            if !settings.allow_past_kickoffs
                && is_expired(
                    latest_kickoff,
                    context
                        .capabilities
                        .thresholds
                        .prematch_expiry_buffer_minutes,
                    context.now,
                )
            {
                result.metrics.groups_expired += 1;
                continue;
            }

            if group.matches.iter().any(|item| {
                fetched_age_seconds(item.fetched_at.as_deref(), context.now) > ttl as f64
            }) {
                result.metrics.groups_stale += 1;
                continue;
            }

            for (market_type, spec) in &context.capabilities.markets {
                if settings
                    .enabled_markets
                    .as_ref()
                    .is_some_and(|enabled| !enabled.contains(market_type))
                {
                    continue;
                }
                let candidate = match spec.family.as_str() {
                    "cross_partition" => self.check_cross_market(
                        group,
                        market_type,
                        settings,
                        context,
                        Some(&mut result.metrics),
                    ),
                    "total" | "handicap" if spec.labels.is_empty() => self.check_line_market(
                        group,
                        market_type,
                        settings,
                        context,
                        Some(&mut result.metrics),
                    ),
                    "fixed" | "total" if !spec.labels.is_empty() => self.check_fixed_market(
                        group,
                        market_type,
                        settings,
                        context,
                        Some(&mut result.metrics),
                    ),
                    _ => None,
                };
                if let Some(mut surebet) = candidate {
                    finalize_surebet(&mut surebet, group, settings, context);
                    result.surebets.push(surebet);
                }
            }
        }

        (result.surebets, result.metrics)
    }

    /// Evaluate a verified group without applying expiry, TTL, or profit
    /// filters. Optional labels/settlement/period pin verification to the exact
    /// cached bet.
    ///
    /// Exact signature:
    /// `pub fn evaluate_market(&self, group: &MatchGroup, market_type: &str,
    /// labels: Option<&[String]>, settlement: Option<&str>, period:
    /// Option<&str>, context: &PricingContext<'_>) -> Option<MarketEvaluation>`.
    pub fn evaluate_market(
        &self,
        group: &MatchGroup,
        market_type: &str,
        labels: Option<&[String]>,
        settlement: Option<&str>,
        period: Option<&str>,
        context: &PricingContext<'_>,
    ) -> Option<MarketEvaluation> {
        if group.status != "verified" {
            return None;
        }
        let capabilities = context.capabilities;
        let sport = capabilities
            .normalize_sport(&group.sport)
            .unwrap_or(group.sport.as_str());

        if let Some(labels) = labels.filter(|labels| !labels.is_empty()) {
            let source_types = cross_source_types(market_type, sport, capabilities)
                .unwrap_or_else(|| vec![market_type.to_owned()]);
            let wanted: BTreeSet<&str> = labels.iter().map(String::as_str).collect();
            let mut pinned: BookieOdds = IndexMap::new();
            for item in &group.matches {
                for market in priced_markets(item, sport, capabilities) {
                    if !source_types
                        .iter()
                        .any(|value| value == &market.market_type)
                    {
                        continue;
                    }
                    if settlement.is_some_and(|wanted| market_settlement(market) != wanted) {
                        continue;
                    }
                    if period.is_some_and(|wanted| market_period(market) != wanted) {
                        continue;
                    }
                    for odd in &market.odds {
                        if wanted.contains(odd.label.as_str()) && valid_price(odd.value) {
                            update_best_odd(
                                pinned.entry(item.bookmaker.clone()).or_default(),
                                &odd.label,
                                odd.value,
                            );
                        }
                    }
                }
            }
            let filtered = if sport == "football" {
                pinned
            } else {
                plausible_book_quotes(&pinned, labels)
            };
            return best_combination(&filtered, labels, context)
                .map(|best| evaluation_from_best(best, labels));
        }

        let spec = capabilities.market(market_type)?;
        match spec.family.as_str() {
            "cross_partition" => {
                let source_types = cross_source_types(market_type, sport, capabilities)?;
                let typed: Vec<(&str, &Market)> = group
                    .matches
                    .iter()
                    .flat_map(|item| {
                        priced_markets(item, sport, capabilities)
                            .into_iter()
                            .filter(|market| {
                                source_types
                                    .iter()
                                    .any(|value| value == &market.market_type)
                            })
                            .map(move |market| (item.bookmaker.as_str(), market))
                    })
                    .collect();
                let (settlement, period) = dominant_identity(&typed);
                let merged = collect_bookie_odds(
                    group,
                    &source_types,
                    &settlement,
                    &period,
                    None,
                    sport,
                    capabilities,
                );
                let mut best_overall: Option<(BestCombination, Vec<String>)> = None;
                for (_single, pair) in cross_partition_pairs(market_type, sport, capabilities)? {
                    if let Some(best) = best_combination(&merged, &pair, context) {
                        if best_overall
                            .as_ref()
                            .is_none_or(|(current, _)| best.total_implied < current.total_implied)
                        {
                            best_overall = Some((best, pair));
                        }
                    }
                }
                best_overall.map(|(best, labels)| evaluation_from_best(best, &labels))
            }
            "total" | "handicap" if spec.labels.is_empty() => {
                let settings = PricingSettings {
                    min_profit_percent: -100.0,
                    investment: capabilities.thresholds.default_investment,
                    allow_past_kickoffs: false,
                    enabled_markets: None,
                    mode: "prematch".to_owned(),
                };
                let surebet = self.check_line_market_with_cap(
                    group,
                    market_type,
                    &settings,
                    context,
                    f64::INFINITY,
                    None,
                )?;
                let odds: IndexMap<String, (String, f64)> = surebet
                    .stakes
                    .iter()
                    .map(|stake| {
                        (
                            stake.outcome_label.clone(),
                            (stake.bookmaker.clone(), stake.odds),
                        )
                    })
                    .collect();
                let margin = implied_sum(odds.values().map(|(_, value)| *value));
                let profit = (1.0 / margin - 1.0) * 100.0;
                Some(MarketEvaluation {
                    margin: py_round(margin, 4),
                    profit_percent: py_round(profit, 2),
                    odds: odds
                        .into_iter()
                        .map(|(label, (bookmaker, odds))| (label, EvaluatedLeg { bookmaker, odds }))
                        .collect(),
                })
            }
            "fixed" | "total" if !spec.labels.is_empty() => {
                let typed = typed_markets(group, market_type, sport, capabilities);
                let (settlement, period) = dominant_identity(&typed);
                let odds = collect_bookie_odds(
                    group,
                    &[market_type.to_owned()],
                    &settlement,
                    &period,
                    Some(&spec.labels),
                    sport,
                    capabilities,
                );
                let filtered = if sport == "football" {
                    odds
                } else {
                    plausible_book_quotes(&odds, &spec.labels)
                };
                let best = best_combination(&filtered, &spec.labels, context)?;
                Some(evaluation_from_best(best, &spec.labels))
            }
            _ => None,
        }
    }

    /// Find the best distinct-book, distinct-price-source combination.
    pub fn best_combination(
        bookie_odds: &BookieOdds,
        labels: &[String],
        context: &PricingContext<'_>,
    ) -> Option<BestCombination> {
        best_combination(bookie_odds, labels, context)
    }

    fn check_fixed_market(
        &self,
        group: &MatchGroup,
        market_type: &str,
        settings: &PricingSettings,
        context: &PricingContext<'_>,
        metrics: Option<&mut ScanMetrics>,
    ) -> Option<Surebet> {
        let capabilities = context.capabilities;
        let sport = capabilities
            .normalize_sport(&group.sport)
            .unwrap_or(group.sport.as_str());
        let labels = capabilities.market(market_type)?.labels.clone();
        if labels.is_empty() {
            return None;
        }
        let typed = typed_markets(group, market_type, sport, capabilities);
        let (settlement, period) = dominant_identity(&typed);
        let mut odds = collect_bookie_odds(
            group,
            &[market_type.to_owned()],
            &settlement,
            &period,
            Some(&labels),
            sport,
            capabilities,
        );
        if odds.len() < labels.len() {
            return None;
        }
        if sport != "football" {
            odds = consistent_book_quotes(&odds, &labels, context);
            odds = plausible_book_quotes(&odds, &labels);
        }
        let best = best_combination(&odds, &labels, context)?;
        let profit = profit_percent(best.total_implied);
        record_board(
            metrics,
            group,
            market_type,
            "",
            &period,
            &settlement,
            best.total_implied,
            profit,
            &best,
        );
        let supporting = complete_source_count(&odds, &labels, context);
        if too_good_for_two_sources(profit, &best, supporting, context)
            || profit < settings.min_profit_percent
            || profit > capabilities.thresholds.max_surebet_profit_percent
        {
            return None;
        }
        let mut surebet = make_surebet(
            group,
            market_type,
            &labels,
            &best,
            settings.investment,
            context,
            None,
        );
        for stake in &mut surebet.stakes {
            stake.settlement = settlement.clone();
            stake.period = period.clone();
        }
        Some(surebet)
    }

    fn check_line_market(
        &self,
        group: &MatchGroup,
        market_type: &str,
        settings: &PricingSettings,
        context: &PricingContext<'_>,
        metrics: Option<&mut ScanMetrics>,
    ) -> Option<Surebet> {
        self.check_line_market_with_cap(
            group,
            market_type,
            settings,
            context,
            context.capabilities.thresholds.max_surebet_profit_percent,
            metrics,
        )
    }

    fn check_line_market_with_cap(
        &self,
        group: &MatchGroup,
        market_type: &str,
        settings: &PricingSettings,
        context: &PricingContext<'_>,
        max_profit: f64,
        mut metrics: Option<&mut ScanMetrics>,
    ) -> Option<Surebet> {
        let capabilities = context.capabilities;
        let sport = capabilities
            .normalize_sport(&group.sport)
            .unwrap_or(group.sport.as_str());
        let typed = typed_markets(group, market_type, sport, capabilities);
        let (settlement, period) = dominant_identity(&typed);
        let odds = collect_bookie_odds(
            group,
            &[market_type.to_owned()],
            &settlement,
            &period,
            None,
            sport,
            capabilities,
        );
        if odds.len() < 2 {
            return None;
        }

        let mut lines: IndexMap<String, IndexMap<String, f64>> = IndexMap::new();
        for book_odds in odds.values() {
            for (label, value) in book_odds {
                let Some(line) = line_key(market_type, label, capabilities) else {
                    continue;
                };
                let bucket = lines.entry(line).or_default();
                bucket
                    .entry(label.clone())
                    .and_modify(|current| *current = (*current).max(*value))
                    .or_insert(*value);
            }
        }

        let mut best_overall: Option<(BestCombination, Vec<String>, String, usize)> = None;
        for (line, bucket) in lines {
            let labels = line_labels_with_capabilities(market_type, &line, capabilities)?;
            if labels.iter().any(|label| !bucket.contains_key(label)) {
                continue;
            }
            let mut restricted: BookieOdds = IndexMap::new();
            for (bookmaker, book_odds) in &odds {
                let selected: IndexMap<String, f64> = labels
                    .iter()
                    .filter_map(|label| book_odds.get(label).map(|value| (label.clone(), *value)))
                    .collect();
                if !selected.is_empty() {
                    restricted.insert(bookmaker.clone(), selected);
                }
            }
            if restricted.len() < 2 {
                continue;
            }
            if sport != "football" {
                restricted = consistent_book_quotes(&restricted, &labels, context);
                restricted = plausible_book_quotes(&restricted, &labels);
            }
            let Some(best) = best_combination(&restricted, &labels, context) else {
                continue;
            };
            let supporting = complete_source_count(&restricted, &labels, context);
            let profit = profit_percent(best.total_implied);
            record_board(
                metrics.as_deref_mut(),
                group,
                market_type,
                &line,
                &period,
                &settlement,
                best.total_implied,
                profit,
                &best,
            );
            if best_overall
                .as_ref()
                .is_none_or(|(current, _, _, _)| best.total_implied < current.total_implied)
            {
                best_overall = Some((best, labels, line, supporting));
            }
        }

        let (best, labels, line, supporting) = best_overall?;
        let profit = profit_percent(best.total_implied);
        if too_good_for_two_sources(profit, &best, supporting, context)
            || profit < settings.min_profit_percent
            || profit > max_profit
        {
            return None;
        }
        let mut surebet = make_surebet(
            group,
            market_type,
            &labels,
            &best,
            settings.investment,
            context,
            Some(&line),
        );
        for stake in &mut surebet.stakes {
            stake.settlement = settlement.clone();
            stake.period = period.clone();
        }
        Some(surebet)
    }

    fn check_cross_market(
        &self,
        group: &MatchGroup,
        market_type: &str,
        settings: &PricingSettings,
        context: &PricingContext<'_>,
        mut metrics: Option<&mut ScanMetrics>,
    ) -> Option<Surebet> {
        let capabilities = context.capabilities;
        let sport = capabilities
            .normalize_sport(&group.sport)
            .unwrap_or(group.sport.as_str());
        let source_types = cross_source_types(market_type, sport, capabilities)?;
        let typed: Vec<(&str, &Market)> = group
            .matches
            .iter()
            .flat_map(|item| {
                priced_markets(item, sport, capabilities)
                    .into_iter()
                    .filter(|market| {
                        source_types
                            .iter()
                            .any(|value| value == &market.market_type)
                    })
                    .map(move |market| (item.bookmaker.as_str(), market))
            })
            .collect();
        let (settlement, period) = dominant_identity(&typed);
        let merged = collect_bookie_odds(
            group,
            &source_types,
            &settlement,
            &period,
            None,
            sport,
            capabilities,
        );
        let mut best_overall: Option<(BestCombination, Vec<String>, String)> = None;
        for (single, pair) in cross_partition_pairs(market_type, sport, capabilities)? {
            let Some(best) = best_combination(&merged, &pair, context) else {
                continue;
            };
            let profit = profit_percent(best.total_implied);
            record_board(
                metrics.as_deref_mut(),
                group,
                market_type,
                &single,
                &period,
                &settlement,
                best.total_implied,
                profit,
                &best,
            );
            if best_overall
                .as_ref()
                .is_none_or(|(current, _, _)| best.total_implied < current.total_implied)
            {
                best_overall = Some((best, pair, single));
            }
        }
        let (best, labels, _) = best_overall?;
        let profit = profit_percent(best.total_implied);
        let supporting = typed
            .iter()
            .map(|(bookmaker, _)| context.price_source(bookmaker))
            .collect::<BTreeSet<_>>()
            .len();
        if too_good_for_two_sources(profit, &best, supporting, context)
            || profit < settings.min_profit_percent
            || profit > capabilities.thresholds.max_surebet_profit_percent
        {
            return None;
        }
        let mut surebet = make_surebet(
            group,
            market_type,
            &labels,
            &best,
            settings.investment,
            context,
            None,
        );
        for stake in &mut surebet.stakes {
            stake.settlement = settlement.clone();
            stake.period = period.clone();
        }
        Some(surebet)
    }
}

/// Python `sum(1 / odds)` in served-leg order.
pub fn implied_sum(odds: impl IntoIterator<Item = f64>) -> f64 {
    odds.into_iter()
        .fold(0.0, |total, value| total + 1.0 / value)
}

/// Profit percent before stake rounding.
pub fn exact_profit_percent(odds: impl IntoIterator<Item = f64>) -> f64 {
    let margin = implied_sum(odds);
    if !margin.is_finite() || margin <= 0.0 {
        return 0.0;
    }
    (1.0 / margin - 1.0) * 100.0
}

/// Round one stake using Python ties-to-even semantics.
pub fn round_stake(value: f64, rounding: &str) -> f64 {
    match rounding {
        "1" => py_round_int(value),
        "5" => py_round_int(value / 5.0) * 5.0,
        _ => py_round(value, 2),
    }
}

/// Proportional stakes, or the best floor/ceiling grid split for `1`/`5`.
/// The search intentionally preserves Python's operation and tie order.
pub fn rounded_stakes(odds: &[f64], investment: f64, rounding: &str) -> Vec<f64> {
    let margin = implied_sum(odds.iter().copied());
    if odds.is_empty() || !margin.is_finite() || margin <= 0.0 || !investment.is_finite() {
        return Vec::new();
    }
    let exact: Vec<f64> = odds
        .iter()
        .map(|price| investment * (1.0 / price) / margin)
        .collect();
    let step = match rounding {
        "1" => 1.0,
        "5" => 5.0,
        _ => return exact.into_iter().map(|value| py_round(value, 2)).collect(),
    };
    if odds.len() > 12 {
        return exact
            .into_iter()
            .map(|value| round_stake(value, rounding).max(step))
            .collect();
    }

    let choices: Vec<Vec<f64>> = exact
        .iter()
        .map(|value| {
            let low = (value / step).floor() * step;
            let high = (value / step).ceil() * step;
            let low = low.max(step);
            let high = high.max(step);
            if low == high {
                vec![low]
            } else {
                vec![low, high]
            }
        })
        .collect();
    let mut split = vec![0.0; odds.len()];
    let mut best_key: Option<(f64, f64, f64)> = None;
    let mut best_split: Vec<f64> = Vec::new();
    search_rounding(
        &choices,
        0,
        &mut split,
        odds,
        investment,
        &mut best_key,
        &mut best_split,
    );
    best_split
}

fn search_rounding(
    choices: &[Vec<f64>],
    index: usize,
    split: &mut [f64],
    odds: &[f64],
    investment: f64,
    best_key: &mut Option<(f64, f64, f64)>,
    best_split: &mut Vec<f64>,
) {
    if index == choices.len() {
        let total = split.iter().fold(0.0, |sum, value| sum + value);
        let worst = split
            .iter()
            .zip(odds)
            .map(|(stake, odds)| stake * odds)
            .fold(f64::INFINITY, f64::min);
        let key = (worst / total - 1.0, -(total - investment).abs(), -total);
        if best_key.is_none_or(|previous| key > previous) {
            *best_key = Some(key);
            *best_split = split.to_vec();
        }
        return;
    }
    for value in &choices[index] {
        split[index] = *value;
        search_rounding(
            choices,
            index + 1,
            split,
            odds,
            investment,
            best_key,
            best_split,
        );
    }
}

/// Payout for an explicitly settled leg.
pub fn leg_payout(result: &str, stake: f64, odds: f64) -> f64 {
    match result {
        "won" => stake * odds,
        "half_won" => stake * odds / 2.0 + stake / 2.0,
        "half_lost" => stake / 2.0,
        "void" => stake,
        _ => 0.0,
    }
}

fn settled_return(stake: f64, odds: f64, adjusted_margin: f64) -> f64 {
    let scaled = adjusted_margin * 4.0;
    if !scaled.is_finite() {
        return 0.0;
    }
    match py_round_int(scaled) as i64 {
        quarter if quarter >= 2 => stake * odds,
        1 => stake * odds / 2.0 + stake / 2.0,
        0 => stake,
        -1 => stake / 2.0,
        _ => 0.0,
    }
}

#[derive(Debug, Clone)]
struct ReturnRow {
    label: String,
    amount: f64,
    odds: f64,
}

fn return_rows(stakes: &[SurebetStake]) -> Vec<ReturnRow> {
    stakes
        .iter()
        .filter_map(|stake| {
            if !stake.odds.is_finite() || stake.odds <= 0.0 {
                return None;
            }
            let amount = if stake.stake.is_finite() {
                stake.stake
            } else {
                0.0
            };
            if amount < 0.0 {
                return None;
            }
            Some(ReturnRow {
                label: stake.outcome_label.clone(),
                amount,
                odds: stake.odds,
            })
        })
        .collect()
}

fn fallback_returns(rows: &[ReturnRow]) -> Vec<f64> {
    if rows.is_empty() {
        vec![0.0]
    } else {
        vec![rows
            .iter()
            .map(|row| row.amount * row.odds)
            .fold(f64::INFINITY, f64::min)]
    }
}

fn total_leg(label: &str, fallback_line: Option<f64>) -> Option<(&str, f64)> {
    let trimmed = label.trim();
    let low = trimmed.to_lowercase();
    let rest = if low.starts_with("over") {
        &trimmed[4..]
    } else if low.starts_with("under") {
        &trimmed[5..]
    } else {
        return None;
    };
    let line = rest.trim().parse::<f64>().ok().filter(|v| v.is_finite());
    let line = line.or(fallback_line)?;
    Some((
        if low.starts_with("over") {
            "over"
        } else {
            "under"
        },
        line,
    ))
}

fn handicap_leg(label: &str, fallback_line: Option<f64>) -> Option<(String, f64)> {
    if let Some((side, line)) = parse_ah_label(label) {
        if line.is_finite() {
            return Some((side.to_owned(), line));
        }
    }
    let side = label.trim();
    if side == "1" || side == "2" {
        let line = fallback_line?;
        return Some((side.to_owned(), if side == "1" { line } else { -line }));
    }
    None
}

/// Settlement-aware returns for every integer result around a total/handicap
/// line. Unknown or non-line families keep the decisive-outcome minimum.
pub fn outcome_returns(
    market_type: &str,
    line: Option<f64>,
    stakes: &[SurebetStake],
    capabilities: &Capabilities,
) -> Vec<f64> {
    let rows = return_rows(stakes);
    if rows.is_empty() {
        return vec![0.0];
    }
    let Some(spec) = capabilities.market(market_type) else {
        return fallback_returns(&rows);
    };
    let canonical = line.filter(|value| value.is_finite());
    if spec.family == "total" {
        let Some(legs): Option<Vec<(&str, f64, f64, f64)>> = rows
            .iter()
            .map(|row| {
                let (side, line) = total_leg(&row.label, canonical)?;
                Some((side, line, row.amount, row.odds))
            })
            .collect()
        else {
            return fallback_returns(&rows);
        };
        let minimum = legs.iter().map(|leg| leg.1).fold(f64::INFINITY, f64::min);
        let maximum = legs
            .iter()
            .map(|leg| leg.1)
            .fold(f64::NEG_INFINITY, f64::max);
        let low = (minimum.floor() as i64 - 2).max(0);
        let high = maximum.ceil() as i64 + 2;
        if high.saturating_sub(low) > 1_000_000 {
            return fallback_returns(&rows);
        }
        let mut returns = Vec::with_capacity((high - low + 1) as usize);
        for total in low..=high {
            let mut total_return = 0.0;
            for (side, leg_line, amount, odds) in &legs {
                let adjusted = if *side == "over" {
                    total as f64 - leg_line
                } else {
                    leg_line - total as f64
                };
                total_return += settled_return(*amount, *odds, adjusted);
            }
            returns.push(total_return);
        }
        return returns;
    }
    if spec.family == "handicap" {
        let Some(legs) = rows
            .iter()
            .map(|row| {
                let (side, line) = handicap_leg(&row.label, canonical)?;
                Some((side, line, row.amount, row.odds))
            })
            .collect::<Option<Vec<(String, f64, f64, f64)>>>()
        else {
            return fallback_returns(&rows);
        };
        let minimum = legs.iter().map(|leg| leg.1).fold(f64::INFINITY, f64::min);
        let maximum = legs
            .iter()
            .map(|leg| leg.1)
            .fold(f64::NEG_INFINITY, f64::max);
        let low = minimum.floor() as i64 - 2;
        let high = maximum.ceil() as i64 + 2;
        if high.saturating_sub(low) > 1_000_000 {
            return fallback_returns(&rows);
        }
        let mut returns = Vec::with_capacity((high - low + 1) as usize);
        for margin in low..=high {
            let mut total_return = 0.0;
            for (side, leg_line, amount, odds) in &legs {
                let adjusted = if side == "1" {
                    margin as f64 + leg_line
                } else {
                    -(margin as f64) + leg_line
                };
                total_return += settled_return(*amount, *odds, adjusted);
            }
            returns.push(total_return);
        }
        return returns;
    }
    fallback_returns(&rows)
}

/// Exact versus realized profit for the served, rounded stakes.
pub fn rounding_summary(
    stakes: &[SurebetStake],
    investment: Option<f64>,
    rounding: &str,
    capabilities: &Capabilities,
) -> RoundingSummary {
    let rows: Vec<&SurebetStake> = stakes
        .iter()
        .filter(|stake| stake.odds.is_finite() && stake.odds > 0.0)
        .collect();
    let odds: Vec<f64> = rows.iter().map(|row| row.odds).collect();
    let amounts: Vec<f64> = rows
        .iter()
        .map(|row| {
            if row.stake.is_finite() {
                row.stake
            } else {
                0.0
            }
        })
        .collect();
    let margin = implied_sum(odds.iter().copied());
    let stake_total = amounts.iter().fold(0.0, |sum, value| sum + value);
    let exact_base = investment.unwrap_or(stake_total);
    let exact_return = if margin.is_finite() && margin > 0.0 {
        exact_base / margin
    } else {
        0.0
    };
    let exact_profit = exact_return - exact_base;
    let exact_percent = if exact_base != 0.0 {
        (exact_return / exact_base - 1.0) * 100.0
    } else {
        0.0
    };
    let mut worst_return = if amounts.is_empty() {
        0.0
    } else {
        amounts
            .iter()
            .zip(&odds)
            .map(|(amount, odds)| amount * odds)
            .fold(f64::INFINITY, f64::min)
    };
    let mut settlement_shortfall = 0.0;
    let market_type = rows
        .iter()
        .find_map(|row| (!row.market_type.is_empty()).then_some(row.market_type.as_str()))
        .unwrap_or_default();
    if !market_type.is_empty() {
        let line = rows.iter().find_map(|row| parse_finite(&row.line));
        let returns = outcome_returns(market_type, line, stakes, capabilities);
        if let Some(settled_worst) = returns
            .iter()
            .copied()
            .fold(None, |best: Option<f64>, value| {
                Some(best.map_or(value, |previous| previous.min(value)))
            })
        {
            settlement_shortfall = (worst_return - settled_worst).max(0.0);
            worst_return = settled_worst;
        }
    }
    let realized_profit = worst_return - stake_total;
    let realized_percent = if stake_total != 0.0 {
        (worst_return / stake_total - 1.0) * 100.0
    } else {
        0.0
    };
    RoundingSummary {
        stake_total: py_round(stake_total, 2),
        exact_return: py_round(exact_return, 2),
        exact_profit: py_round(exact_profit, 2),
        exact_profit_percent: py_round(exact_percent, 4),
        worst_case_return: py_round(worst_return, 2),
        settlement_shortfall: py_round(settlement_shortfall, 2),
        realized_profit: py_round(realized_profit, 2),
        realized_profit_percent: py_round(realized_percent, 4),
        rounding_loss: py_round(exact_profit - realized_profit, 2),
        rounding: rounding.to_owned(),
    }
}

/// Compact Python `g` formatting used by Asian-handicap labels (six
/// significant digits, scientific notation outside the usual range).
pub fn ah_line_fmt(value: f64) -> String {
    if value == 0.0 {
        return "0".to_owned();
    }
    if !value.is_finite() {
        return if value.is_nan() { "nan" } else { "inf" }.to_owned();
    }
    let absolute = value.abs();
    let scientific = format!("{absolute:.5e}");
    let (mantissa, exponent_text) = scientific.split_once('e').unwrap_or(("0", "0"));
    let exponent: i32 = exponent_text.parse().unwrap_or_default();
    if !(-4..6).contains(&exponent) {
        let mantissa = mantissa.trim_end_matches('0').trim_end_matches('.');
        format!("{mantissa}e{exponent:+03}")
    } else {
        let decimals = (5 - exponent).max(0) as usize;
        let rendered = format!("{absolute:.decimals$}");
        trim_fixed_decimal(&rendered)
    }
}

fn trim_fixed_decimal(value: &str) -> String {
    if value.contains('.') {
        value.trim_end_matches('0').trim_end_matches('.').to_owned()
    } else {
        value.to_owned()
    }
}

/// Build a canonical `<side> <signed line>` Asian-handicap label.
pub fn ah_label(side: &str, line: f64) -> String {
    if line == 0.0 {
        format!("{side} 0")
    } else {
        format!(
            "{side} {}{}",
            if line < 0.0 { '-' } else { '+' },
            ah_line_fmt(line)
        )
    }
}

/// Parse a canonical Asian-handicap label into the backed side and its line.
pub fn parse_ah_label(label: &str) -> Option<(&str, f64)> {
    let parts: Vec<&str> = label.split_whitespace().collect();
    if parts.len() != 2 || (parts[0] != "1" && parts[0] != "2") {
        return None;
    }
    parts[1].parse::<f64>().ok().map(|line| (parts[0], line))
}

/// Flip the team index while retaining the backed side's signed handicap.
pub fn flip_ah_label(label: &str) -> String {
    match parse_ah_label(label) {
        Some(("1", line)) => ah_label("2", line),
        Some(("2", line)) => ah_label("1", line),
        _ => label.to_owned(),
    }
}

/// Stable event identity: lexicographically first Betradar id when present,
/// otherwise sport + canonical fixture + league + kickoff minute.
pub fn event_identity(group: &MatchGroup) -> String {
    let ids: BTreeSet<&str> = group
        .matches
        .iter()
        .map(|item| item.betradar_id.as_str())
        .filter(|id| !id.is_empty())
        .collect();
    if let Some(id) = ids.iter().next() {
        return format!("betradar:{id}");
    }
    let kickoff = group
        .kickoff
        .as_deref()
        .and_then(|value| python_datetime_iso(value, true))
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

/// Stable surebet identity. Prices, stakes, and profit are intentionally absent;
/// book, outcome, line, settlement, and period are not.
pub fn surebet_identity(surebet: &Surebet) -> String {
    let mut legs: Vec<[String; 5]> = surebet
        .stakes
        .iter()
        .map(|stake| {
            [
                stake.bookmaker.clone(),
                stake.outcome_label.clone(),
                stake.line.clone(),
                stake.settlement.clone(),
                stake.period.clone(),
            ]
        })
        .collect();
    legs.sort();
    let raw = json!([surebet.event_key, surebet.market_type, legs]).to_string();
    let digest = Sha256::digest(raw.as_bytes());
    hex::encode(digest)[..12].to_owned()
}

/// Stable key for one event/market/line/period/settlement board.
pub fn board_key(board: &BoardObservation) -> String {
    [
        board.event_key.as_str(),
        board.market_type.as_str(),
        board.line.as_str(),
        board.period.as_str(),
        board.settlement.as_str(),
    ]
    .join("|")
}

/// One lowest-margin board per key in the inclusive near-miss band, best first.
/// Rows intentionally contain no odds, stakes, destinations, or links.
pub fn near_misses(boards: &[BoardObservation], low: f64, high: f64, limit: usize) -> Vec<Value> {
    let mut best: BTreeMap<String, &BoardObservation> = BTreeMap::new();
    for board in boards {
        if !(low <= board.margin && board.margin <= high) {
            continue;
        }
        let key = board_key(board);
        if best
            .get(&key)
            .is_none_or(|current| board.margin < current.margin)
        {
            best.insert(key, board);
        }
    }
    let mut ordered: Vec<&BoardObservation> = best.into_values().collect();
    ordered.sort_by(|left, right| {
        left.margin
            .total_cmp(&right.margin)
            .then_with(|| left.event_key.cmp(&right.event_key))
            .then_with(|| left.market_type.cmp(&right.market_type))
            .then_with(|| left.line.cmp(&right.line))
    });
    ordered
        .into_iter()
        .take(limit)
        .map(|board| {
            json!({
                "event_key": board.event_key,
                "home_team": board.home_team,
                "away_team": board.away_team,
                "league": board.league,
                "kickoff": board.kickoff,
                "sport": board.sport,
                "market_type": board.market_type,
                "line": board.line,
                "period": board.period,
                "settlement": board.settlement,
                "margin": py_round(board.margin, 4),
                "bookmakers": board.bookmakers,
            })
        })
        .collect()
}

/// Compact denominator report for one completed pricing pass.
pub fn summarize_scan(
    metrics: &ScanMetrics,
    surebets: &[Surebet],
    price_dropped: &[PriceDrop],
    mode: &str,
    scan_time: f64,
    floor_profit_percent: f64,
) -> Value {
    let margins: Vec<f64> = metrics.boards.iter().map(|board| board.margin).collect();
    let profits: Vec<f64> = metrics
        .boards
        .iter()
        .map(|board| board.profit_percent)
        .collect();
    let crossed = profits.iter().filter(|profit| **profit > 0.0).count();
    let crossed_above_floor = profits
        .iter()
        .filter(|profit| **profit >= floor_profit_percent)
        .count();
    let actionable = surebets.len();
    let boards = metrics.boards.len();
    let mut summary = json!({
        "mode": mode,
        "scan_time": format_naive_iso(scan_time),
        "floor_profit_percent": floor_profit_percent,
        "groups": {
            "total": metrics.groups_total,
            "verified": metrics.groups_verified,
            "stale": metrics.groups_stale,
            "expired": metrics.groups_expired,
            "unverified": metrics.groups_unverified,
        },
        "boards": boards,
        "crossed": crossed,
        "crossed_above_floor": crossed_above_floor,
        "actionable": actionable,
        "price_guard_dropped": price_dropped.len(),
        "crossing_rate_percent": rate_percent(crossed, boards),
        "floor_crossing_rate_percent": rate_percent(crossed_above_floor, boards),
        "actionable_rate_percent": rate_percent(actionable, boards),
        "median_margin": margins.is_empty().then(|| median(&margins).map(|v| py_round(v, 4))),
        "best_margin": margins.iter().copied().min_by(f64::total_cmp).map(|v| py_round(v, 4)),
        "median_profit_percent": profits.is_empty().then(|| median(&profits).map(|v| py_round(v, 2))),
        "best_profit_percent": profits.iter().copied().max_by(f64::total_cmp).map(|v| py_round(v, 2)),
    });
    let reason = if actionable > 0 {
        "actionable"
    } else if boards == 0 {
        if metrics.groups_stale > 0 {
            "stale_data"
        } else if metrics.groups_expired > 0 {
            "expired_data"
        } else if metrics.groups_total > 0 && metrics.groups_unverified == metrics.groups_total {
            "unverified_data"
        } else {
            "no_priced_boards"
        }
    } else if crossed == 0 {
        "no_crossing"
    } else if crossed_above_floor == 0 {
        "crossing_below_floor"
    } else {
        "crossing_guarded"
    };
    summary["zero_result_reason"] = Value::String(reason.to_owned());
    summary
}

fn rate_percent(numerator: usize, denominator: usize) -> Value {
    if denominator == 0 {
        Value::Null
    } else {
        json!(py_round(numerator as f64 / denominator as f64 * 100.0, 2))
    }
}

fn median(values: &[f64]) -> Option<f64> {
    if values.is_empty() {
        return None;
    }
    let mut ordered = values.to_vec();
    ordered.sort_by(f64::total_cmp);
    let middle = ordered.len() / 2;
    Some(if ordered.len() % 2 == 0 {
        (ordered[middle - 1] + ordered[middle]) / 2.0
    } else {
        ordered[middle]
    })
}

/// Required complete labels and winner count for consensus/devigging.
pub fn complete_market_spec(
    market_type: &str,
    capabilities: &Capabilities,
) -> Option<(BTreeSet<String>, usize)> {
    let spec = capabilities.market(market_type)?;
    if spec.labels.is_empty() {
        return None;
    }
    let winners = if spec.family == "cross_partition" {
        2
    } else {
        1
    };
    Some((spec.labels.iter().cloned().collect(), winners))
}

/// Remove the complete market's overround, or return `None` for an incomplete
/// or non-finite set. This mirrors `engine.market_consensus.devigged`.
pub fn devigged(market: &Market, capabilities: &Capabilities) -> Option<IndexMap<String, f64>> {
    let (labels, winners) = complete_market_spec(&market.market_type, capabilities)?;
    let mut odds: IndexMap<String, f64> = IndexMap::new();
    for odd in &market.odds {
        odds.insert(odd.label.clone(), odd.value);
    }
    if odds.len() != labels.len()
        || odds.keys().any(|label| !labels.contains(label))
        || odds
            .values()
            .any(|value| !value.is_finite() || *value < 1.01)
    {
        return None;
    }
    let total = odds.values().fold(0.0, |sum, value| sum + 1.0 / value);
    if !total.is_finite() || total <= 0.0 {
        return None;
    }
    Some(
        odds.into_iter()
            .map(|(label, value)| (label, (1.0 / value) / total * winners as f64))
            .collect(),
    )
}

/// Compare a candidate's devigged probabilities with independent peer books.
pub fn compare_market_consensus(
    candidate: &Market,
    others: &[Market],
    threshold: f64,
    min_other_books: usize,
    capabilities: &Capabilities,
) -> ConsensusResult {
    let Some(candidate_probs) = devigged(candidate, capabilities) else {
        return ConsensusResult {
            status: "insufficient_evidence".to_owned(),
            market_type: candidate.market_type.clone(),
            compared_books: 0,
            gaps: Vec::new(),
            evidence: "candidate set incomplete".to_owned(),
        };
    };
    let reference: Vec<IndexMap<String, f64>> = others
        .iter()
        .filter(|market| market.market_type == candidate.market_type)
        .filter_map(|market| devigged(market, capabilities))
        .filter(|probs| {
            probs.keys().cloned().collect::<BTreeSet<_>>()
                == candidate_probs.keys().cloned().collect::<BTreeSet<_>>()
        })
        .collect();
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
        let peers: Vec<f64> = reference
            .iter()
            .filter_map(|probs| probs.get(&label).copied())
            .collect();
        let peer_median = median(&peers).unwrap_or(0.0);
        let gap = probability - peer_median;
        if gap.abs() > threshold {
            gaps.push(ConsensusGap {
                label,
                prob: py_round(probability, 4),
                median_others: py_round(peer_median, 4),
                gap: py_round(gap, 4),
            });
        }
    }
    let status = if gaps.is_empty() {
        "accepted"
    } else {
        "outlier"
    };
    let evidence = if gaps.is_empty() {
        format!(
            "all outcomes within {threshold} of {} books",
            reference.len()
        )
    } else {
        format!("{} outcome(s) outside {threshold}", gaps.len())
    };
    ConsensusResult {
        status: status.to_owned(),
        market_type: candidate.market_type.clone(),
        compared_books: reference.len(),
        gaps,
        evidence,
    }
}

fn evaluation_from_best(best: BestCombination, _labels: &[String]) -> MarketEvaluation {
    let profit = profit_percent(best.total_implied);
    MarketEvaluation {
        margin: py_round(best.total_implied, 4),
        profit_percent: py_round(profit, 2),
        odds: best
            .odds_map
            .into_iter()
            .map(|(label, (bookmaker, odds))| (label, EvaluatedLeg { bookmaker, odds }))
            .collect(),
    }
}

fn make_surebet(
    group: &MatchGroup,
    market_type: &str,
    labels: &[String],
    best: &BestCombination,
    investment: f64,
    context: &PricingContext<'_>,
    line: Option<&str>,
) -> Surebet {
    let mut stakes = calculate_stakes(best, labels, investment);
    if let Some(line) = line {
        for stake in &mut stakes {
            stake.market_type = market_type.to_owned();
            stake.line = line.to_owned();
        }
    }
    let realized = rounding_summary(&stakes, Some(investment), "exact", context.capabilities);
    let profit = profit_percent(best.total_implied);
    Surebet {
        id: String::new(),
        sport: group.sport.clone(),
        home_team: group.canonical_home.clone(),
        away_team: group.canonical_away.clone(),
        league: group.league.clone(),
        kickoff: group.kickoff.clone(),
        market_type: market_type.to_owned(),
        profit_percent: py_round(profit, 2),
        total_margin: py_round(best.total_implied, 4),
        raw_margin: best.total_implied,
        realized: Some(realized),
        stakes,
        listings: BTreeMap::new(),
        evidence: Vec::new(),
        event_key: String::new(),
        odds_fetched_at: None,
        odds_source_updated_at: None,
        found_at: format_naive_iso(context.now),
        first_seen_at: None,
    }
}

/// Calculate the engine's cent-rounded stakes in required-label order.
pub fn calculate_stakes(
    best: &BestCombination,
    labels: &[String],
    investment: f64,
) -> Vec<SurebetStake> {
    labels
        .iter()
        .map(|label| {
            let (bookmaker, odds) = best
                .odds_map
                .get(label)
                .expect("best combination has every label");
            let implied_prob = 1.0 / odds;
            let stake = investment * (implied_prob / best.total_implied);
            SurebetStake {
                bookmaker: bookmaker.clone(),
                outcome_label: label.clone(),
                odds: *odds,
                stake: py_round(stake, 2),
                potential_return: py_round(stake * odds, 2),
                market_type: String::new(),
                selection: String::new(),
                line: String::new(),
                settlement: String::new(),
                period: String::new(),
                fetched_at: None,
                source_updated_at: None,
                destination: None,
                event_id: String::new(),
            }
        })
        .collect()
}

fn finalize_surebet(
    surebet: &mut Surebet,
    group: &MatchGroup,
    settings: &PricingSettings,
    context: &PricingContext<'_>,
) {
    for item in &group.matches {
        surebet.listings.insert(
            item.bookmaker.clone(),
            json!({
                "home": if item.home_team_source.is_empty() { &item.home_team } else { &item.home_team_source },
                "away": if item.away_team_source.is_empty() { &item.away_team } else { &item.away_team_source },
                "league": item.league,
                "kickoff": item.kickoff.as_deref().and_then(|value| python_datetime_iso(value, false)).unwrap_or_default(),
            })
            .as_object()
            .cloned()
            .unwrap_or_default(),
        );
    }
    surebet.evidence = evidence_summary(&group.evidence);
    surebet.event_key = event_identity(group);
    surebet.odds_fetched_at = oldest(
        group
            .matches
            .iter()
            .filter_map(|item| item.fetched_at.as_deref()),
    );
    surebet.odds_source_updated_at = oldest(group.matches.iter().flat_map(source_updated_values));

    let mut fetch_by_book: BTreeMap<String, (f64, String)> = BTreeMap::new();
    let mut source_by_book: BTreeMap<String, (f64, String)> = BTreeMap::new();
    let mut ids_by_book: BTreeMap<String, String> = BTreeMap::new();
    let mut ambiguous_ids: BTreeSet<String> = BTreeSet::new();
    for item in &group.matches {
        if let Some(epoch) = item.fetched_at.as_deref().and_then(parse_timestamp) {
            fetch_by_book
                .entry(item.bookmaker.clone())
                .and_modify(|current| {
                    if epoch < current.0 {
                        *current = (epoch, format_naive_iso(epoch));
                    }
                })
                .or_insert_with(|| (epoch, format_naive_iso(epoch)));
        }
        let source_times: Vec<f64> = source_updated_values(item)
            .into_iter()
            .filter_map(parse_timestamp)
            .collect();
        if let Some(epoch) = source_times.into_iter().min_by(f64::total_cmp) {
            source_by_book
                .entry(item.bookmaker.clone())
                .and_modify(|current| {
                    if epoch < current.0 {
                        *current = (epoch, format_naive_iso(epoch));
                    }
                })
                .or_insert_with(|| (epoch, format_naive_iso(epoch)));
        }
        if !item.event_id.is_empty() {
            match ids_by_book.get(&item.bookmaker) {
                None => {
                    ids_by_book.insert(item.bookmaker.clone(), item.event_id.clone());
                }
                Some(current) if current != &item.event_id => {
                    ambiguous_ids.insert(item.bookmaker.clone());
                }
                Some(_) => {}
            }
        }
    }
    for stake in &mut surebet.stakes {
        stake.fetched_at = fetch_by_book
            .get(&stake.bookmaker)
            .map(|(_, text)| text.clone());
        stake.source_updated_at = source_by_book
            .get(&stake.bookmaker)
            .map(|(_, text)| text.clone());
        stake.event_id = if ambiguous_ids.contains(&stake.bookmaker) {
            String::new()
        } else {
            ids_by_book
                .get(&stake.bookmaker)
                .cloned()
                .unwrap_or_default()
        };
    }

    let empty_coverage = Value::Object(Map::new());
    attach_destinations_with_coverage(
        surebet,
        group,
        &settings.mode,
        context.coverage.unwrap_or(&empty_coverage),
        context.capabilities,
    );
    surebet.id = surebet_identity(surebet);
}

fn evidence_summary(evidence: &[MatchEvidence]) -> Vec<String> {
    let texts = [
        ("exact", "teams match exactly"),
        ("swapped", "teams match with home/away reversed"),
        (
            "allowlisted_alias",
            "a team spelling was approved in review",
        ),
        (
            "league_unmapped_teams_exact",
            "league named differently, settled by exact teams and kickoff",
        ),
        ("verified_link", "event link proven by a browser check"),
        ("no_event_link", "book has no per-event page (declared)"),
    ];
    let mut lines: Vec<String> = Vec::new();
    for item in evidence {
        let mut text = texts
            .iter()
            .find_map(|(reason, text)| (*reason == item.reason).then_some(*text))
            .map(str::to_owned);
        if item.rule == "league_identity" && item.reason.is_empty() && item.confidence >= 1.0 {
            text = Some("same league".to_owned());
        }
        if item.rule == "kickoff" {
            if let Some(delta) = item.kickoff_delta_minutes {
                text = Some(if delta < 1.0 {
                    "same kickoff".to_owned()
                } else {
                    format!("kickoffs {} min apart", py_round_int(delta))
                });
            }
        }
        if let Some(text) = text {
            if !lines.contains(&text) {
                lines.push(text);
            }
        }
    }
    lines
}

fn dedupe_surebet_ids(surebets: &mut [Surebet]) {
    let mut seen: BTreeMap<String, usize> = BTreeMap::new();
    for surebet in surebets {
        let base = surebet.id.clone();
        let count = seen.entry(base.clone()).or_insert(0);
        *count += 1;
        if *count > 1 {
            surebet.id = format!("{base}-{count}");
        }
    }
}

fn valid_price(value: f64) -> bool {
    value.is_finite() && value > 1.0
}

fn market_settlement(market: &Market) -> &str {
    if market.settlement.is_empty() {
        "full_time"
    } else {
        &market.settlement
    }
}

fn market_period(market: &Market) -> &str {
    if market.period.is_empty() {
        "full_time"
    } else {
        &market.period
    }
}

fn priced_markets<'a>(
    item: &'a Match,
    sport: &str,
    capabilities: &Capabilities,
) -> Vec<&'a Market> {
    let markets: Vec<&Market> = item
        .markets
        .iter()
        .filter(|market| {
            !market.stale_price
                && !market.odds.iter().any(|odd| odd.stale_price)
                && market.odds.iter().all(|odd| odd.value.is_finite())
        })
        .collect();
    let mut seen: IndexMap<String, BTreeSet<String>> = IndexMap::new();
    let mut ambiguous: BTreeSet<String> = BTreeSet::new();
    let winner_labels = capabilities
        .sport(sport)
        .map(|spec| spec.winner_labels.as_slice())
        .unwrap_or(&[]);
    for market in &markets {
        let Some(spec) = capabilities.market(&market.market_type) else {
            continue;
        };
        let line_embedded =
            matches!(spec.family.as_str(), "total" | "handicap") && spec.labels.is_empty();
        let winner_market = spec.family == "fixed"
            && ((!winner_labels.is_empty() && spec.labels == winner_labels)
                || (winner_labels.is_empty()
                    && !spec.labels.is_empty()
                    && spec
                        .labels
                        .iter()
                        .all(|label| label == "1" || label == "X" || label == "2")
                    && spec.settlement
                        != capabilities
                            .sport(sport)
                            .map(|sport_spec| sport_spec.settlement.as_str())
                            .unwrap_or("full_time")));
        if line_embedded || winner_market {
            continue;
        }
        let labels: BTreeSet<String> = market.odds.iter().map(|odd| odd.label.clone()).collect();
        let quoted = seen.entry(market.market_type.clone()).or_default();
        if quoted.intersection(&labels).next().is_some() {
            ambiguous.insert(market.market_type.clone());
        }
        quoted.extend(labels);
    }
    markets
        .into_iter()
        .filter(|market| !ambiguous.contains(&market.market_type))
        .collect()
}

fn typed_markets<'a>(
    group: &'a MatchGroup,
    market_type: &str,
    sport: &str,
    capabilities: &Capabilities,
) -> Vec<(&'a str, &'a Market)> {
    group
        .matches
        .iter()
        .flat_map(|item| {
            priced_markets(item, sport, capabilities)
                .into_iter()
                .filter(|market| market.market_type == market_type)
                .map(move |market| (item.bookmaker.as_str(), market))
        })
        .collect()
}

fn dominant_identity(typed: &[(&str, &Market)]) -> (String, String) {
    let mut settlements: BTreeMap<String, BTreeSet<&str>> = BTreeMap::new();
    for (bookmaker, market) in typed {
        settlements
            .entry(market_settlement(market).to_owned())
            .or_default()
            .insert(bookmaker);
    }
    let settlement = settlements
        .iter()
        .max_by(|(left_name, left), (right_name, right)| {
            left.len()
                .cmp(&right.len())
                .then_with(|| right_name.cmp(left_name))
        })
        .map(|(name, _)| name.clone())
        .unwrap_or_else(|| "full_time".to_owned());
    let mut periods: BTreeMap<String, usize> = BTreeMap::new();
    for (_, market) in typed {
        if market_settlement(market) == settlement {
            *periods.entry(market_period(market).to_owned()).or_default() += 1;
        }
    }
    let period = periods
        .iter()
        .max_by(|(left_name, left), (right_name, right)| {
            left.cmp(right).then_with(|| right_name.cmp(left_name))
        })
        .map(|(name, _)| name.clone())
        .unwrap_or_else(|| "full_time".to_owned());
    (settlement, period)
}

fn update_best_odd(book: &mut IndexMap<String, f64>, label: &str, value: f64) {
    book.entry(label.to_owned())
        .and_modify(|current| *current = current.max(value))
        .or_insert(value);
}

fn collect_bookie_odds(
    group: &MatchGroup,
    market_types: &[String],
    settlement: &str,
    period: &str,
    labels: Option<&[String]>,
    sport: &str,
    capabilities: &Capabilities,
) -> BookieOdds {
    let wanted = labels.map(|labels| labels.iter().cloned().collect::<BTreeSet<_>>());
    let mut odds: BookieOdds = IndexMap::new();
    for item in &group.matches {
        for market in priced_markets(item, sport, capabilities) {
            if !market_types
                .iter()
                .any(|value| value == &market.market_type)
                || market_settlement(market) != settlement
                || market_period(market) != period
            {
                continue;
            }
            for odd in &market.odds {
                if !valid_price(odd.value)
                    || wanted
                        .as_ref()
                        .is_some_and(|wanted| !wanted.contains(&odd.label))
                {
                    continue;
                }
                update_best_odd(
                    odds.entry(item.bookmaker.clone()).or_default(),
                    &odd.label,
                    odd.value,
                );
            }
        }
    }
    odds
}

fn best_combination(
    bookie_odds: &BookieOdds,
    labels: &[String],
    context: &PricingContext<'_>,
) -> Option<BestCombination> {
    let books: Vec<&str> = bookie_odds.keys().map(String::as_str).collect();
    if books.len() < labels.len() || labels.is_empty() {
        return None;
    }
    let mut chosen = Vec::with_capacity(labels.len());
    let mut used_books = BTreeSet::new();
    let mut used_sources = BTreeSet::new();
    let mut best_implied = 999.0;
    let mut best_map: Option<IndexMap<String, (String, f64)>> = None;
    permutation_best(
        bookie_odds,
        &books,
        labels,
        0,
        &mut chosen,
        &mut used_books,
        &mut used_sources,
        context,
        &mut best_implied,
        &mut best_map,
    );
    best_map.map(|odds_map| BestCombination {
        total_implied: best_implied,
        odds_map,
    })
}

fn permutation_best<'a>(
    bookie_odds: &BookieOdds,
    books: &[&'a str],
    labels: &[String],
    label_index: usize,
    chosen: &mut Vec<&'a str>,
    used_books: &mut BTreeSet<String>,
    used_sources: &mut BTreeSet<String>,
    context: &PricingContext<'_>,
    best_implied: &mut f64,
    best_map: &mut Option<IndexMap<String, (String, f64)>>,
) {
    if label_index == labels.len() {
        let mut total = 0.0;
        let mut odds_map: IndexMap<String, (String, f64)> = IndexMap::new();
        for (index, label) in labels.iter().enumerate() {
            let bookmaker = chosen[index];
            let odds = bookie_odds[bookmaker][label];
            total += 1.0 / odds;
            odds_map.insert(label.clone(), (bookmaker.to_owned(), odds));
        }
        if total < *best_implied {
            *best_implied = total;
            *best_map = Some(odds_map);
        }
        return;
    }
    let label = &labels[label_index];
    for bookmaker in books {
        if used_books.contains(*bookmaker) {
            continue;
        }
        if !bookie_odds[*bookmaker]
            .get(label)
            .is_some_and(|value| value.is_finite() && *value > 1.0)
        {
            continue;
        }
        let source = context.price_source(bookmaker);
        if !used_sources.insert(source.clone()) {
            continue;
        }
        used_books.insert((*bookmaker).to_owned());
        chosen.push(bookmaker);
        permutation_best(
            bookie_odds,
            books,
            labels,
            label_index + 1,
            chosen,
            used_books,
            used_sources,
            context,
            best_implied,
            best_map,
        );
        chosen.pop();
        used_books.remove(*bookmaker);
        used_sources.remove(&source);
    }
}

fn complete_source_count(
    odds: &BookieOdds,
    labels: &[String],
    context: &PricingContext<'_>,
) -> usize {
    odds.iter()
        .filter(|(_, book)| labels.iter().all(|label| book.contains_key(label)))
        .map(|(bookmaker, _)| context.price_source(bookmaker))
        .collect::<BTreeSet<_>>()
        .len()
}

fn too_good_for_two_sources(
    profit: f64,
    best: &BestCombination,
    available_sources: usize,
    context: &PricingContext<'_>,
) -> bool {
    let sources = best
        .odds_map
        .values()
        .map(|(bookmaker, _)| context.price_source(bookmaker))
        .collect::<BTreeSet<_>>();
    profit
        >= context
            .capabilities
            .thresholds
            .max_two_source_profit_percent
        && sources.len() < 3
        && available_sources < 3
}

fn consistent_book_quotes(
    odds: &BookieOdds,
    labels: &[String],
    context: &PricingContext<'_>,
) -> BookieOdds {
    if odds.len() < 3 {
        return odds.clone();
    }
    let mut kept: BookieOdds = IndexMap::new();
    for (bookmaker, book) in odds {
        if !labels.iter().all(|label| book.contains_key(label)) {
            kept.insert(bookmaker.clone(), book.clone());
            continue;
        }
        let mut stale = false;
        for label in labels {
            let mut peers_by_source: IndexMap<String, Vec<f64>> = IndexMap::new();
            for (other_book, other) in odds {
                if other_book == bookmaker {
                    continue;
                }
                if let Some(value) = other.get(label) {
                    peers_by_source
                        .entry(context.price_source(other_book))
                        .or_default()
                        .push(*value);
                }
            }
            let peers: Vec<f64> = peers_by_source
                .values()
                .filter_map(|values| median(values))
                .collect();
            if peers.len() < 2 {
                continue;
            }
            let peer_median = median(&peers).unwrap_or(0.0);
            let value = book[label];
            if peer_median > 0.0 && (value - peer_median).abs() / peer_median > 0.20 {
                stale = true;
                break;
            }
        }
        if !stale {
            kept.insert(bookmaker.clone(), book.clone());
        }
    }
    kept
}

fn plausible_book_quotes(odds: &BookieOdds, labels: &[String]) -> BookieOdds {
    let mut kept: BookieOdds = IndexMap::new();
    for (bookmaker, book) in odds {
        let complete = labels
            .iter()
            .all(|label| book.get(label).is_some_and(|value| *value > 1.0));
        if complete {
            let margin = labels
                .iter()
                .fold(0.0, |sum, label| sum + 1.0 / book[label]);
            if margin < 1.0 {
                continue;
            }
        }
        kept.insert(bookmaker.clone(), book.clone());
    }
    kept
}

fn line_key(market_type: &str, label: &str, capabilities: &Capabilities) -> Option<String> {
    let spec = capabilities.market(market_type)?;
    match spec.family.as_str() {
        "total" => {
            let low = label.to_lowercase();
            let line = if low.starts_with("over ") {
                label[5..].trim()
            } else if low.starts_with("under ") {
                label[6..].trim()
            } else {
                return None;
            };
            if !spec.lines.is_empty() && !spec.lines.iter().any(|allowed| allowed == line) {
                return None;
            }
            (!line.is_empty()).then(|| line.to_owned())
        }
        "handicap" => {
            let (side, line) = parse_ah_label(label)?;
            if !line.is_finite() {
                return None;
            }
            let home = if side == "1" { line } else { -line };
            Some(if home == 0.0 {
                "0".to_owned()
            } else if home < 0.0 {
                format!("-{}", ah_line_fmt(home))
            } else {
                ah_line_fmt(home)
            })
        }
        _ => None,
    }
}

fn line_labels_with_capabilities(
    market_type: &str,
    line: &str,
    capabilities: &Capabilities,
) -> Option<Vec<String>> {
    let spec = capabilities.market(market_type)?;
    match spec.family.as_str() {
        "total" => Some(vec![format!("Over {line}"), format!("Under {line}")]),
        "handicap" => {
            let value: f64 = line.parse().ok()?;
            Some(vec![ah_label("1", value), ah_label("2", -value)])
        }
        _ => None,
    }
}

pub(crate) fn cross_source_types(
    market_type: &str,
    sport: &str,
    capabilities: &Capabilities,
) -> Option<Vec<String>> {
    let cross = capabilities.market(market_type)?;
    if cross.family != "cross_partition" {
        return None;
    }
    let atoms = atomic_labels(sport, capabilities);
    let cross_settlement = capabilities.settlement_for(sport, market_type);
    let mut source_types = Vec::new();
    for (candidate, spec) in &capabilities.markets {
        let same_identity = capabilities.settlement_for(sport, candidate) == cross_settlement
            && spec.period == cross.period;
        if !same_identity {
            continue;
        }
        let valid = if spec.family == "cross_partition" {
            true
        } else {
            spec.family == "fixed"
                && !spec.labels.is_empty()
                && spec.labels.iter().all(|label| atoms.contains(label))
        };
        if valid {
            source_types.push(candidate.clone());
        }
    }
    Some(source_types)
}

pub(crate) fn atomic_labels(sport: &str, capabilities: &Capabilities) -> Vec<String> {
    if let Some(labels) = capabilities
        .sport(sport)
        .filter(|spec| !spec.winner_labels.is_empty())
    {
        return labels.winner_labels.clone();
    }
    vec!["1".to_owned(), "X".to_owned(), "2".to_owned()]
}

fn cross_partition_pairs(
    market_type: &str,
    sport: &str,
    capabilities: &Capabilities,
) -> Option<Vec<(String, Vec<String>)>> {
    let atoms = atomic_labels(sport, capabilities);
    let mut priority: Vec<String> = atoms
        .iter()
        .filter(|atom| atom.as_str() == "1" || atom.as_str() == "2")
        .cloned()
        .collect();
    priority.extend(
        atoms
            .iter()
            .filter(|atom| atom.as_str() != "1" && atom.as_str() != "2")
            .cloned(),
    );
    let pairs = priority
        .into_iter()
        .filter_map(|single| {
            let complement: Vec<String> = atoms
                .iter()
                .filter(|atom| **atom != single)
                .cloned()
                .collect();
            if complement.len() < 2 {
                return None;
            }
            Some((single.clone(), vec![single, complement.concat()]))
        })
        .collect();
    let _ = market_type;
    Some(pairs)
}

fn record_board(
    metrics: Option<&mut ScanMetrics>,
    group: &MatchGroup,
    market_type: &str,
    line: &str,
    period: &str,
    settlement: &str,
    margin: f64,
    profit: f64,
    best: &BestCombination,
) {
    let Some(metrics) = metrics else {
        return;
    };
    let bookmakers = best
        .odds_map
        .values()
        .map(|(bookmaker, _)| bookmaker.clone())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    metrics.boards.push(BoardObservation {
        event_key: event_identity(group),
        market_type: market_type.to_owned(),
        line: line.to_owned(),
        period: period.to_owned(),
        settlement: settlement.to_owned(),
        margin,
        profit_percent: profit,
        bookmakers,
        home_team: group.canonical_home.clone(),
        away_team: group.canonical_away.clone(),
        league: group.league.clone(),
        kickoff: group
            .kickoff
            .as_deref()
            .and_then(|value| python_datetime_iso(value, false))
            .unwrap_or_default(),
        sport: group.sport.clone(),
    });
}

fn profit_percent(margin: f64) -> f64 {
    (1.0 / margin - 1.0) * 100.0
}

fn latest_kickoff(group: &MatchGroup) -> Option<f64> {
    let latest = group
        .matches
        .iter()
        .filter_map(|item| item.kickoff.as_deref().and_then(parse_timestamp))
        .max_by(f64::total_cmp);
    latest.or_else(|| group.kickoff.as_deref().and_then(parse_timestamp))
}

/// UTC expiry check. `None` is not expired; equality with the buffer is fresh.
pub fn is_expired(kickoff: Option<f64>, buffer_minutes: i64, now: f64) -> bool {
    kickoff.is_some_and(|kickoff| kickoff < now - buffer_minutes as f64 * 60.0)
}

fn fetched_age_seconds(fetched_at: Option<&str>, now: f64) -> f64 {
    match fetched_at {
        None => 0.0,
        Some(value) => parse_timestamp(value).map_or(f64::INFINITY, |epoch| now - epoch),
    }
}

fn source_updated_values(item: &Match) -> Vec<&str> {
    let mut values = Vec::new();
    if let Some(value) = item.source_updated_at.as_deref() {
        values.push(value);
    }
    for market in &item.markets {
        if let Some(value) = market.source_updated_at.as_deref() {
            values.push(value);
        }
        values.extend(
            market
                .odds
                .iter()
                .filter_map(|odd| odd.source_updated_at.as_deref()),
        );
    }
    values
}

fn oldest<I, S>(values: I) -> Option<String>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    values
        .into_iter()
        .filter_map(|value| parse_timestamp(value.as_ref()))
        .min_by(f64::total_cmp)
        .map(format_naive_iso)
}

fn python_datetime_iso(value: &str, minutes: bool) -> Option<String> {
    let text = value.trim();
    let normalized = if let Some(without_z) = text.strip_suffix('Z') {
        format!("{without_z}+00:00")
    } else {
        text.to_owned()
    };
    if let Ok(value) = chrono::DateTime::parse_from_rfc3339(&normalized) {
        return Some(if minutes {
            value.format("%Y-%m-%dT%H:%M%:z").to_string()
        } else {
            value
                .to_rfc3339_opts(chrono::SecondsFormat::AutoSi, false)
                .to_string()
        });
    }
    let epoch = parse_timestamp(text)?;
    Some(if minutes {
        datetime_utc(epoch).format("%Y-%m-%dT%H:%M").to_string()
    } else {
        format_naive_iso(epoch)
    })
}

fn parse_finite(value: &str) -> Option<f64> {
    value.parse::<f64>().ok().filter(|value| value.is_finite())
}

/// Load a destination coverage object. Missing, malformed, or non-object data
/// fails closed to an empty record.
pub fn load_destination_coverage(path: impl AsRef<Path>) -> Value {
    match crate::config::read_json(path) {
        Ok(Value::Object(object)) => Value::Object(object),
        _ => Value::Object(Map::new()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::OddsValue;
    use crate::time::format_naive_iso;
    use proptest::prelude::*;

    const NOW: f64 = 1_900_000_000.0;

    fn capabilities() -> Capabilities {
        serde_json::from_str(include_str!("../config/engine_capabilities.json"))
            .expect("the checked-in capabilities are valid")
    }

    fn listing(bookmaker: &str, market_type: &str, rows: &[(&str, f64)]) -> Match {
        serde_json::from_value(json!({
            "bookmaker": bookmaker,
            "home_team": "Home",
            "away_team": "Away",
            "league": "League",
            "kickoff": format_naive_iso(NOW + 7_200.0),
            "fetched_at": format_naive_iso(NOW),
            "markets": [{
                "market_type": market_type,
                "odds": rows.iter().map(|(label, value)| json!({"label": label, "value": value})).collect::<Vec<_>>()
            }]
        }))
        .unwrap()
    }

    fn group(matches: Vec<Match>) -> MatchGroup {
        serde_json::from_value(json!({
            "canonical_home": "Home",
            "canonical_away": "Away",
            "sport": "football",
            "league": "league",
            "kickoff": format_naive_iso(NOW + 7_200.0),
            "status": "verified",
            "matches": matches
        }))
        .unwrap()
    }

    fn settings(market_type: &str) -> PricingSettings {
        let mut settings = PricingSettings::from_capabilities(&capabilities());
        settings.min_profit_percent = 0.0;
        settings.enabled_markets = Some(BTreeSet::from([market_type.to_owned()]));
        settings
    }

    fn run(group: MatchGroup, market_type: &str) -> PricingResult {
        let capabilities = capabilities();
        let measured = BTreeMap::new();
        let context = PricingContext::new(&capabilities, &measured, NOW);
        ArbitrageEngine.find_surebets(&[group], &settings(market_type), &context)
    }

    fn stake(label: &str, odds: f64, amount: f64, market_type: &str, line: &str) -> SurebetStake {
        serde_json::from_value(json!({
            "bookmaker": "alpha",
            "outcome_label": label,
            "odds": odds,
            "stake": amount,
            "potential_return": amount * odds,
            "market_type": market_type,
            "line": line
        }))
        .unwrap()
    }

    #[test]
    fn fixed_market_prices_only_verified_fresh_groups_and_keeps_raw_math() {
        let result = run(
            group(vec![
                listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]),
                listing("beta", "btts", &[("GG", 2.20), ("NG", 1.85)]),
            ]),
            "btts",
        );
        assert_eq!(result.metrics.groups_verified, 1);
        assert_eq!(result.metrics.boards.len(), 1);
        let [surebet] = result.surebets.as_slice() else {
            panic!("expected one surebet")
        };
        assert_eq!(surebet.stakes.len(), 2);
        assert_eq!(
            surebet
                .stakes
                .iter()
                .map(|s| s.bookmaker.as_str())
                .collect::<BTreeSet<_>>()
                .len(),
            2
        );
        assert!(
            (implied_sum(surebet.stakes.iter().map(|s| s.odds)) - surebet.raw_margin).abs() < 1e-12
        );
        assert_eq!(py_round(surebet.raw_margin, 4), surebet.total_margin);
        assert!((surebet.stakes.iter().map(|s| s.stake).sum::<f64>() - 100.0).abs() < 0.01);
        let returns: Vec<f64> = surebet.stakes.iter().map(|s| s.potential_return).collect();
        assert!(
            returns
                .iter()
                .max_by(|left, right| left.total_cmp(right))
                .unwrap()
                - returns
                    .iter()
                    .min_by(|left, right| left.total_cmp(right))
                    .unwrap()
                < 0.5
        );
        assert_eq!(surebet.id.len(), 12);
        assert!(surebet.stakes.iter().all(|s| s.destination.is_some()));

        let mut unverified = group(vec![listing("alpha", "btts", &[("GG", 2.4), ("NG", 1.9)])]);
        unverified.status = "suggested".to_owned();
        let result = run(unverified, "btts");
        assert!(result.surebets.is_empty());
        assert_eq!(result.metrics.groups_unverified, 1);
        assert!(result.metrics.boards.is_empty());
    }

    #[test]
    fn no_arb_and_same_book_edges_are_refused() {
        assert!(run(
            group(vec![
                listing("alpha", "btts", &[("GG", 1.90), ("NG", 1.90)]),
                listing("beta", "btts", &[("GG", 1.85), ("NG", 1.95)]),
            ]),
            "btts"
        )
        .surebets
        .is_empty());
        assert!(run(
            group(vec![
                listing("alpha", "btts", &[("GG", 2.50), ("NG", 2.00)]),
                listing("beta", "btts", &[("GG", 1.80), ("NG", 1.60)]),
            ]),
            "btts"
        )
        .surebets
        .is_empty());
    }

    #[test]
    fn one_leg_per_book_and_per_declared_or_measured_source() {
        assert!(run(
            group(vec![
                listing("mdshop", "btts", &[("GG", 2.40), ("NG", 1.50)]),
                listing("admiralbet", "btts", &[("GG", 1.50), ("NG", 2.40)]),
            ]),
            "btts"
        )
        .surebets
        .is_empty());

        let capabilities = capabilities();
        let measured = BTreeMap::from([
            ("alpha".to_owned(), "twin".to_owned()),
            ("beta".to_owned(), "twin".to_owned()),
        ]);
        let context = PricingContext::new(&capabilities, &measured, NOW);
        let result = ArbitrageEngine.find_surebets(
            &[group(vec![
                listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.50)]),
                listing("beta", "btts", &[("GG", 1.50), ("NG", 2.40)]),
            ])],
            &settings("btts"),
            &context,
        );
        assert!(result.surebets.is_empty());
    }

    #[test]
    fn two_source_cap_and_global_cap_are_not_weakened() {
        assert!(run(
            group(vec![
                listing("alpha", "btts", &[("GG", 6.75), ("NG", 1.10)]),
                listing("beta", "btts", &[("GG", 1.60), ("NG", 2.40)]),
            ]),
            "btts"
        )
        .surebets
        .is_empty());

        let result = run(
            group(vec![
                listing("alpha", "btts", &[("GG", 6.00), ("NG", 1.10)]),
                listing("beta", "btts", &[("GG", 1.60), ("NG", 6.00)]),
                listing("gamma", "btts", &[("GG", 2.00), ("NG", 2.00)]),
            ]),
            "btts",
        );
        assert!(
            result.surebets.is_empty(),
            "three available sources do not waive the 20% cap"
        );
        assert_eq!(
            result.metrics.boards.len(),
            1,
            "the board is recorded before display guards"
        );
    }

    #[test]
    fn expiry_uses_latest_member_and_live_ttl_is_separate() {
        let mut matches = vec![
            listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]),
            listing("beta", "btts", &[("GG", 2.20), ("NG", 1.85)]),
        ];
        matches[0].kickoff = Some(format_naive_iso(NOW - 600.0));
        matches[1].kickoff = Some(format_naive_iso(NOW + 300.0));
        assert_eq!(run(group(matches.clone()), "btts").surebets.len(), 1);
        for item in &mut matches {
            item.kickoff = Some(format_naive_iso(NOW - 600.0));
        }
        assert_eq!(
            run(group(matches.clone()), "btts").metrics.groups_expired,
            1
        );

        let capabilities = capabilities();
        let measured = BTreeMap::new();
        let context = PricingContext::new(&capabilities, &measured, NOW);
        let mut live = settings("btts");
        live.allow_past_kickoffs = true;
        live.mode = "live".to_owned();
        assert_eq!(
            ArbitrageEngine
                .find_surebets(&[group(matches)], &live, &context)
                .surebets
                .len(),
            1
        );
    }

    #[test]
    fn ttl_is_strictly_greeter_than_the_configured_limit() {
        let mut matches = vec![
            listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]),
            listing("beta", "btts", &[("GG", 2.20), ("NG", 1.85)]),
        ];
        matches[0].fetched_at = Some(format_naive_iso(NOW - 600.0));
        assert_eq!(run(group(matches.clone()), "btts").surebets.len(), 1);
        matches[0].fetched_at = Some(format_naive_iso(NOW - 600.01));
        assert_eq!(run(group(matches), "btts").metrics.groups_stale, 1);
    }

    #[test]
    fn settlement_and_period_are_hard_market_identity() {
        let mut first = listing("alpha", "moneyline", &[("1", 2.10), ("2", 1.80)]);
        let mut second = listing("beta", "moneyline", &[("1", 1.85), ("2", 2.15)]);
        first.sport = "basketball".to_owned();
        second.sport = "basketball".to_owned();
        first.markets[0].settlement = "full_time_incl_ot".to_owned();
        second.markets[0].settlement = "regulation".to_owned();
        let mut basketball = group(vec![first, second]);
        basketball.sport = "basketball".to_owned();
        assert!(run(basketball, "moneyline").surebets.is_empty());

        let mut first = listing("alpha", "moneyline", &[("1", 2.10), ("2", 1.80)]);
        let mut second = listing("beta", "moneyline", &[("1", 1.85), ("2", 2.15)]);
        first.markets[0].settlement = "full_match".to_owned();
        second.markets[0].settlement = "full_match".to_owned();
        second.markets[0].period = "first_half".to_owned();
        let mut tennis = group(vec![first, second]);
        tennis.sport = "tennis".to_owned();
        assert!(run(tennis, "moneyline").surebets.is_empty());
    }

    #[test]
    fn unpinned_evaluation_uses_dominant_settlement_and_pins_when_asked() {
        let mut regulation = listing("alpha", "moneyline", &[("1", 2.10), ("2", 1.90)]);
        let mut overtime = listing("beta", "moneyline", &[("1", 3.20), ("2", 1.35)]);
        let mut other_regulation = listing("gamma", "moneyline", &[("1", 2.05), ("2", 1.95)]);
        regulation.markets[0].settlement = "regulation".to_owned();
        overtime.markets[0].settlement = "full_time_incl_ot".to_owned();
        other_regulation.markets[0].settlement = "regulation".to_owned();
        let mut basketball = group(vec![regulation, overtime, other_regulation]);
        basketball.sport = "basketball".to_owned();
        let capabilities = capabilities();
        let measured = BTreeMap::new();
        let context = PricingContext::new(&capabilities, &measured, NOW);
        let engine = ArbitrageEngine;
        let evaluation = engine
            .evaluate_market(&basketball, "moneyline", None, None, None, &context)
            .unwrap();
        assert!(evaluation.odds.values().all(|leg| leg.bookmaker != "beta"));
        let labels = vec!["1".to_owned(), "2".to_owned()];
        assert!(engine
            .evaluate_market(
                &basketball,
                "moneyline",
                Some(&labels),
                Some("full_time_incl_ot"),
                None,
                &context
            )
            .is_none());
    }

    #[test]
    fn duplicate_fixed_labels_fail_closed_but_repeated_line_types_are_valid() {
        let mut alpha = listing(
            "alpha",
            "over_under_2_5",
            &[("Over 2.5", 3.05), ("Under 2.5", 1.34)],
        );
        let second = Market {
            market_type: "over_under_2_5".to_owned(),
            odds: vec![
                OddsValue {
                    label: "Over 2.5".to_owned(),
                    value: 1.83,
                    source_updated_at: None,
                    stale_price: false,
                    stale_reason: String::new(),
                },
                OddsValue {
                    label: "Under 2.5".to_owned(),
                    value: 1.91,
                    source_updated_at: None,
                    stale_price: false,
                    stale_reason: String::new(),
                },
            ],
            source_id: String::new(),
            source_context: BTreeMap::new(),
            outcome_ids: BTreeMap::new(),
            settlement: String::new(),
            period: String::new(),
            source_updated_at: None,
            stale_price: false,
            stale_reason: String::new(),
        };
        alpha.markets.push(second);
        let beta = listing(
            "beta",
            "over_under_2_5",
            &[("Over 2.5", 1.88), ("Under 2.5", 1.80)],
        );
        assert!(run(group(vec![alpha, beta]), "over_under_2_5")
            .surebets
            .is_empty());

        let mut alpha = listing(
            "alpha",
            "total",
            &[("Over 22.5", 2.10), ("Under 22.5", 1.80)],
        );
        alpha.markets.push(
            serde_json::from_value(json!({"market_type":"total","odds":[
                {"label":"Over 33.5","value":2.0},{"label":"Under 33.5","value":2.0}
            ]}))
            .unwrap(),
        );
        let beta = listing(
            "beta",
            "total",
            &[("Over 22.5", 1.85), ("Under 22.5", 2.15)],
        );
        let mut tennis = group(vec![alpha, beta]);
        tennis.sport = "tennis".to_owned();
        let result = run(tennis, "total");
        assert_eq!(result.surebets.len(), 1);
        assert_eq!(
            result.surebets[0]
                .stakes
                .iter()
                .map(|s| s.line.as_str())
                .collect::<BTreeSet<_>>(),
            BTreeSet::from(["22.5"])
        );
    }

    #[test]
    fn quarter_and_whole_line_settlement_reduce_realized_profit() {
        let result = run(
            group(vec![
                listing(
                    "alpha",
                    "asian_handicap",
                    &[("1 -0.25", 2.10), ("2 +0.25", 2.10)],
                ),
                listing(
                    "beta",
                    "asian_handicap",
                    &[("1 -0.25", 2.10), ("2 +0.25", 2.10)],
                ),
            ]),
            "asian_handicap",
        );
        let [surebet] = result.surebets.as_slice() else {
            panic!("expected quarter-line surebet; result={result:?}")
        };
        let realized = surebet.realized.as_ref().unwrap();
        assert_eq!(realized.worst_case_return, 102.5);
        assert_eq!(realized.settlement_shortfall, 2.5);
        assert_eq!(realized.realized_profit, 2.5);

        let capabilities = capabilities();
        let rows = vec![
            stake("1 -1", 2.00, 50.62, "asian_handicap", "-1"),
            stake("2 +1", 2.05, 49.38, "asian_handicap", "-1"),
        ];
        let returns = outcome_returns("asian_handicap", Some(-1.0), &rows, &capabilities);
        assert_eq!(returns.iter().copied().min_by(f64::total_cmp), Some(100.0));
        let summary = rounding_summary(&rows, Some(100.0), "exact", &capabilities);
        assert_eq!(summary.realized_profit, 0.0);
        assert!((summary.settlement_shortfall - 1.23).abs() < 0.01);
        assert_eq!(leg_payout("half_won", 100.0, 1.90), 145.0);
        assert_eq!(leg_payout("half_lost", 100.0, 1.90), 50.0);
        assert_eq!(leg_payout("void", 100.0, 1.90), 100.0);
    }

    #[test]
    fn total_push_half_line_and_missing_line_fallback_match_python() {
        let capabilities = capabilities();
        let whole = vec![
            stake("Over 3", 2.00, 50.62, "over_under_3_5", "3"),
            stake("Under 3", 2.05, 49.38, "over_under_3_5", "3"),
        ];
        assert_eq!(
            outcome_returns("over_under_3_5", Some(3.0), &whole, &capabilities)
                .iter()
                .copied()
                .min_by(f64::total_cmp),
            Some(100.0)
        );
        let half = vec![
            stake("Over 2.5", 2.10, 50.0, "over_under_2_5", "2.5"),
            stake("Under 2.5", 1.95, 50.0, "over_under_2_5", "2.5"),
        ];
        assert_eq!(
            outcome_returns("over_under_2_5", Some(2.5), &half, &capabilities)
                .iter()
                .copied()
                .min_by(f64::total_cmp),
            Some(97.5)
        );
        let missing = vec![
            stake("Over", 1.95, 51.0, "total", "221"),
            stake("Under", 1.95, 49.0, "total", "221"),
        ];
        let missing_returns = outcome_returns("total", Some(221.0), &missing, &capabilities);
        assert!(missing_returns.contains(&100.0));
        assert_eq!(
            missing_returns.iter().copied().min_by(f64::total_cmp),
            Some(95.55)
        );
        assert_eq!(
            outcome_returns("not_registered", None, &half, &capabilities),
            vec![97.5]
        );
    }

    #[test]
    fn cross_partition_dc_uses_distinct_sources_and_one_settlement() {
        let result = run(
            group(vec![
                listing("alpha", "1x2", &[("1", 2.90), ("X", 3.10), ("2", 2.60)]),
                listing(
                    "beta",
                    "double_chance",
                    &[("1X", 1.40), ("12", 1.35), ("X2", 1.60)],
                ),
            ]),
            "double_chance",
        );
        let [surebet] = result.surebets.as_slice() else {
            panic!("expected DC surebet")
        };
        assert_eq!(
            surebet
                .stakes
                .iter()
                .map(|s| s.outcome_label.as_str())
                .collect::<BTreeSet<_>>(),
            BTreeSet::from(["1", "X2"])
        );
        assert_eq!(
            surebet
                .stakes
                .iter()
                .map(|s| s.bookmaker.as_str())
                .collect::<BTreeSet<_>>()
                .len(),
            2
        );

        let mut alpha = listing("alpha", "1x2", &[("1", 2.90), ("X", 3.10), ("2", 2.60)]);
        let mut beta = listing(
            "beta",
            "double_chance",
            &[("1X", 1.40), ("12", 1.35), ("X2", 1.60)],
        );
        alpha.markets[0].settlement = "full_time".to_owned();
        beta.markets[0].settlement = "full_time_incl_ot".to_owned();
        assert!(run(group(vec![alpha, beta]), "double_chance")
            .surebets
            .is_empty());
    }

    #[test]
    fn nonfootball_drops_implausible_complete_sets_before_source_counting() {
        let mut first = listing("alpha", "handicap", &[("1 -3.5", 2.522), ("2 +3.5", 1.455)]);
        let mut second = listing("beta", "handicap", &[("1 -3.5", 1.75), ("2 +3.5", 2.05)]);
        let mut third = listing("gamma", "handicap", &[("1 -3.5", 2.60), ("2 +3.5", 2.02)]);
        for item in [&mut first, &mut second, &mut third] {
            item.sport = "basketball".to_owned();
            item.markets[0].settlement = "regulation".to_owned();
        }
        let mut basketball = group(vec![first, second, third]);
        basketball.sport = "basketball".to_owned();
        assert!(run(basketball, "handicap").surebets.is_empty());
    }

    #[test]
    fn ids_are_stable_across_prices_and_deduplicated_in_list_order() {
        let before = run(
            group(vec![
                listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]),
                listing("beta", "btts", &[("GG", 2.20), ("NG", 1.85)]),
            ]),
            "btts",
        )
        .surebets
        .remove(0);
        let after = run(
            group(vec![
                listing("alpha", "btts", &[("GG", 2.55), ("NG", 1.80)]),
                listing("beta", "btts", &[("GG", 2.30), ("NG", 1.78)]),
            ]),
            "btts",
        )
        .surebets
        .remove(0);
        assert_eq!(before.id, after.id);
        assert_eq!(surebet_identity(&after), after.id);

        let capabilities = capabilities();
        let measured = BTreeMap::new();
        let context = PricingContext::new(&capabilities, &measured, NOW);
        let duplicate = group(vec![
            listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]),
            listing("beta", "btts", &[("GG", 2.20), ("NG", 1.85)]),
        ]);
        let result = ArbitrageEngine.find_surebets(
            &[duplicate.clone(), duplicate],
            &settings("btts"),
            &context,
        );
        assert_eq!(result.surebets.len(), 2);
        assert_eq!(
            result.surebets[1].id,
            format!("{}-2", result.surebets[0].id)
        );
    }

    #[test]
    fn event_identity_prefers_sorted_betradar_ids_then_minute_fixture() {
        let mut item = listing("alpha", "btts", &[("GG", 2.0), ("NG", 2.0)]);
        item.betradar_id = "b".to_owned();
        let mut other = item.clone();
        other.betradar_id = "a".to_owned();
        let mut fixture = group(vec![item, other]);
        assert_eq!(event_identity(&fixture), "betradar:a");
        fixture.matches[0].betradar_id.clear();
        fixture.matches[1].betradar_id.clear();
        fixture.kickoff = Some("2030-01-01T18:00:59".to_owned());
        assert_eq!(
            event_identity(&fixture),
            "football|Home|Away|league|2030-01-01T18:00"
        );
        fixture.kickoff = Some("2030-01-01T18:00:59Z".to_owned());
        assert_eq!(
            event_identity(&fixture),
            "football|Home|Away|league|2030-01-01T18:00+00:00"
        );
    }

    #[test]
    fn rounding_uses_ties_to_even_search_and_bounded_gain() {
        assert_eq!(round_stake(2.5, "1"), 2.0);
        assert_eq!(round_stake(3.5, "1"), 4.0);
        assert_eq!(round_stake(2.675, "exact"), 2.67);
        assert_eq!(
            rounded_stakes(&[1.64, 3.81, 8.22], 50.0, "1"),
            vec![30.0, 13.0, 6.0]
        );
        assert_eq!(
            rounded_stakes(&[2.10, 2.05], 100.0, "exact"),
            vec![
                py_round(100.0 / 2.10 / implied_sum([2.10, 2.05]), 2),
                py_round(100.0 / 2.05 / implied_sum([2.10, 2.05]), 2)
            ]
        );

        let capabilities = capabilities();
        let rows = vec![
            stake("1", 2.28, 53.0, "", ""),
            stake("2", 2.52, 48.0, "", ""),
        ];
        let summary = rounding_summary(&rows, Some(100.0), "1", &capabilities);
        assert!((summary.rounding_loss + 0.14).abs() < 0.01);
        let many = (0..13).map(|_| 2.0).collect::<Vec<_>>();
        let split = rounded_stakes(&many, 100.0, "5");
        assert_eq!(split.len(), 13);
        assert!(split
            .iter()
            .all(|value| *value >= 5.0 && *value % 5.0 == 0.0));
    }

    proptest! {
        #[test]
        fn pricing_identities_hold_for_finite_odds(
            odds in proptest::collection::vec(1.01f64..1000.0, 2..6),
            investment in 10.0f64..10_000.0,
        ) {
            let margin = implied_sum(odds.iter().copied());
            prop_assert!(margin.is_finite() && margin > 0.0);
            prop_assert!((exact_profit_percent(odds.iter().copied()) - (1.0 / margin - 1.0) * 100.0).abs() < 1e-9);
            let split = rounded_stakes(&odds, investment, "exact");
            prop_assert_eq!(split.len(), odds.len());
            prop_assert!(split.iter().all(|value| value.is_finite() && *value >= 0.0));
            let rounded = rounded_stakes(&odds, investment, "1");
            prop_assert!(rounded.iter().all(|value| value.is_finite() && *value >= 1.0 && value.fract() == 0.0));
        }
    }

    #[test]
    fn boards_near_misses_and_zero_result_reasons_are_display_only() {
        let board = |event: &str, margin: f64| BoardObservation {
            event_key: event.to_owned(),
            market_type: "family".to_owned(),
            line: String::new(),
            period: "full_time".to_owned(),
            settlement: "full_time".to_owned(),
            margin,
            profit_percent: (1.0 / margin - 1.0) * 100.0,
            bookmakers: vec!["alpha".to_owned()],
            home_team: "Home".to_owned(),
            away_team: "Away".to_owned(),
            league: "League".to_owned(),
            kickoff: format_naive_iso(NOW),
            sport: "football".to_owned(),
        };
        let rows = near_misses(
            &[
                board("a", 0.99),
                board("b", 1.005),
                board("b", 1.002),
                board("c", 1.0101),
            ],
            1.0,
            1.01,
            50,
        );
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["event_key"], "b");
        assert_eq!(rows[0]["margin"], 1.002);
        assert!(rows[0].get("odds").is_none());
        assert!(rows[0].get("destination").is_none());

        let metrics = ScanMetrics {
            groups_total: 1,
            groups_unverified: 1,
            ..ScanMetrics::default()
        };
        let summary = summarize_scan(&metrics, &[], &[], "prematch", NOW, 0.5);
        assert_eq!(summary["zero_result_reason"], "unverified_data");
        assert_eq!(summary["crossing_rate_percent"], Value::Null);
    }

    #[test]
    fn ah_labels_parse_format_and_flip_without_losing_sign() {
        assert_eq!(ah_label("1", -0.5), "1 -0.5");
        assert_eq!(ah_label("2", 0.5), "2 +0.5");
        assert_eq!(ah_label("1", 0.0), "1 0");
        assert_eq!(ah_line_fmt(1_000_000.0), "1e+06");
        assert_eq!(parse_ah_label("2 +0.5"), Some(("2", 0.5)));
        assert_eq!(parse_ah_label("garbage"), None);
        assert_eq!(flip_ah_label("1 -0.5"), "2 -0.5");
        assert_eq!(flip_ah_label("X"), "X");
    }

    #[test]
    fn devigging_and_consensus_require_complete_like_markets() {
        let capabilities = capabilities();
        let candidate = listing("alpha", "btts", &[("GG", 2.0), ("NG", 2.0)])
            .markets
            .remove(0);
        let probs = devigged(&candidate, &capabilities).unwrap();
        assert_eq!(probs["GG"], 0.5);
        assert_eq!(probs["NG"], 0.5);
        let mut peer = candidate.clone();
        peer.odds[0].value = 1.5;
        peer.odds[1].value = 3.0;
        let result = compare_market_consensus(&candidate, &[peer], 0.10, 1, &capabilities);
        assert_eq!(result.status, "outlier");
        assert_eq!(result.gaps.len(), 2);
    }

    #[test]
    fn surebet_identity_changes_with_book_line_settlement_and_period() {
        let base = Surebet {
            id: String::new(),
            sport: "football".to_owned(),
            home_team: "Home".to_owned(),
            away_team: "Away".to_owned(),
            league: "League".to_owned(),
            kickoff: None,
            market_type: "family".to_owned(),
            profit_percent: 1.0,
            total_margin: 0.99,
            raw_margin: 0.99,
            realized: None,
            stakes: vec![
                stake("1", 2.0, 50.0, "family", "0.5"),
                stake("2", 2.0, 50.0, "family", "0.5"),
            ],
            listings: BTreeMap::new(),
            evidence: Vec::new(),
            event_key: "event".to_owned(),
            odds_fetched_at: None,
            odds_source_updated_at: None,
            found_at: format_naive_iso(NOW),
            first_seen_at: None,
        };
        let mut changed = base.clone();
        changed.stakes[0].bookmaker = "other".to_owned();
        assert_ne!(surebet_identity(&base), surebet_identity(&changed));
        let mut changed = base.clone();
        changed.stakes[0].line = "1.5".to_owned();
        assert_ne!(surebet_identity(&base), surebet_identity(&changed));
        let mut changed = base.clone();
        changed.stakes[0].settlement = "regulation".to_owned();
        assert_ne!(surebet_identity(&base), surebet_identity(&changed));
        let mut changed = base.clone();
        changed.stakes[0].period = "first_half".to_owned();
        assert_ne!(surebet_identity(&base), surebet_identity(&changed));
    }

    #[test]
    fn all_dc_partitions_are_the_complementary_probability_space() {
        let capabilities = capabilities();
        assert_eq!(
            cross_partition_pairs("double_chance", "football", &capabilities),
            Some(vec![
                ("1".to_owned(), vec!["1".to_owned(), "X2".to_owned()]),
                ("2".to_owned(), vec!["2".to_owned(), "1X".to_owned()]),
                ("X".to_owned(), vec!["X".to_owned(), "12".to_owned()]),
            ])
        );
    }

    #[test]
    fn dc_never_uses_the_same_book_for_both_partition_legs() {
        let mut alpha = listing("alpha", "1x2", &[("1", 2.90), ("X", 3.10), ("2", 2.60)]);
        alpha.markets.push(
            serde_json::from_value(json!({"market_type":"double_chance","odds":[
                {"label":"1X","value":1.40},{"label":"12","value":1.35},{"label":"X2","value":1.60}
            ]}))
            .unwrap(),
        );
        let mut beta = listing("beta", "1x2", &[("1", 2.20), ("X", 3.00), ("2", 2.80)]);
        beta.markets.push(
            serde_json::from_value(json!({"market_type":"double_chance","odds":[
                {"label":"1X","value":1.45},{"label":"12","value":1.30},{"label":"X2","value":1.55}
            ]}))
            .unwrap(),
        );
        let result = run(group(vec![alpha, beta]), "double_chance");
        assert!(!result.surebets.is_empty());
        for surebet in result.surebets {
            assert_eq!(
                surebet
                    .stakes
                    .iter()
                    .map(|s| s.bookmaker.as_str())
                    .collect::<BTreeSet<_>>()
                    .len(),
                2
            );
        }
    }

    #[test]
    fn stale_and_non_finite_rows_are_not_prices() {
        let mut alpha = listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]);
        alpha.markets[0].odds[0].stale_price = true;
        let beta = listing("beta", "btts", &[("GG", 2.20), ("NG", 1.85)]);
        assert!(run(group(vec![alpha, beta.clone()]), "btts")
            .surebets
            .is_empty());

        let alpha = listing("alpha", "btts", &[("GG", 2.40), ("NG", 1.90)]);
        let mut non_finite_group = group(vec![alpha, beta]);
        non_finite_group.matches[0].markets[0].odds[0].value = f64::NAN;
        assert!(run(non_finite_group, "btts").surebets.is_empty());
    }

    #[test]
    fn equal_profit_and_line_ties_keep_first_seen_order() {
        let capabilities = capabilities();
        let measured = BTreeMap::new();
        let context = PricingContext::new(&capabilities, &measured, NOW);
        let alpha = listing("alpha", "btts", &[("GG", 2.10), ("NG", 2.10)]);
        let beta = listing("beta", "btts", &[("GG", 2.10), ("NG", 2.10)]);
        let first = group(vec![alpha, beta]);
        let second = first.clone();
        let options = settings("btts");
        let first = ArbitrageEngine.find_surebets(&[first, second], &options, &context);
        assert_eq!(first.surebets.len(), 2);
        assert_eq!(first.surebets[0].stakes[0].bookmaker, "alpha");
        assert_eq!(first.surebets[1].id, format!("{}-2", first.surebets[0].id));

        let mut line_a = listing(
            "alpha",
            "total",
            &[("Over 22.5", 2.10), ("Under 22.5", 2.10)],
        );
        line_a.markets.push(
            serde_json::from_value(json!({"market_type":"total","odds":[
                {"label":"Over 33.5","value":2.10},{"label":"Under 33.5","value":2.10}
            ]}))
            .unwrap(),
        );
        let mut line_b = listing(
            "beta",
            "total",
            &[("Over 22.5", 2.10), ("Under 22.5", 2.10)],
        );
        line_b.markets.push(
            serde_json::from_value(json!({"market_type":"total","odds":[
                {"label":"Over 33.5","value":2.10},{"label":"Under 33.5","value":2.10}
            ]}))
            .unwrap(),
        );
        let total = group(vec![line_a, line_b]);
        let result = ArbitrageEngine.find_surebets(&[total], &settings("total"), &context);
        assert_eq!(result.surebets.len(), 1);
        assert_eq!(result.metrics.boards.len(), 2);
        assert_eq!(result.surebets[0].stakes[0].line, "22.5");
    }

    #[test]
    fn scan_summary_separates_no_crossing_below_floor_and_guarded() {
        let board = |margin: f64| BoardObservation {
            event_key: "event".to_owned(),
            market_type: "family".to_owned(),
            line: String::new(),
            period: "full_time".to_owned(),
            settlement: "full_time".to_owned(),
            margin,
            profit_percent: (1.0 / margin - 1.0) * 100.0,
            bookmakers: vec!["alpha".to_owned(), "beta".to_owned()],
            home_team: String::new(),
            away_team: String::new(),
            league: String::new(),
            kickoff: String::new(),
            sport: String::new(),
        };
        let metrics = ScanMetrics {
            boards: vec![board(1.10)],
            ..ScanMetrics::default()
        };
        assert_eq!(
            summarize_scan(&metrics, &[], &[], "prematch", NOW, 0.5)["zero_result_reason"],
            "no_crossing"
        );
        let metrics = ScanMetrics {
            boards: vec![board(0.999)],
            ..ScanMetrics::default()
        };
        let summary = summarize_scan(&metrics, &[], &[], "prematch", NOW, 0.5);
        assert_eq!(summary["zero_result_reason"], "crossing_below_floor");
        assert_eq!(summary["crossed"], 1);
        assert_eq!(summary["crossed_above_floor"], 0);
        let metrics = ScanMetrics {
            boards: vec![board(0.95)],
            ..ScanMetrics::default()
        };
        assert_eq!(
            summarize_scan(&metrics, &[], &[], "prematch", NOW, 0.5)["zero_result_reason"],
            "crossing_guarded"
        );
    }
}
