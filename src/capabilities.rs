use indexmap::IndexMap;
use serde::Deserialize;
use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, Deserialize)]
pub struct Capabilities {
    pub schema: u32,
    pub thresholds: Thresholds,
    pub books: IndexMap<String, BookCapability>,
    pub sports: IndexMap<String, SportCapability>,
    pub markets: IndexMap<String, MarketCapability>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Thresholds {
    pub kickoff_window_minutes: f64,
    pub verified_kickoff_minutes: f64,
    pub team_match_min_percent: f64,
    pub group_min_confidence_percent: f64,
    pub alias_window_minutes: f64,
    pub similarity_floor: f64,
    pub min_profit_percent: f64,
    pub dust_profit_percent: f64,
    pub max_surebet_profit_percent: f64,
    pub max_two_source_profit_percent: f64,
    pub expiry_buffer_minutes: i64,
    pub prematch_expiry_buffer_minutes: i64,
    pub odds_ttl_seconds: i64,
    pub live_odds_ttl_seconds: i64,
    pub stale_unchanged_scans: usize,
    #[serde(default = "default_deep_link_ttl")]
    pub deep_link_verification_ttl_seconds: i64,
    #[serde(default = "default_candidate_window")]
    pub candidate_kickoff_window_minutes: f64,
    #[serde(default = "default_candidate_queue_max")]
    pub candidate_queue_max: usize,
    pub auto_learn_mappings: bool,
    pub min_learn_matches: usize,
    pub default_investment: f64,
    pub price_guard_threshold: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct BookCapability {
    pub rank: usize,
    #[serde(default)]
    pub name: String,
    pub price_source: String,
    #[serde(default)]
    pub live_coverage: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct SportCapability {
    pub label: String,
    pub aliases: Vec<String>,
    pub families: Vec<String>,
    pub settlement: String,
    #[serde(default)]
    pub market_settlement: BTreeMap<String, String>,
    #[serde(default)]
    pub winner_labels: Vec<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct MarketCapability {
    /// Generic semantics, not a bookmaker or market name: fixed, total,
    /// handicap or cross_partition.
    pub family: String,
    #[serde(default)]
    pub labels: Vec<String>,
    #[serde(default)]
    pub line: Option<String>,
    #[serde(default)]
    pub lines: Vec<String>,
    #[serde(default)]
    pub settlement: String,
    #[serde(default)]
    pub period: String,
    #[serde(default)]
    pub push: bool,
    #[serde(default)]
    pub settlement_from_sport_family: Option<String>,
    /// One listing may quote this type in several markets with the same label
    /// (a multi-line family whose labels carry the line). Python's
    /// `engine.arbitrage.REPEATED_LABEL_MARKETS`; every other type quoting a
    /// label twice is dropped for that listing.
    #[serde(default)]
    pub repeated_labels: bool,
}

fn default_deep_link_ttl() -> i64 {
    24 * 3600
}

fn default_candidate_window() -> f64 {
    30.0
}

fn default_candidate_queue_max() -> usize {
    2000
}

impl Capabilities {
    pub fn normalize_sport(&self, value: &str) -> Option<&str> {
        let folded = fold_key(value);
        self.sports.iter().find_map(|(key, spec)| {
            if fold_key(key) == folded || spec.aliases.iter().any(|alias| fold_key(alias) == folded)
            {
                Some(key.as_str())
            } else {
                None
            }
        })
    }

    pub fn sport(&self, key: &str) -> Option<&SportCapability> {
        self.sports.get(key)
    }

    pub fn market(&self, key: &str) -> Option<&MarketCapability> {
        self.markets.get(key)
    }

    pub fn book_rank(&self, book: &str) -> usize {
        self.books.get(book).map_or(usize::MAX, |entry| entry.rank)
    }

    pub fn price_source(&self, book: &str) -> String {
        self.books
            .get(book)
            .map(|entry| entry.price_source.clone())
            .unwrap_or_else(|| book.to_owned())
    }

    pub fn settlement_for(&self, sport: &str, market_type: &str) -> String {
        if let Some(spec) = self.sport(sport) {
            if let Some(value) = spec.market_settlement.get(market_type) {
                return value.clone();
            }
        }
        self.market(market_type)
            .map(|market| market.settlement.clone())
            .unwrap_or_else(|| "full_time".to_owned())
    }

    pub fn families_for_sport(&self, sport: &str) -> BTreeSet<String> {
        self.sport(sport)
            .map(|spec| spec.families.iter().cloned().collect())
            .unwrap_or_default()
    }

    pub fn unknown_fields(value: &Value) -> Map<String, Value> {
        value.as_object().cloned().unwrap_or_default()
    }
}

pub fn fold_key(value: &str) -> String {
    use unicode_casefold::UnicodeCaseFold;
    let folded: String = value.chars().case_fold().collect();
    folded
        .trim()
        .replace('_', " ")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}
