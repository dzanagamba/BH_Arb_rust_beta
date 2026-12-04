//! Declarative per-book market IDs, labels, lines and settlement scope.
//!
//! No book or source ID is embedded here.  The hand-written registry is strict;
//! generated rows are additive only when they carry accepted provenance.

use crate::capabilities::Capabilities;
use crate::config::{read_json, Config};
use indexmap::IndexMap;
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock, RwLock, RwLockWriteGuard};
use unicode_casefold::UnicodeCaseFold;

/// A registry ID retains the JSON distinction between a number and a string.
/// Lookup itself uses Python's string form, so `5` and `"5"` address the same
/// index entry while `ids_for` still preserves both declared values.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum SourceId {
    Number(serde_json::Number),
    String(String),
}

impl PartialOrd for SourceId {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for SourceId {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        let rank = |id: &SourceId| u8::from(matches!(id, Self::String(_)));
        self.key()
            .cmp(&other.key())
            .then_with(|| rank(self).cmp(&rank(other)))
    }
}

impl SourceId {
    pub fn key(&self) -> String {
        match self {
            Self::Number(number) => number.to_string(),
            Self::String(text) => text.clone(),
        }
    }

    pub fn to_value(&self) -> Value {
        match self {
            Self::Number(number) => Value::Number(number.clone()),
            Self::String(text) => Value::String(text.clone()),
        }
    }

    fn from_value(value: &Value) -> Result<Self, String> {
        match value {
            Value::Number(number) => Ok(Self::Number(number.clone())),
            Value::String(text) => Ok(Self::String(text.clone())),
            _ => Err("source IDs must be JSON numbers or strings".to_owned()),
        }
    }
}

impl Serialize for SourceId {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: Serializer,
    {
        self.to_value().serialize(serializer)
    }
}

impl<'de> Deserialize<'de> for SourceId {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        let value = Value::deserialize(deserializer)?;
        Self::from_value(&value).map_err(serde::de::Error::custom)
    }
}

impl std::fmt::Display for SourceId {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.key())
    }
}

impl From<i32> for SourceId {
    fn from(value: i32) -> Self {
        Self::Number(value.into())
    }
}

impl From<i64> for SourceId {
    fn from(value: i64) -> Self {
        Self::Number(value.into())
    }
}

impl From<u32> for SourceId {
    fn from(value: u32) -> Self {
        Self::Number(value.into())
    }
}

impl From<u64> for SourceId {
    fn from(value: u64) -> Self {
        Self::Number(value.into())
    }
}

impl From<usize> for SourceId {
    fn from(value: usize) -> Self {
        Self::Number((value as u64).into())
    }
}

impl From<&str> for SourceId {
    fn from(value: &str) -> Self {
        Self::String(value.to_owned())
    }
}

impl From<String> for SourceId {
    fn from(value: String) -> Self {
        Self::String(value)
    }
}

impl From<&String> for SourceId {
    fn from(value: &String) -> Self {
        Self::String(value.clone())
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct MarketSpec {
    pub bookmaker: String,
    pub mode: String,
    pub market_type: String,
    pub ids: BTreeSet<SourceId>,
    pub labels: BTreeSet<String>,
    pub min_legs: usize,
    pub line: Option<f64>,
    pub settlement: String,
    pub requires_sbv: Option<String>,
    pub provenance: Map<String, Value>,
    pub generated: bool,
}

impl MarketSpec {
    fn from_row(
        bookmaker: &str,
        mode: &str,
        market_type: &str,
        raw: &Map<String, Value>,
        capabilities: &Capabilities,
        generated: bool,
    ) -> Result<Self, String> {
        if capabilities.market(market_type).is_none() {
            return Err(format!("unknown market type: {market_type}"));
        }
        let ids = match raw.get("ids") {
            None => BTreeSet::new(),
            Some(Value::Array(values)) => values
                .iter()
                .map(SourceId::from_value)
                .collect::<Result<BTreeSet<_>, _>>()?,
            Some(_) => return Err("ids must be an array".to_owned()),
        };
        let mut labels: BTreeSet<String> = match raw.get("labels") {
            None => BTreeSet::new(),
            Some(Value::Array(values)) => {
                values.iter().map(scalar_string).collect::<Result<_, _>>()?
            }
            Some(_) => return Err("labels must be an array".to_owned()),
        };
        if labels.is_empty() {
            labels = default_labels(market_type);
        }
        let min_legs = match raw.get("min_legs") {
            None => 3,
            Some(value) => {
                let number = match value {
                    Value::Number(number) => number.as_u64().or_else(|| {
                        number
                            .as_f64()
                            .filter(|number| number.fract() == 0.0)
                            .map(|number| number as u64)
                    }),
                    Value::String(text) => text.trim().parse::<u64>().ok(),
                    _ => None,
                }
                .ok_or_else(|| "min_legs must be a non-negative integer".to_owned())?;
                usize::try_from(number).map_err(|_| "min_legs is too large".to_owned())?
            }
        };
        if min_legs == 0 {
            return Err("min_legs must be positive".to_owned());
        }
        let line = match raw.get("line") {
            None | Some(Value::Null) => None,
            Some(value) => {
                let line = match value {
                    Value::Number(number) => number.as_f64(),
                    Value::String(text) => text.trim().parse().ok(),
                    _ => None,
                }
                .ok_or_else(|| "line must be numeric or null".to_owned())?;
                if !line.is_finite() {
                    return Err("line must be finite".to_owned());
                }
                Some(line)
            }
        };
        let settlement = match raw.get("settlement") {
            None => "full_time".to_owned(),
            Some(value) => {
                let settlement = scalar_string(value)?;
                if settlement.is_empty() {
                    return Err("settlement must not be empty".to_owned());
                }
                settlement
            }
        };
        let requires_sbv = match raw.get("requires_sbv") {
            None | Some(Value::Null) => None,
            Some(value) => Some(scalar_string(value)?),
        };
        let provenance = if generated {
            let provenance = raw
                .get("_provenance")
                .and_then(Value::as_object)
                .filter(|value| !value.is_empty())
                .ok_or_else(|| "generated row has no provenance".to_owned())?;
            if provenance.get("status").and_then(Value::as_str) != Some("accepted") {
                return Err("generated row provenance is not accepted".to_owned());
            }
            provenance.clone()
        } else {
            Map::new()
        };
        Ok(Self {
            bookmaker: bookmaker.to_owned(),
            mode: mode.to_owned(),
            market_type: market_type.to_owned(),
            ids,
            labels,
            min_legs,
            line,
            settlement,
            requires_sbv,
            provenance,
            generated,
        })
    }
}

fn scalar_string(value: &Value) -> Result<String, String> {
    match value {
        Value::String(text) => Ok(text.clone()),
        Value::Number(number) => Ok(number.to_string()),
        Value::Bool(value) => Ok(if *value { "True" } else { "False" }.to_owned()),
        _ => Err("expected a scalar string value".to_owned()),
    }
}

fn default_labels(market_type: &str) -> BTreeSet<String> {
    let labels: &[&str] = match market_type {
        "1x2" => &["1", "X", "2"],
        "double_chance" => &["1X", "12", "X2"],
        "btts" => &["GG", "NG"],
        "over_under_0_5" => &["Over 0.5", "Under 0.5"],
        "over_under_1_5" => &["Over 1.5", "Under 1.5"],
        "over_under_2_5" => &["Over 2.5", "Under 2.5"],
        "over_under_3_5" => &["Over 3.5", "Under 3.5"],
        "over_under_4_5" => &["Over 4.5", "Under 4.5"],
        "over_under_5_5" => &["Over 5.5", "Under 5.5"],
        _ => &[],
    };
    labels.iter().map(|label| (*label).to_owned()).collect()
}

#[derive(Debug, Clone)]
pub struct MarketRegistry {
    pub path: PathBuf,
    pub generated_path: PathBuf,
    pub generated_rows: BTreeSet<String>,
    pub excluded: BTreeMap<String, BTreeSet<String>>,
    pub generated_error: Option<String>,
    index: BTreeMap<(String, String, String), Vec<MarketSpec>>,
    by_type: BTreeMap<(String, String, String), BTreeSet<SourceId>>,
    modes: BTreeSet<(String, String)>,
}

impl MarketRegistry {
    pub fn new(config: &Config) -> Result<Self, String> {
        let base = config
            .file("config/bookmaker_markets.json")
            .ok_or_else(|| {
                let detail = config
                    .errors
                    .iter()
                    .find(|error| error.starts_with("config/bookmaker_markets.json"))
                    .cloned()
                    .unwrap_or_else(|| "config/bookmaker_markets.json is missing".to_owned());
                detail
            })?;
        let generated = config.file("config/generated/bookmaker_markets.json");
        let generated_error = if generated.is_none()
            && config
                .root
                .join("config/generated/bookmaker_markets.json")
                .exists()
        {
            config
                .errors
                .iter()
                .find(|error| error.starts_with("config/generated/bookmaker_markets.json"))
                .cloned()
        } else {
            None
        };
        Self::from_values(base, generated, &config.capabilities).map(|mut registry| {
            registry.path = config.root.join("config/bookmaker_markets.json");
            registry.generated_path = config.root.join("config/generated/bookmaker_markets.json");
            registry.generated_error = generated_error;
            registry
        })
    }

    pub fn load(path: impl AsRef<Path>, generated_path: impl AsRef<Path>) -> Result<Self, String> {
        let path = path.as_ref();
        let generated_path = generated_path.as_ref();
        let capabilities = Config::load(env!("CARGO_MANIFEST_DIR"))?.capabilities;
        let base = read_json(path)?;
        let (generated, generated_error) = match fs::read(generated_path) {
            Ok(bytes) => match serde_json::from_slice::<Value>(&bytes) {
                Ok(value) => (Some(value), None),
                Err(error) => (None, Some(format!("{}: {error}", generated_path.display()))),
            },
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => (None, None),
            Err(error) => (None, Some(format!("{}: {error}", generated_path.display()))),
        };
        Self::from_values(&base, generated.as_ref(), &capabilities).map(|mut registry| {
            registry.path = path.to_path_buf();
            registry.generated_path = generated_path.to_path_buf();
            registry.generated_error = generated_error;
            registry
        })
    }

    pub fn from_values(
        base: &Value,
        generated: Option<&Value>,
        capabilities: &Capabilities,
    ) -> Result<Self, String> {
        let object = base
            .as_object()
            .ok_or_else(|| "market registry must contain a JSON object".to_owned())?;
        let mut registry = Self {
            path: PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("config/bookmaker_markets.json"),
            generated_path: PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("config/generated/bookmaker_markets.json"),
            generated_rows: BTreeSet::new(),
            excluded: BTreeMap::new(),
            generated_error: None,
            index: BTreeMap::new(),
            by_type: BTreeMap::new(),
            modes: BTreeSet::new(),
        };
        if let Some(raw_excluded) = object.get("_excluded") {
            let raw_excluded = raw_excluded
                .as_object()
                .ok_or_else(|| "registry _excluded must be an object".to_owned())?;
            for (bookmaker, values) in raw_excluded {
                let values = values
                    .as_array()
                    .ok_or_else(|| format!("excluded IDs for {bookmaker:?} must be a list"))?;
                let normalized = values
                    .iter()
                    .map(|value| scalar_string(value).map(|value| normalize_exclusion(&value)))
                    .collect::<Result<BTreeSet<_>, _>>()?;
                registry.excluded.insert(bookmaker.clone(), normalized);
            }
        }
        for (bookmaker, modes) in object {
            if bookmaker.starts_with('_') {
                continue;
            }
            let modes = modes
                .as_object()
                .ok_or_else(|| format!("registry modes for {bookmaker:?} must be an object"))?;
            for (mode, markets) in modes {
                registry.modes.insert((bookmaker.clone(), mode.clone()));
                let markets = markets.as_object().ok_or_else(|| {
                    format!("registry markets for {bookmaker}/{mode} must be an object")
                })?;
                for (market_type, raw_spec) in markets {
                    let raw_spec = raw_spec.as_object().ok_or_else(|| {
                        format!(
                            "registry market {bookmaker}/{mode}/{market_type} must be an object"
                        )
                    })?;
                    let spec = MarketSpec::from_row(
                        bookmaker,
                        mode,
                        market_type,
                        raw_spec,
                        capabilities,
                        false,
                    )
                    .map_err(|error| {
                        format!("registry market {bookmaker}/{mode}/{market_type}: {error}")
                    })?;
                    registry.insert_spec(spec, false);
                }
            }
        }
        if let Some(generated) = generated {
            registry.merge_generated(generated, capabilities);
        }
        let mut global = excluded_markets();
        for (bookmaker, patterns) in &registry.excluded {
            global
                .entry(bookmaker.clone())
                .or_default()
                .extend(patterns.iter().cloned());
        }
        Ok(registry)
    }

    fn merge_generated(&mut self, data: &Value, capabilities: &Capabilities) {
        let Some(object) = data.as_object() else {
            return;
        };
        for (bookmaker, modes) in object {
            if bookmaker.starts_with('_') {
                continue;
            }
            let Some(modes) = modes.as_object() else {
                continue;
            };
            for (mode, markets) in modes {
                let Some(markets) = markets.as_object() else {
                    continue;
                };
                self.modes.insert((bookmaker.clone(), mode.clone()));
                for (market_type, raw_spec) in markets {
                    let Some(raw_spec) = raw_spec.as_object() else {
                        continue;
                    };
                    let Ok(spec) = MarketSpec::from_row(
                        bookmaker,
                        mode,
                        market_type,
                        raw_spec,
                        capabilities,
                        true,
                    ) else {
                        continue;
                    };
                    self.insert_spec(spec, true);
                }
            }
        }
    }

    fn insert_spec(&mut self, spec: MarketSpec, generated: bool) {
        if generated {
            for source_id in &spec.ids {
                self.generated_rows
                    .insert(format!("{}/{}/{}", spec.bookmaker, spec.mode, source_id));
            }
        }
        let type_key = (
            spec.bookmaker.clone(),
            spec.mode.clone(),
            spec.market_type.clone(),
        );
        self.by_type
            .entry(type_key)
            .or_default()
            .extend(spec.ids.iter().cloned());
        for source_id in &spec.ids {
            let key = (spec.bookmaker.clone(), spec.mode.clone(), source_id.key());
            let specs = self.index.entry(key).or_default();
            if generated {
                specs.insert(0, spec.clone());
            } else {
                specs.push(spec.clone());
            }
        }
    }

    pub fn prices_type(&self, bookmaker: &str, mode: &str, market_type: &str) -> bool {
        self.by_type
            .get(&(
                bookmaker.to_owned(),
                mode.to_owned(),
                market_type.to_owned(),
            ))
            .is_some_and(|ids| !ids.is_empty())
    }

    pub fn prices_namespace(&self, bookmaker: &str, mode: &str, namespace: &str) -> bool {
        self.by_type.iter().any(|((book, feed, _), ids)| {
            book == bookmaker
                && feed == mode
                && ids
                    .iter()
                    .any(|id| matches!(id, SourceId::String(text) if text.starts_with(namespace)))
        })
    }

    pub fn has_mode(&self, bookmaker: &str, mode: &str) -> bool {
        self.modes
            .contains(&(bookmaker.to_owned(), mode.to_owned()))
    }

    pub fn has_source_id(
        &self,
        bookmaker: &str,
        mode: &str,
        source_id: impl Into<SourceId>,
    ) -> bool {
        self.index.contains_key(&(
            bookmaker.to_owned(),
            mode.to_owned(),
            source_id.into().key(),
        ))
    }

    pub fn specs_for(
        &self,
        bookmaker: &str,
        mode: &str,
        source_id: impl Into<SourceId>,
    ) -> Vec<MarketSpec> {
        self.index
            .get(&(
                bookmaker.to_owned(),
                mode.to_owned(),
                source_id.into().key(),
            ))
            .cloned()
            .unwrap_or_default()
    }

    pub fn lookup(
        &self,
        bookmaker: &str,
        mode: &str,
        source_id: impl Into<SourceId>,
        line: Option<f64>,
    ) -> Option<MarketSpec> {
        let specs = self.specs_for(bookmaker, mode, source_id);
        if specs.is_empty() {
            return None;
        }
        if let Some(line) = line {
            for spec in &specs {
                if spec.line.is_some_and(|candidate| is_close(candidate, line)) {
                    return Some(spec.clone());
                }
            }
            return specs.into_iter().find(|spec| spec.line.is_none());
        }
        specs.into_iter().next()
    }

    pub fn lookup_type(
        &self,
        bookmaker: &str,
        mode: &str,
        source_id: impl Into<SourceId>,
        market_type: &str,
        line: Option<f64>,
    ) -> Option<MarketSpec> {
        let mut specs: Vec<MarketSpec> = self
            .specs_for(bookmaker, mode, source_id)
            .into_iter()
            .filter(|spec| spec.market_type == market_type)
            .collect();
        if specs.is_empty() {
            return None;
        }
        if let Some(line) = line {
            let position = specs
                .iter()
                .position(|spec| spec.line.is_none_or(|candidate| is_close(candidate, line)));
            return position.map(|index| specs.remove(index));
        }
        specs.into_iter().next()
    }

    pub fn ids_for(&self, bookmaker: &str, mode: &str, market_type: &str) -> BTreeSet<SourceId> {
        self.by_type
            .get(&(
                bookmaker.to_owned(),
                mode.to_owned(),
                market_type.to_owned(),
            ))
            .cloned()
            .unwrap_or_default()
    }

    pub fn is_excluded(
        &self,
        bookmaker: &str,
        source_id: impl Into<SourceId>,
        context: Option<&str>,
    ) -> bool {
        excluded_in(
            self.excluded.get(bookmaker),
            &source_id.into().key(),
            context,
        )
    }
}

fn is_close(left: f64, right: f64) -> bool {
    left == right || (left - right).abs() <= 1e-9 * left.abs().max(right.abs())
}

pub fn normalize_exclusion(value: &str) -> String {
    value.trim().chars().case_fold().collect()
}

fn excluded_in(
    patterns: Option<&BTreeSet<String>>,
    source_id: &str,
    context: Option<&str>,
) -> bool {
    let Some(patterns) = patterns else {
        return false;
    };
    if matches_any(source_id, patterns) {
        return true;
    }
    context.is_some_and(|context| matches_any(&normalize_exclusion(context), patterns))
}

fn matches_any(value: &str, patterns: &BTreeSet<String>) -> bool {
    patterns.iter().any(|pattern| {
        if !pattern.contains(['*', '?', '[']) {
            value == pattern
        } else {
            glob_match(value, pattern)
        }
    })
}

#[derive(Debug, Clone)]
enum GlobToken {
    Literal(char),
    One,
    Star,
    Class {
        negated: bool,
        ranges: Vec<(char, char)>,
    },
}

fn glob_tokens(pattern: &str) -> Vec<GlobToken> {
    let chars: Vec<char> = pattern.chars().collect();
    let mut tokens = Vec::new();
    let mut index = 0;
    while index < chars.len() {
        match chars[index] {
            '*' => {
                if !matches!(tokens.last(), Some(GlobToken::Star)) {
                    tokens.push(GlobToken::Star);
                }
                index += 1;
            }
            '?' => {
                tokens.push(GlobToken::One);
                index += 1;
            }
            '[' => {
                let mut end = index + 1;
                if end < chars.len() && chars[end] == '!' {
                    end += 1;
                }
                if end < chars.len() && chars[end] == ']' {
                    end += 1;
                }
                while end < chars.len() && chars[end] != ']' {
                    end += 1;
                }
                if end >= chars.len() {
                    tokens.push(GlobToken::Literal('['));
                    index += 1;
                    continue;
                }
                let mut content: Vec<char> = chars[index + 1..end].to_vec();
                let negated = content.first() == Some(&'!');
                if negated {
                    content.remove(0);
                }
                let mut ranges = Vec::new();
                let mut item = 0;
                while item < content.len() {
                    if item + 2 < content.len() && content[item + 1] == '-' {
                        if content[item] <= content[item + 2] {
                            ranges.push((content[item], content[item + 2]));
                        }
                        item += 3;
                    } else {
                        ranges.push((content[item], content[item]));
                        item += 1;
                    }
                }
                tokens.push(GlobToken::Class { negated, ranges });
                index = end + 1;
            }
            ch => {
                tokens.push(GlobToken::Literal(ch));
                index += 1;
            }
        }
    }
    tokens
}

fn glob_match(value: &str, pattern: &str) -> bool {
    let value: Vec<char> = value.chars().collect();
    let pattern = glob_tokens(pattern);
    let (mut value_index, mut pattern_index) = (0, 0);
    let mut star: Option<usize> = None;
    let mut retry_value = 0;
    while value_index < value.len() {
        if pattern_index < pattern.len()
            && token_matches(&pattern[pattern_index], value[value_index])
        {
            value_index += 1;
            pattern_index += 1;
        } else if pattern_index < pattern.len() && matches!(pattern[pattern_index], GlobToken::Star)
        {
            star = Some(pattern_index);
            pattern_index += 1;
            retry_value = value_index;
        } else if let Some(star) = star {
            pattern_index = star + 1;
            retry_value += 1;
            value_index = retry_value;
        } else {
            return false;
        }
    }
    while pattern_index < pattern.len() && matches!(pattern[pattern_index], GlobToken::Star) {
        pattern_index += 1;
    }
    pattern_index == pattern.len()
}

fn token_matches(token: &GlobToken, value: char) -> bool {
    match token {
        GlobToken::Literal(expected) => *expected == value,
        GlobToken::One => true,
        GlobToken::Star => false,
        GlobToken::Class { negated, ranges } => {
            let matched = ranges
                .iter()
                .any(|(start, end)| *start <= value && value <= *end);
            matched != *negated
        }
    }
}

fn excluded_markets() -> RwLockWriteGuard<'static, BTreeMap<String, BTreeSet<String>>> {
    static EXCLUDED: OnceLock<RwLock<BTreeMap<String, BTreeSet<String>>>> = OnceLock::new();
    EXCLUDED
        .get_or_init(|| RwLock::new(BTreeMap::new()))
        .write()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

fn unmapped_markets() -> RwLockWriteGuard<'static, IndexMap<String, u64>> {
    static UNMAPPED: OnceLock<RwLock<IndexMap<String, u64>>> = OnceLock::new();
    UNMAPPED
        .get_or_init(|| RwLock::new(IndexMap::new()))
        .write()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

fn unmapped_in_family() -> RwLockWriteGuard<'static, IndexMap<String, u64>> {
    static IN_FAMILY: OnceLock<RwLock<IndexMap<String, u64>>> = OnceLock::new();
    IN_FAMILY
        .get_or_init(|| RwLock::new(IndexMap::new()))
        .write()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

pub fn excluded_market_patterns(bookmaker: &str) -> BTreeSet<String> {
    excluded_markets()
        .get(bookmaker)
        .cloned()
        .unwrap_or_default()
}

pub fn excluded_markets_snapshot() -> BTreeMap<String, BTreeSet<String>> {
    excluded_markets().clone()
}

pub fn is_excluded(bookmaker: &str, source_id: impl Into<SourceId>, context: Option<&str>) -> bool {
    let patterns = excluded_markets().get(bookmaker).cloned();
    excluded_in(patterns.as_ref(), &source_id.into().key(), context)
}

pub fn record_unmapped(bookmaker: &str, source_id: impl Into<SourceId>, context: Option<&str>) {
    record_unmapped_with_options(bookmaker, source_id, context, None, None);
}

pub fn record_unmapped_with_options(
    bookmaker: &str,
    source_id: impl Into<SourceId>,
    context: Option<&str>,
    mode: Option<&str>,
    market_type: Option<&str>,
) {
    let source_id = source_id.into();
    if is_excluded(bookmaker, source_id.clone(), context) {
        return;
    }
    let in_family = mode.is_some_and(|mode| {
        if let Some(market_type) = market_type {
            registry().prices_type(bookmaker, mode, market_type)
        } else {
            let text = source_id.key();
            let Some((namespace, _)) = text.split_once(':') else {
                return false;
            };
            registry().prices_namespace(bookmaker, mode, &format!("{namespace}:"))
        }
    });
    let key = format!("{bookmaker}:{source_id}");
    *unmapped_markets().entry(key.clone()).or_default() += 1;
    if in_family {
        *unmapped_in_family().entry(key).or_default() += 1;
    }
}

pub fn unmapped_by_book() -> BTreeMap<String, IndexMap<String, u64>> {
    let snapshot = unmapped_markets().clone();
    let mut grouped: BTreeMap<String, IndexMap<String, u64>> = BTreeMap::new();
    for (key, count) in snapshot {
        let (bookmaker, source_id) = key.split_once(':').unwrap_or(("unknown", ""));
        grouped
            .entry(
                if bookmaker.is_empty() {
                    "unknown"
                } else {
                    bookmaker
                }
                .to_owned(),
            )
            .or_default()
            .insert(source_id.to_owned(), count);
    }
    grouped
}

pub fn unmapped_market_counts() -> IndexMap<String, u64> {
    unmapped_markets().clone()
}

pub fn unmapped_in_family_counts() -> IndexMap<String, u64> {
    unmapped_in_family().clone()
}

static GLOBAL_REGISTRY: OnceLock<RwLock<Option<Arc<MarketRegistry>>>> = OnceLock::new();

fn global_cell() -> &'static RwLock<Option<Arc<MarketRegistry>>> {
    GLOBAL_REGISTRY.get_or_init(|| RwLock::new(None))
}

pub fn install_global_registry(registry: Arc<MarketRegistry>) {
    *global_cell()
        .write()
        .unwrap_or_else(std::sync::PoisonError::into_inner) = Some(registry);
}

pub fn registry() -> Arc<MarketRegistry> {
    if let Some(registry) = global_cell()
        .read()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
        .clone()
    {
        return registry;
    }
    let loaded = Config::load(env!("CARGO_MANIFEST_DIR"))
        .and_then(|config| MarketRegistry::new(&config))
        .map(Arc::new)
        .unwrap_or_else(|_| {
            let capabilities: Capabilities =
                serde_json::from_str(include_str!("../config/engine_capabilities.json"))
                    .expect("bundled capabilities");
            Arc::new(
                MarketRegistry::from_values(&Value::Object(Map::new()), None, &capabilities)
                    .expect("empty registry"),
            )
        });
    install_global_registry(Arc::clone(&loaded));
    loaded
}

pub fn registered_spec(
    bookmaker: &str,
    mode: &str,
    source_id: impl Into<SourceId>,
    market_type: &str,
    line: Option<f64>,
) -> Option<MarketSpec> {
    let source_id = source_id.into();
    let current = registry();
    let spec = current.lookup_type(bookmaker, mode, source_id.clone(), market_type, line);
    if spec.is_none() && !current.has_source_id(bookmaker, mode, source_id.clone()) {
        record_unmapped_with_options(bookmaker, source_id, None, Some(mode), Some(market_type));
    }
    spec
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn config() -> Config {
        let capabilities: Capabilities =
            serde_json::from_str(include_str!("../config/engine_capabilities.json")).unwrap();
        let mut files = BTreeMap::new();
        files.insert(
            "config/bookmaker_markets.json".to_owned(),
            json!({"book": {"prematch": {"over_under_2_5": {"ids": [5], "labels": ["Over 2.5", "Under 2.5"]}}}}),
        );
        Config {
            root: PathBuf::from("."),
            capabilities,
            files,
            errors: Vec::new(),
            deeplink_override: None,
        }
    }

    #[test]
    fn generated_accepted_provenance_overrides_hand_row() {
        let hand = json!({"book": {"prematch": {"over_under_2_5": {"ids": [5]}}}});
        let generated = json!({"book": {"prematch": {"over_under_2_5": {
            "ids": [5], "line": 2.5, "_provenance": {"status": "accepted", "claim": "x"}
        }}}});
        let registry =
            MarketRegistry::from_values(&hand, Some(&generated), &config().capabilities).unwrap();
        let spec = registry.lookup("book", "prematch", 5, None).unwrap();
        assert!(spec.generated);
        assert_eq!(spec.line, Some(2.5));
        assert!(registry.generated_rows.contains("book/prematch/5"));
    }

    #[test]
    fn generated_rows_without_accepted_provenance_are_ignored() {
        let hand = json!({"book": {"prematch": {"1x2": {"ids": [1]}}}});
        for provenance in [json!({}), json!({"status": "rejected"})] {
            let generated = json!({"book": {"prematch": {"1x2": {
                "ids": [99], "_provenance": provenance
            }}}});
            let registry =
                MarketRegistry::from_values(&hand, Some(&generated), &config().capabilities)
                    .unwrap();
            assert!(!registry.has_source_id("book", "prematch", 99));
            assert!(registry.has_source_id("book", "prematch", 1));
        }
    }

    #[test]
    fn source_ids_lines_and_modes_stay_scoped() {
        let hand = json!({"book": {
            "prematch": {
                "over_under_1_5": {"ids": [137], "line": 1.5},
                "over_under_2_5": {"ids": [137], "line": 2.5}
            },
            "live": {"1x2": {"ids": ["ofb:fs"]}}
        }});
        let registry = MarketRegistry::from_values(&hand, None, &config().capabilities).unwrap();
        assert_eq!(registry.specs_for("book", "prematch", 137).len(), 2);
        assert_eq!(
            registry
                .lookup("book", "prematch", 137, Some(2.5))
                .unwrap()
                .market_type,
            "over_under_2_5"
        );
        assert_eq!(
            registry.lookup_type("book", "prematch", 137, "over_under_1_5", Some(2.5)),
            None
        );
        assert!(registry.prices_namespace("book", "live", "ofb:"));
        assert!(!registry.prices_namespace("book", "prematch", "ofb:"));
        assert!(!registry.has_source_id("book", "live", 137));
    }

    #[test]
    fn exclusion_globs_match_python_fnmatch_cases() {
        let patterns: BTreeSet<String> = [
            "30",
            "ofb:fgs",
            "*finale*",
            "utakmica i *",
            "tko *",
            "gol?",
            "[ab]x",
        ]
        .into_iter()
        .map(str::to_owned)
        .collect();
        for (value, expected) in [
            ("30", true),
            ("300", false),
            ("ofb:fgs", true),
            ("ofb:fgsx", false),
            ("pol finale", true),
            ("utakmica i ", true),
            ("utakmica", false),
            ("tko ", true),
            ("tko daje gol", true),
            ("gol1", true),
            ("gol", false),
            ("ax", true),
            ("cx", false),
            ("", false),
        ] {
            assert_eq!(matches_any(value, &patterns), expected, "{value}");
            assert_eq!(matches_any(value, &patterns), expected, "memoized {value}");
        }
        assert!(glob_match("a/b", "*"));
        assert!(glob_match("]", "[]]"));
        assert!(glob_match("x", "[!a]"));
        assert!(!glob_match("a", "[!a]"));
    }

    #[test]
    fn malformed_base_rows_fail_instead_of_enabling_pricing() {
        let capabilities = config().capabilities;
        for hand in [
            json!([]),
            json!({"book": {"prematch": []}}),
            json!({"book": {"prematch": {"not_a_market": {"ids": [1]}}}}),
            json!({"book": {"prematch": {"1x2": {"ids": "1"}}}}),
            json!({"book": {"prematch": {"1x2": {"ids": [1], "min_legs": 0}}}}),
        ] {
            assert!(MarketRegistry::from_values(&hand, None, &capabilities).is_err());
        }
    }

    #[test]
    fn missing_base_declarations_are_an_error() {
        let mut config = config();
        config.files.remove("config/bookmaker_markets.json");
        config
            .errors
            .push("config/bookmaker_markets.json: missing".into());
        assert!(MarketRegistry::new(&config).is_err());
    }

    #[test]
    fn malformed_generated_rows_do_not_enable_pricing() {
        let hand = json!({"book": {"prematch": {"1x2": {"ids": [1]}}}});
        for row in [
            json!({"ids": [99], "line": "not-a-line", "_provenance": {"status": "accepted"}}),
            json!({"ids": "99", "_provenance": {"status": "accepted"}}),
            json!({"ids": [99], "min_legs": 0, "_provenance": {"status": "accepted"}}),
        ] {
            let generated = json!({"book": {"prematch": {"1x2": row}}});
            let registry =
                MarketRegistry::from_values(&hand, Some(&generated), &config().capabilities)
                    .unwrap();
            assert!(!registry.has_source_id("book", "prematch", 99));
            assert!(registry.has_source_id("book", "prematch", 1));
        }
    }

    #[test]
    fn numeric_and_string_ids_share_an_index_but_keep_their_values() {
        let hand = json!({"book": {"prematch": {"1x2": {"ids": [5, "5"]}}}});
        let registry = MarketRegistry::from_values(&hand, None, &config().capabilities).unwrap();
        assert_eq!(registry.ids_for("book", "prematch", "1x2").len(), 2);
        assert!(registry.has_source_id("book", "prematch", 5));
        assert!(registry.has_source_id("book", "prematch", "5"));
        assert_eq!(registry.specs_for("book", "prematch", 5).len(), 2);
    }

    #[test]
    fn exclusions_cover_ids_and_context_without_rejecting_known_ids() {
        let hand = json!({
            "_excluded": {"book": [136, "*finale*", "utakmica i *"]},
            "book": {"prematch": {"1x2": {"ids": [1]}}}
        });
        let registry = MarketRegistry::from_values(&hand, None, &config().capabilities).unwrap();
        assert!(registry.is_excluded("book", 136, None));
        assert!(registry.is_excluded("book", 999, Some("Polu FINALE")));
        assert!(registry.is_excluded("book", 999, Some("UTAKMICA I KUP")));
        assert!(!registry.is_excluded("book", 999, Some("UTAKMICA")));
        assert!(registry.has_source_id("book", "prematch", 1));
    }

    #[test]
    fn real_registry_is_loaded_from_declarations() {
        let config = Config::load(env!("CARGO_MANIFEST_DIR")).unwrap();
        let registry = MarketRegistry::new(&config).unwrap();
        for (bookmaker, capability) in &config.capabilities.books {
            assert!(registry.has_mode(bookmaker, "prematch"), "{bookmaker}");
            // Formula and EVLBet are prematch-only by declaration; every
            // other book has a live registry section.
            if capability.live_coverage {
                assert!(registry.has_mode(bookmaker, "live"), "{bookmaker}");
            }
        }
    }
}
