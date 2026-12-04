//! Deep-link declarations, URL construction and link settlement.
//!
//! This is a port of `engine/deeplinks.py`.  The declaration file is the only
//! authority for a book's route: missing files, malformed JSON and malformed
//! declarations grant no trust.  A browser proof is supplied by the caller;
//! this module never performs I/O to a bookmaker.

use crate::config::Config;
use crate::evidence::now_epoch;
use crate::models::Match;
use crate::time::datetime_utc;
use chrono::{NaiveDate, SecondsFormat};
use indexmap::IndexMap;
use serde::Serialize;
use serde_json::{Map, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

pub const DEEPLINK_CONFIG_PATH: &str = "config/bookmaker_deeplinks.json";

pub const REASON_VERIFIED_LINK: &str = "verified_link";
pub const REASON_ROUTE_PATTERN_VERIFIED: &str = "route_pattern_verified";
pub const REASON_NO_EVENT_LINK: &str = "no_event_link";
pub const REASON_LINK_UNVERIFIED: &str = "link_unverified";

/// The gate's link decision and its exact evidence vocabulary.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct LinkSettlement {
    pub settled: bool,
    pub reason: &'static str,
}

impl LinkSettlement {
    fn new(settled: bool, reason: &'static str) -> Self {
        Self { settled, reason }
    }
}

/// Provenance of the declaration map currently in force.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct DeclarationSource {
    pub path: String,
    pub loaded_at: Option<String>,
    pub source_mtime: Option<f64>,
    pub current_mtime: Option<f64>,
    pub source_size: Option<u64>,
    pub stale: bool,
    pub error: Option<String>,
}

/// The declaration answer exposed for one book by the health/effective map.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EffectiveDeclaration {
    pub loaded_at: Option<String>,
    pub source_mtime: Option<f64>,
    pub stale: bool,
    pub configured: bool,
    pub supports_event_id: Option<bool>,
    pub declared_no_event_id: bool,
}

/// One row of the dated declaration audit.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct DeclarationAudit {
    pub bookmaker: String,
    pub verified_at: String,
    pub age_days: Option<i64>,
    pub max_age_days: i64,
    pub stale: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct FileSignature {
    modified: SystemTime,
    size: u64,
}

impl FileSignature {
    fn mtime_seconds(self) -> Option<f64> {
        match self.modified.duration_since(UNIX_EPOCH) {
            Ok(duration) => {
                Some(duration.as_secs() as f64 + f64::from(duration.subsec_nanos()) / 1e9)
            }
            Err(error) => {
                let duration = error.duration();
                Some(-(duration.as_secs() as f64 + f64::from(duration.subsec_nanos()) / 1e9))
            }
        }
    }
}

#[derive(Debug)]
struct DeclarationState {
    declarations: Map<String, Value>,
    signature: Option<FileSignature>,
    source_mtime: Option<f64>,
    loaded_at: Option<String>,
    error: Option<String>,
}

/// Reloadable deep-link declaration store.
///
/// `new` resolves the declaration path from [`Config`] and reads the file
/// represented by its current signature.  Subsequent lookups reload when the
/// file's mtime or size changes.  A failed reload replaces the old map with an
/// empty one, exactly as the Python store does, so a previously trusted
/// declaration cannot survive a broken edit.
#[derive(Debug, Clone)]
pub struct Deeplinks {
    path: PathBuf,
    state: Arc<Mutex<DeclarationState>>,
}

impl Deeplinks {
    pub fn new(config: &Config) -> Self {
        let joined = config.root.join(DEEPLINK_CONFIG_PATH);
        let path = std::path::absolute(&joined).unwrap_or(joined);
        if let Some(declarations) = &config.deeplink_override {
            let (declarations, error) = match declarations.as_object() {
                Some(declarations) => (declarations.clone(), None),
                None => (
                    Map::new(),
                    Some("ValueError: declaration file must be a JSON object".to_owned()),
                ),
            };
            return Self {
                path,
                state: Arc::new(Mutex::new(DeclarationState {
                    declarations,
                    signature: None,
                    source_mtime: None,
                    loaded_at: None,
                    error,
                })),
            };
        }
        let signature = file_signature(&path);
        // Read the file represented by this signature rather than trusting a
        // possibly older Config snapshot.  Otherwise an edit between
        // Config::load and Deeplinks::new could inherit trust under the new
        // signature and incorrectly report `stale: false`.
        let (declarations, error) = match &signature {
            Ok(_) => read_declarations(&path),
            Err(error) => (Map::new(), Some(error.clone())),
        };
        let source_mtime = signature.as_ref().ok().and_then(|sig| sig.mtime_seconds());

        Self {
            path,
            state: Arc::new(Mutex::new(DeclarationState {
                declarations,
                signature: signature.as_ref().ok().copied(),
                source_mtime,
                loaded_at: Some(python_iso_now()),
                error,
            })),
        }
    }

    /// Settle one listing's per-event link in the gate's exact branch order.
    ///
    /// `proof` must be fresh browser evidence.  In particular, cache restore
    /// must read its proof store rather than trusting a persisted
    /// `Match::deep_link_verified` snapshot.
    pub fn settle_link(
        &self,
        bookmaker: &str,
        event_id: &str,
        url: &str,
        proof: bool,
    ) -> LinkSettlement {
        let state = self.load_state();
        let cfg = declared_config(&state.declarations, bookmaker);

        if proof {
            return LinkSettlement::new(true, REASON_VERIFIED_LINK);
        }
        if cfg.get("route_pattern_verified").and_then(Value::as_bool) == Some(true)
            && !event_id.is_empty()
        {
            return LinkSettlement::new(true, REASON_ROUTE_PATTERN_VERIFIED);
        }
        if cfg.get("supports_event_id").and_then(Value::as_bool) == Some(false) {
            return LinkSettlement::new(true, REASON_NO_EVENT_LINK);
        }
        if cfg.get("supports_event_id").and_then(Value::as_bool) == Some(true)
            || !event_id.is_empty()
            || !url.is_empty()
        {
            return LinkSettlement::new(false, REASON_LINK_UNVERIFIED);
        }
        LinkSettlement::new(false, REASON_NO_EVENT_LINK)
    }

    /// Convenience bridge for the certainty gate's `Match` input.
    pub fn settle_match(&self, listing: &Match) -> LinkSettlement {
        self.settle_link(
            &listing.bookmaker,
            &listing.event_id,
            &listing.url,
            listing.deep_link_verified,
        )
    }

    /// Whether the declaration explicitly claims a per-event route.
    pub fn supports_event_id(&self, bookmaker: &str) -> bool {
        let state = self.load_state();
        declared_config(&state.declarations, bookmaker)
            .get("supports_event_id")
            .and_then(Value::as_bool)
            == Some(true)
    }

    /// Whether the declaration explicitly proves that no per-event route exists.
    ///
    /// Only the JSON boolean `false` counts.  Missing, null, string and numeric
    /// values all answer `false` and therefore leave the link gate blocking.
    pub fn declares_no_event_id(&self, bookmaker: &str) -> bool {
        let state = self.load_state();
        declared_config(&state.declarations, bookmaker)
            .get("supports_event_id")
            .and_then(Value::as_bool)
            == Some(false)
    }

    /// Whether a browser-proven route pattern is declared for this book.
    pub fn declares_route_pattern_verified(&self, bookmaker: &str) -> bool {
        let state = self.load_state();
        declared_config(&state.declarations, bookmaker)
            .get("route_pattern_verified")
            .and_then(Value::as_bool)
            == Some(true)
    }

    /// The declaration's manually checked date, or an empty string.
    pub fn declaration_verified_at(&self, bookmaker: &str) -> String {
        let state = self.load_state();
        declaration_verified_at_from(&state.declarations, bookmaker)
    }

    /// Build a declared event URL, or the declared non-event fallback.
    ///
    /// The error strings mirror the Python `ValueError`s.  Event ids are quoted
    /// with `urllib.parse.quote(..., safe="")` semantics before substitution.
    pub fn build_event_url(
        &self,
        bookmaker: &str,
        event_id: Option<&str>,
        base_url: &str,
        live: bool,
    ) -> Result<String, String> {
        let state = self.load_state();
        let cfg = declared_config(&state.declarations, bookmaker);
        let normalized_event_id = event_id.unwrap_or_default();

        // This branch deliberately uses Python truthiness, not the gate's strict
        // boolean predicate.  It is how engine/deeplinks.py treats malformed
        // supports_event_id values while constructing a URL.
        if !python_truthy(cfg.get("supports_event_id")) {
            let selected = if live {
                cfg.get("template_live")
                    .filter(|value| python_truthy(Some(value)))
                    .or_else(|| cfg.get("template"))
            } else {
                cfg.get("template")
            };
            return Ok(selected
                .and_then(Value::as_str)
                .filter(|template| !template.is_empty())
                .map(str::to_owned)
                .unwrap_or_else(|| base_url_normalized(base_url)));
        }

        if normalized_event_id.is_empty() {
            return Ok(fallback_url(cfg, base_url));
        }

        let key = if live { "template_live" } else { "template" };
        let template = cfg.get(key);
        if live && template.is_none_or(Value::is_null) {
            return Ok(fallback_url(cfg, base_url));
        }
        let template = template
            .and_then(Value::as_str)
            .filter(|template| !template.is_empty())
            .ok_or_else(|| format!("Deep-link config for {bookmaker} is missing {key}"))?;
        if !template.contains("{event_id}") {
            return Err(format!(
                "Deep-link config for {bookmaker} must contain an event_id placeholder"
            ));
        }

        let encoded_event_id = quote_event_id(normalized_event_id);
        format_python_template(template, &encoded_event_id).map_err(|_| {
            format!(
                "Invalid deep-link template for {bookmaker}: {}",
                python_repr(template)
            )
        })
    }

    /// Return one audit row per requested book, preserving order and duplicates.
    pub fn declaration_audit(
        &self,
        bookmakers: &[&str],
        max_age_days: i64,
        today: Option<NaiveDate>,
    ) -> Vec<DeclarationAudit> {
        let state = self.load_state();
        let today = today.unwrap_or_else(|| datetime_utc(now_epoch()).naive_utc().date());
        bookmakers
            .iter()
            .map(|bookmaker| {
                let verified_at = declaration_verified_at_from(&state.declarations, bookmaker);
                let checked = parse_iso_date(&verified_at);
                let age_days =
                    checked.map(|checked| today.signed_duration_since(checked).num_days());
                DeclarationAudit {
                    bookmaker: (*bookmaker).to_owned(),
                    verified_at,
                    age_days,
                    max_age_days,
                    stale: age_days.is_none_or(|age| age > max_age_days),
                }
            })
            .collect()
    }

    /// Return the declaration answer and file provenance the gate is using.
    ///
    /// Requested books come first; configured books omitted by the caller are
    /// appended so a partial request cannot hide a declaration.
    pub fn effective_deeplink_declarations(
        &self,
        bookmakers: Option<&[&str]>,
    ) -> IndexMap<String, EffectiveDeclaration> {
        let state = self.load_state();
        let current_signature = file_signature(&self.path);
        let source = declaration_source_locked(&self.path, &state, &current_signature);

        let mut names: Vec<String> = bookmakers
            .unwrap_or_default()
            .iter()
            .map(|name| (*name).to_owned())
            .collect();
        for name in state.declarations.keys() {
            if !names.contains(name) {
                names.push(name.clone());
            }
        }

        let mut result = IndexMap::new();
        for name in names {
            let declared = state.declarations.get(&name);
            let configured = declared.is_some_and(Value::is_object);
            let raw_supports = declared
                .and_then(Value::as_object)
                .and_then(|cfg| cfg.get("supports_event_id"))
                .and_then(Value::as_bool);
            result.insert(
                name,
                EffectiveDeclaration {
                    loaded_at: source.loaded_at.clone(),
                    source_mtime: source.source_mtime,
                    stale: source.stale,
                    configured,
                    supports_event_id: raw_supports,
                    declared_no_event_id: raw_supports == Some(false),
                },
            );
        }
        result
    }

    /// Describe the declaration file and the map currently in force.
    pub fn deeplink_declaration_source(&self) -> DeclarationSource {
        let state = self.load_state();
        let current_signature = file_signature(&self.path);
        declaration_source_locked(&self.path, &state, &current_signature)
    }

    fn load_state(&self) -> std::sync::MutexGuard<'_, DeclarationState> {
        let mut state = self.state.lock().unwrap_or_else(|error| error.into_inner());
        // A None loaded_at is the synthetic-map seam used by unit tests: like
        // Python's injected cache, it is an explicit override, not a file map.
        if state.loaded_at.is_some() {
            let current_signature = file_signature(&self.path);
            if current_signature.as_ref().ok().copied() != state.signature {
                replace_from_file(&self.path, &mut state, current_signature);
            }
        }
        state
    }
}

fn declared_config<'a>(
    declarations: &'a Map<String, Value>,
    bookmaker: &str,
) -> &'a Map<String, Value> {
    static EMPTY: std::sync::LazyLock<Map<String, Value>> = std::sync::LazyLock::new(Map::new);
    declarations
        .get(bookmaker)
        .and_then(Value::as_object)
        .unwrap_or(&EMPTY)
}

fn declaration_verified_at_from(declarations: &Map<String, Value>, bookmaker: &str) -> String {
    declared_config(declarations, bookmaker)
        .get("verified_at")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

fn file_signature(path: &Path) -> Result<FileSignature, String> {
    let metadata =
        fs::metadata(path).map_err(|error| format!("OSError: {}: {error}", path.display()))?;
    let modified = metadata
        .modified()
        .map_err(|error| format!("OSError: {}: {error}", path.display()))?;
    Ok(FileSignature {
        modified,
        size: metadata.len(),
    })
}

fn declarations_from_value(value: &Value) -> (Map<String, Value>, Option<String>) {
    match value.as_object() {
        Some(declarations) => (declarations.clone(), None),
        None => (
            Map::new(),
            Some("ValueError: declaration file must contain a JSON object".to_owned()),
        ),
    }
}

fn read_declarations(path: &Path) -> (Map<String, Value>, Option<String>) {
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) => {
            return (
                Map::new(),
                Some(format!("OSError: {}: {error}", path.display())),
            );
        }
    };
    let value: Value = match serde_json::from_slice(&bytes) {
        Ok(value) => value,
        Err(error) => {
            return (
                Map::new(),
                Some(format!("JSONDecodeError: {}: {error}", path.display())),
            );
        }
    };
    declarations_from_value(&value)
}

fn replace_from_file(
    path: &Path,
    state: &mut DeclarationState,
    signature: Result<FileSignature, String>,
) {
    state.loaded_at = Some(python_iso_now());
    match signature {
        Ok(signature) => {
            let (declarations, error) = read_declarations(path);
            state.declarations = declarations;
            state.signature = Some(signature);
            state.source_mtime = signature.mtime_seconds();
            state.error = error;
        }
        Err(error) => {
            state.declarations = Map::new();
            state.signature = None;
            state.source_mtime = None;
            state.error = Some(error);
        }
    }
}

fn declaration_source_locked(
    path: &Path,
    state: &DeclarationState,
    current_signature: &Result<FileSignature, String>,
) -> DeclarationSource {
    let current = current_signature.as_ref().ok().copied();
    DeclarationSource {
        path: path.display().to_string(),
        loaded_at: state.loaded_at.clone(),
        source_mtime: state.source_mtime,
        current_mtime: current.and_then(FileSignature::mtime_seconds),
        source_size: state.signature.map(|signature| signature.size),
        stale: state.error.is_some() || current != state.signature,
        error: state.error.clone(),
    }
}

fn python_iso_now() -> String {
    let now = datetime_utc(now_epoch());
    let precision = if now.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    now.to_rfc3339_opts(precision, false)
}

fn python_truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(value)) => *value,
        Some(Value::Number(value)) => value.as_f64().is_none_or(|number| number != 0.0),
        Some(Value::String(value)) => !value.is_empty(),
        Some(Value::Array(value)) => !value.is_empty(),
        Some(Value::Object(value)) => !value.is_empty(),
    }
}

fn base_url_normalized(base_url: &str) -> String {
    format!("{}/", base_url.trim_end_matches('/'))
}

fn fallback_url(cfg: &Map<String, Value>, base_url: &str) -> String {
    cfg.get("fallback")
        .and_then(Value::as_str)
        .filter(|fallback| !fallback.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| base_url_normalized(base_url))
}

fn quote_event_id(event_id: &str) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut quoted = String::with_capacity(event_id.len());
    for byte in event_id.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.' | b'-' | b'~') {
            quoted.push(char::from(byte));
        } else {
            quoted.push('%');
            quoted.push(char::from(HEX[(byte >> 4) as usize]));
            quoted.push(char::from(HEX[(byte & 0x0f) as usize]));
        }
    }
    quoted
}

fn parse_iso_date(value: &str) -> Option<NaiveDate> {
    // Python 3.11's date.fromisoformat accepts calendar dates in extended or
    // basic form and ISO week dates in extended or basic form.  It rejects
    // reduced precision and non-zero-padded components; chrono's strptime is
    // more permissive about padding, so check the shape first.
    let bytes = value.as_bytes();
    let digits = |indices: &[usize]| {
        indices
            .iter()
            .all(|index| bytes.get(*index).is_some_and(u8::is_ascii_digit))
    };
    match bytes.len() {
        10 if bytes[4] == b'-' && bytes[7] == b'-' && digits(&[0, 1, 2, 3, 5, 6, 8, 9]) => {
            NaiveDate::parse_from_str(value, "%Y-%m-%d").ok()
        }
        8 if digits(&[0, 1, 2, 3, 4, 5, 6, 7]) => NaiveDate::parse_from_str(value, "%Y%m%d").ok(),
        10 if bytes[4] == b'-'
            && bytes[5] == b'W'
            && bytes[8] == b'-'
            && digits(&[0, 1, 2, 3, 6, 7, 9]) =>
        {
            NaiveDate::parse_from_str(value, "%G-W%V-%u").ok()
        }
        8 if bytes[4] == b'W' && digits(&[0, 1, 2, 3, 5, 6, 7]) => {
            NaiveDate::parse_from_str(value, "%GW%V%u").ok()
        }
        _ => None,
    }
}

fn python_repr(value: &str) -> String {
    let quote = if value.contains('\'') && !value.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut rendered = String::from(quote);
    for ch in value.chars() {
        match ch {
            '\\' => rendered.push_str("\\\\"),
            '\n' => rendered.push_str("\\n"),
            '\r' => rendered.push_str("\\r"),
            '\t' => rendered.push_str("\\t"),
            '\'' if quote == '\'' => rendered.push_str("\\'"),
            '"' if quote == '"' => rendered.push_str("\\\""),
            ch if ch.is_control() => {
                let code = ch as u32;
                if code <= 0xff {
                    rendered.push_str(&format!("\\x{code:02x}"));
                } else if code <= 0xffff {
                    rendered.push_str(&format!("\\u{code:04x}"));
                } else {
                    rendered.push_str(&format!("\\U{code:08x}"));
                }
            }
            ch => rendered.push(ch),
        }
    }
    rendered.push(quote);
    rendered
}

/// The useful subset of Python's `str.format` grammar for a URL template.
///
/// It supports escaped braces, the `event_id` field (including an integer
/// string index), `!s`/`!r`/`!a`, nested replacement fields in the format spec,
/// and Python string fill/alignment/width/precision/`s` formatting.  Anything
/// outside that grammar is rejected; `build_event_url` wraps it in the same
/// invalid-template error as Python.
fn format_python_template(template: &str, event_id: &str) -> Result<String, ()> {
    let chars: Vec<char> = template.chars().collect();
    let mut output = String::new();
    let mut index = 0;
    while index < chars.len() {
        match chars[index] {
            '{' if chars.get(index + 1) == Some(&'{') => {
                output.push('{');
                index += 2;
            }
            '{' => {
                let (field, next) = format_replacement(&chars, index + 1, event_id)?;
                output.push_str(&field);
                index = next;
            }
            '}' if chars.get(index + 1) == Some(&'}') => {
                output.push('}');
                index += 2;
            }
            '}' => return Err(()),
            ch => {
                output.push(ch);
                index += 1;
            }
        }
    }
    Ok(output)
}

fn format_replacement(chars: &[char], start: usize, event_id: &str) -> Result<(String, usize), ()> {
    let mut index = start;
    let field_start = index;
    while index < chars.len() && !matches!(chars[index], '!' | ':' | '}' | '{') {
        index += 1;
    }
    if index == field_start || index == chars.len() {
        return Err(());
    }
    let field_name: String = chars[field_start..index].iter().collect();
    let mut value = resolve_event_field(&field_name, event_id)?;

    if chars[index] == '!' {
        index += 1;
        let conversion = chars.get(index).copied().ok_or(())?;
        index += 1;
        value = match conversion {
            's' => value,
            'r' => python_repr(&value),
            'a' => python_repr(&value),
            _ => return Err(()),
        };
        if index < chars.len() && !matches!(chars[index], ':' | '}') {
            return Err(());
        }
    }

    if chars.get(index) == Some(&':') {
        index += 1;
        let spec_start = index;
        let mut depth = 0usize;
        while index < chars.len() {
            match chars[index] {
                '{' if chars.get(index + 1) == Some(&'{') => index += 2,
                '{' => {
                    depth += 1;
                    index += 1;
                }
                '}' if depth == 0 => break,
                '}' => {
                    depth -= 1;
                    index += 1;
                }
                _ => index += 1,
            }
        }
        if index == chars.len() || depth != 0 {
            return Err(());
        }
        let raw_spec: String = chars[spec_start..index].iter().collect();
        let spec = format_python_template(&raw_spec, event_id)?;
        value = format_python_string(&value, &spec)?;
    }

    if chars.get(index) != Some(&'}') {
        return Err(());
    }
    Ok((value, index + 1))
}

fn resolve_event_field(field_name: &str, event_id: &str) -> Result<String, ()> {
    let Some(remainder) = field_name.strip_prefix("event_id") else {
        return Err(());
    };
    if remainder.is_empty() {
        return Ok(event_id.to_owned());
    }
    let digits = remainder
        .strip_prefix('[')
        .and_then(|value| value.strip_suffix(']'))
        .filter(|value| !value.is_empty() && value.bytes().all(|byte| byte.is_ascii_digit()))
        .ok_or(())?;
    let index: usize = digits.parse().map_err(|_| ())?;
    event_id
        .chars()
        .nth(index)
        .map(|ch| ch.to_string())
        .ok_or(())
}

fn format_python_string(value: &str, spec: &str) -> Result<String, ()> {
    let chars: Vec<char> = spec.chars().collect();
    if chars.is_empty() {
        return Ok(value.to_owned());
    }

    let mut index = 0usize;
    let mut fill = ' ';
    let mut alignment = '<';
    let mut explicit_alignment = false;

    if chars.len() >= 2 && matches!(chars[1], '<' | '>' | '^') {
        fill = chars[0];
        alignment = chars[1];
        explicit_alignment = true;
        index = 2;
    } else if matches!(chars[0], '<' | '>' | '^') {
        alignment = chars[0];
        explicit_alignment = true;
        index = 1;
    }

    if chars.get(index) == Some(&'0') {
        if !explicit_alignment {
            fill = '0';
        }
        index += 1;
    }
    if matches!(
        chars.get(index),
        Some('+' | '-' | ' ' | '#' | ',' | '_' | 'z')
    ) {
        return Err(());
    }

    let width_start = index;
    while chars.get(index).is_some_and(|ch| ch.is_ascii_digit()) {
        index += 1;
    }
    let width = if width_start == index {
        0
    } else {
        chars[width_start..index]
            .iter()
            .collect::<String>()
            .parse::<usize>()
            .map_err(|_| ())?
    };

    let precision = if chars.get(index) == Some(&'.') {
        index += 1;
        let precision_start = index;
        while chars.get(index).is_some_and(|ch| ch.is_ascii_digit()) {
            index += 1;
        }
        if precision_start == index {
            return Err(());
        }
        Some(
            chars[precision_start..index]
                .iter()
                .collect::<String>()
                .parse::<usize>()
                .map_err(|_| ())?,
        )
    } else {
        None
    };

    if index < chars.len() && chars[index] != 's' {
        return Err(());
    }
    if index < chars.len() {
        index += 1;
    }
    if index != chars.len() {
        return Err(());
    }

    let mut rendered: String = value
        .chars()
        .take(precision.unwrap_or(usize::MAX))
        .collect();
    let length = rendered.chars().count();
    if width <= length {
        return Ok(rendered);
    }
    let padding = width - length;
    match alignment {
        '<' => {
            rendered.extend(std::iter::repeat_n(fill, padding));
            Ok(rendered)
        }
        '>' => {
            let mut result = String::new();
            result.extend(std::iter::repeat_n(fill, padding));
            result.push_str(&rendered);
            Ok(result)
        }
        '^' => {
            let left = padding / 2;
            let right = padding - left;
            let mut result = String::new();
            result.extend(std::iter::repeat_n(fill, left));
            result.push_str(&rendered);
            result.extend(std::iter::repeat_n(fill, right));
            Ok(result)
        }
        _ => Err(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use tempfile::tempdir;

    fn synthetic(value: Value) -> Deeplinks {
        let (declarations, error) = declarations_from_value(&value);
        Deeplinks {
            path: PathBuf::from("synthetic/bookmaker_deeplinks.json"),
            state: Arc::new(Mutex::new(DeclarationState {
                declarations,
                signature: None,
                source_mtime: None,
                loaded_at: None,
                error,
            })),
        }
    }

    fn test_capabilities() -> crate::capabilities::Capabilities {
        serde_json::from_value(json!({
            "schema": 1,
            "thresholds": {
                "kickoff_window_minutes": 180,
                "verified_kickoff_minutes": 30,
                "team_match_min_percent": 80,
                "group_min_confidence_percent": 80,
                "alias_window_minutes": 60,
                "similarity_floor": 80,
                "min_profit_percent": 1,
                "dust_profit_percent": 0,
                "max_surebet_profit_percent": 100,
                "max_two_source_profit_percent": 50,
                "expiry_buffer_minutes": 5,
                "prematch_expiry_buffer_minutes": 10,
                "odds_ttl_seconds": 60,
                "live_odds_ttl_seconds": 30,
                "stale_unchanged_scans": 3,
                "auto_learn_mappings": false,
                "min_learn_matches": 2,
                "default_investment": 100,
                "price_guard_threshold": 0.1
            },
            "books": {},
            "sports": {},
            "markets": {}
        }))
        .unwrap()
    }

    fn config_at(root: &Path, declarations: Option<Value>) -> Config {
        let mut files = std::collections::BTreeMap::new();
        if let Some(declarations) = declarations {
            files.insert(DEEPLINK_CONFIG_PATH.to_owned(), declarations);
        }
        Config {
            root: root.to_path_buf(),
            capabilities: test_capabilities(),
            files,
            errors: Vec::new(),
            deeplink_override: None,
        }
    }

    fn write_declarations(root: &Path, text: &str) {
        let path = root.join(DEEPLINK_CONFIG_PATH);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn settlement(settled: bool, reason: &'static str) -> LinkSettlement {
        LinkSettlement { settled, reason }
    }

    #[test]
    fn every_link_verification_state_has_the_exact_reason_and_order() {
        let links = synthetic(json!({
            "no_route": {"supports_event_id": false},
            "pattern": {"supports_event_id": true, "route_pattern_verified": true},
            "unproven": {"supports_event_id": true},
            "pattern_without_support": {"route_pattern_verified": true}
        }));

        let cases = [
            (
                "no_route",
                "",
                "",
                true,
                settlement(true, REASON_VERIFIED_LINK),
            ),
            (
                "pattern",
                "42",
                "",
                true,
                settlement(true, REASON_VERIFIED_LINK),
            ),
            (
                "unproven",
                "42",
                "",
                true,
                settlement(true, REASON_VERIFIED_LINK),
            ),
            (
                "silent",
                "",
                "",
                true,
                settlement(true, REASON_VERIFIED_LINK),
            ),
            (
                "pattern",
                "42",
                "",
                false,
                settlement(true, REASON_ROUTE_PATTERN_VERIFIED),
            ),
            (
                "pattern",
                "",
                "",
                false,
                settlement(false, REASON_LINK_UNVERIFIED),
            ),
            (
                "no_route",
                "",
                "",
                false,
                settlement(true, REASON_NO_EVENT_LINK),
            ),
            (
                "no_route",
                "42",
                "https://fallback.test/",
                false,
                settlement(true, REASON_NO_EVENT_LINK),
            ),
            (
                "unproven",
                "42",
                "",
                false,
                settlement(false, REASON_LINK_UNVERIFIED),
            ),
            (
                "unproven",
                "",
                "",
                false,
                settlement(false, REASON_LINK_UNVERIFIED),
            ),
            (
                "silent",
                "42",
                "",
                false,
                settlement(false, REASON_LINK_UNVERIFIED),
            ),
            (
                "silent",
                "",
                "https://event.test/42",
                false,
                settlement(false, REASON_LINK_UNVERIFIED),
            ),
            (
                "silent",
                "",
                "",
                false,
                settlement(false, REASON_NO_EVENT_LINK),
            ),
            (
                "pattern_without_support",
                "42",
                "",
                false,
                settlement(true, REASON_ROUTE_PATTERN_VERIFIED),
            ),
            (
                "pattern_without_support",
                "",
                "",
                false,
                settlement(false, REASON_NO_EVENT_LINK),
            ),
        ];
        for (bookmaker, event_id, url, proof, expected) in cases {
            assert_eq!(
                links.settle_link(bookmaker, event_id, url, proof),
                expected,
                "{bookmaker:?}, event_id={event_id:?}, url={url:?}, proof={proof}"
            );
        }
    }

    #[test]
    fn malformed_declarations_and_booleans_fail_closed() {
        let links = synthetic(json!({
            "missing": {},
            "nulled": {"supports_event_id": null},
            "stringy": {"supports_event_id": "false"},
            "numeric": {"supports_event_id": 0},
            "array": {"supports_event_id": []},
            "object": {"supports_event_id": {}},
            "not_an_object": [],
            "declared": {"supports_event_id": false},
            "pattern_string": {"route_pattern_verified": "true"}
        }));

        for bookmaker in [
            "missing",
            "nulled",
            "stringy",
            "numeric",
            "array",
            "object",
            "not_an_object",
            "unknown",
        ] {
            assert!(!links.supports_event_id(bookmaker), "{bookmaker}");
            assert!(!links.declares_no_event_id(bookmaker), "{bookmaker}");
            assert_eq!(
                links.settle_link(bookmaker, "", "", false),
                settlement(false, REASON_NO_EVENT_LINK),
                "{bookmaker}"
            );
        }
        assert!(!links.supports_event_id("declared"));
        assert!(links.declares_no_event_id("declared"));
        assert_eq!(
            links.settle_link("declared", "42", "https://fallback.test/", false),
            settlement(true, REASON_NO_EVENT_LINK)
        );
        assert!(!links.declares_route_pattern_verified("pattern_string"));
    }

    #[test]
    fn malformed_top_level_config_grants_nothing() {
        for value in [Value::Null, json!([]), json!("false"), json!(1)] {
            let links = synthetic(value);
            assert!(!links.declares_no_event_id("wwin"));
            assert_eq!(
                links.settle_link("wwin", "", "", false),
                settlement(false, REASON_NO_EVENT_LINK)
            );
            assert!(links.deeplink_declaration_source().error.is_some());
        }
    }

    #[test]
    fn declaration_file_reloads_and_a_malformed_edit_clears_trust() {
        let temp = tempdir().unwrap();
        write_declarations(
            temp.path(),
            r#"{"demo":{"supports_event_id":false,"template":"https://demo.test/"}}"#,
        );
        let config = config_at(temp.path(), None);
        let links = Deeplinks::new(&config);
        assert!(links.declares_no_event_id("demo"));
        let source = links.deeplink_declaration_source();
        assert!(!source.stale);
        assert!(Path::new(&source.path).is_absolute());
        assert!(source
            .loaded_at
            .as_deref()
            .is_some_and(|value| value.ends_with("+00:00")));
        assert!(source.source_mtime.is_some());
        assert!(source.current_mtime.is_some());
        assert!(source.source_size.is_some());
        let effective = links.effective_deeplink_declarations(Some(&["demo"]));
        assert_eq!(effective["demo"].loaded_at, source.loaded_at);
        assert_eq!(effective["demo"].source_mtime, source.source_mtime);
        assert_eq!(effective["demo"].stale, source.stale);
        let cloned = links.clone();

        write_declarations(
            temp.path(),
            r#"{"demo":{"supports_event_id":true,"template":"https://demo.test/event/{event_id}"}}"#,
        );
        assert!(cloned.supports_event_id("demo"));
        assert!(links.supports_event_id("demo"));
        assert_eq!(
            links.settle_link("demo", "42", "", false),
            settlement(false, REASON_LINK_UNVERIFIED)
        );

        write_declarations(temp.path(), r#"{"demo": "#);
        assert!(!links.declares_no_event_id("demo"));
        assert_eq!(
            links.settle_link("demo", "", "", false),
            settlement(false, REASON_NO_EVENT_LINK)
        );
        let source = links.deeplink_declaration_source();
        assert!(source.stale);
        assert!(source
            .error
            .as_deref()
            .is_some_and(|error| !error.is_empty()));

        write_declarations(
            temp.path(),
            r#"{"demo":{"supports_event_id":false,"template":"https://demo.test/recovered"}}"#,
        );
        assert!(links.declares_no_event_id("demo"));
        assert!(!links.deeplink_declaration_source().stale);
    }

    #[test]
    fn a_missing_file_blocks_and_a_new_file_is_picked_up() {
        let temp = tempdir().unwrap();
        let config = config_at(temp.path(), None);
        let links = Deeplinks::new(&config);
        assert!(!links.declares_no_event_id("demo"));
        let source = links.deeplink_declaration_source();
        assert!(source.stale);
        assert!(source.loaded_at.is_some());
        assert!(source.error.is_some());

        write_declarations(temp.path(), r#"{"demo":{"supports_event_id":false}}"#);
        assert!(links.declares_no_event_id("demo"));
        assert!(!links.deeplink_declaration_source().stale);
    }

    #[test]
    fn a_non_object_file_blocks_and_reports_its_error() {
        let temp = tempdir().unwrap();
        write_declarations(temp.path(), r#"["not", "a", "declaration", "map"]"#);
        let config = config_at(temp.path(), None);
        let links = Deeplinks::new(&config);
        assert!(!links.declares_no_event_id("demo"));
        let source = links.deeplink_declaration_source();
        assert!(source.stale);
        assert!(source
            .error
            .as_deref()
            .is_some_and(|error| error.contains("JSON object")));
    }

    #[test]
    fn effective_declarations_preserve_false_and_include_provenance() {
        let links = synthetic(json!({
            "no_route": {"supports_event_id": false},
            "route": {"supports_event_id": true},
            "stringy": {"supports_event_id": "false"},
            "broken": []
        }));
        let effective = links.effective_deeplink_declarations(Some(&["silent", "no_route"]));
        let names: Vec<&str> = effective.keys().map(String::as_str).collect();
        assert_eq!(names, ["silent", "no_route", "route", "stringy", "broken"]);
        assert_eq!(effective["no_route"].supports_event_id, Some(false));
        assert!(effective["no_route"].declared_no_event_id);
        assert!(effective["no_route"].configured);
        assert_eq!(effective["route"].supports_event_id, Some(true));
        assert!(!effective["route"].declared_no_event_id);
        assert_eq!(effective["stringy"].supports_event_id, None);
        assert!(!effective["stringy"].declared_no_event_id);
        assert!(!effective["broken"].configured);
        assert!(!effective["silent"].configured);
        assert!(!effective["silent"].declared_no_event_id);
        assert!(effective["no_route"].loaded_at.is_none());
        assert!(effective["no_route"].source_mtime.is_none());
    }

    #[test]
    fn declaration_audit_marks_missing_malformed_old_and_future_dates() {
        let links = synthetic(json!({
            "fresh": {"verified_at": "2026-11-04"},
            "boundary": {"verified_at": "2026-10-05"},
            "old": {"verified_at": "2026-10-04"},
            "missing": {},
            "malformed": {"verified_at": "2026-02-30"},
            "future": {"verified_at": "2026-11-05"},
            "non_string": {"verified_at": 123}
        }));
        let rows = links.declaration_audit(
            &[
                "fresh",
                "boundary",
                "old",
                "missing",
                "malformed",
                "future",
                "non_string",
            ],
            30,
            Some(NaiveDate::from_ymd_opt(2026, 11, 4).unwrap()),
        );
        assert_eq!(
            rows.iter().map(|row| row.stale).collect::<Vec<_>>(),
            [false, false, true, true, true, false, true]
        );
        assert_eq!(rows[0].age_days, Some(0));
        assert_eq!(rows[1].age_days, Some(30));
        assert_eq!(rows[2].age_days, Some(31));
        assert_eq!(rows[5].age_days, Some(-1));
        assert_eq!(rows[3].verified_at, "");
        assert_eq!(rows[6].verified_at, "");
        assert!(rows.iter().all(|row| row.max_age_days == 30));
    }

    #[test]
    fn declaration_audit_accepts_python_iso_date_forms_but_not_reduced_precision() {
        let links = synthetic(json!({
            "calendar": {"verified_at": "2026-11-04"},
            "basic_calendar": {"verified_at": "20261104"},
            "week": {"verified_at": "2026-W45-3"},
            "basic_week": {"verified_at": "2026W453"},
            "unpadded": {"verified_at": "2026-1-4"},
            "reduced": {"verified_at": "2026-11"},
            "ordinal": {"verified_at": "2026-308"}
        }));
        let rows = links.declaration_audit(
            &[
                "calendar",
                "basic_calendar",
                "week",
                "basic_week",
                "unpadded",
                "reduced",
                "ordinal",
            ],
            30,
            Some(NaiveDate::from_ymd_opt(2026, 11, 4).unwrap()),
        );
        assert_eq!(
            rows.iter().map(|row| row.stale).collect::<Vec<_>>(),
            [false, false, false, false, true, true, true]
        );
        assert!(rows[..4].iter().all(|row| row.age_days == Some(0)));
    }

    #[test]
    fn shipped_declarations_build_the_expected_urls() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let value: Value =
            serde_json::from_slice(&fs::read(root.join(DEEPLINK_CONFIG_PATH)).unwrap()).unwrap();
        let config = config_at(root, Some(value));
        let links = Deeplinks::new(&config);
        assert_eq!(
            links.build_event_url(
                "mozzartbet",
                Some("73601748"),
                "https://www.mozzartbet.ba/",
                false
            ),
            Ok("https://www.mozzartbet.ba/sr/kladjenje/sport/1/match/73601748".to_owned())
        );
        assert_eq!(
            links.build_event_url(
                "mozzartbet",
                Some("73601748"),
                "https://www.mozzartbet.ba",
                true
            ),
            Ok("https://www.mozzartbet.ba/sr/uzivo/mec/1/73601748".to_owned())
        );
        assert_eq!(
            links.build_event_url("maxbet", Some("42"), "https://unused.test", false),
            Ok("https://www.maxbet.ba/ba/sportsbook/match/42".to_owned())
        );
        assert_eq!(
            links.build_event_url("wwin", Some("42"), "https://unused.test", true),
            Ok("https://wwin.ba/kladjenje/".to_owned())
        );
        assert_eq!(
            links.build_event_url("unknown", Some("42"), "https://example.test///", false),
            Ok("https://example.test/".to_owned())
        );
    }

    #[test]
    fn event_ids_use_urllib_quote_safe_empty_semantics() {
        let links = synthetic(json!({
            "demo": {
                "supports_event_id": true,
                "template": "https://demo.test/event/{event_id}",
                "fallback": "https://demo.test/fallback"
            }
        }));
        assert_eq!(
            links.build_event_url(
                "demo",
                Some("AZaz09_.-~ /&?=#%é"),
                "https://unused.test",
                false
            ),
            Ok("https://demo.test/event/AZaz09_.-~%20%2F%26%3F%3D%23%25%C3%A9".to_owned())
        );
    }

    #[test]
    fn supported_routes_use_fallbacks_for_missing_ids_and_missing_live_templates() {
        for fallback in [json!(null), json!(""), json!(42), json!(false)] {
            let links = synthetic(json!({
                "demo": {
                    "supports_event_id": true,
                    "template": "https://demo.test/{event_id}",
                    "fallback": fallback
                }
            }));
            for event_id in [None, Some("")] {
                assert_eq!(
                    links.build_event_url("demo", event_id, "https://demo.test///", false),
                    Ok("https://demo.test/".to_owned())
                );
                assert_eq!(
                    links.build_event_url("demo", event_id, "https://demo.test///", true),
                    Ok("https://demo.test/".to_owned())
                );
            }
        }

        let links = synthetic(json!({
            "demo": {
                "supports_event_id": true,
                "template": "https://demo.test/{event_id}",
                "template_live": null,
                "fallback": "https://demo.test/fallback"
            }
        }));
        assert_eq!(
            links.build_event_url("demo", Some("42"), "https://unused.test", true),
            Ok("https://demo.test/fallback".to_owned())
        );
    }

    #[test]
    fn false_route_builder_uses_templates_without_interpolation_or_quoting() {
        let links = synthetic(json!({
            "demo": {
                "supports_event_id": false,
                "template": "https://demo.test/prematch",
                "template_live": "https://demo.test/live/{event_id}",
                "fallback": "https://demo.test/fallback"
            }
        }));
        assert_eq!(
            links.build_event_url("demo", Some("a/b"), "https://unused.test", false),
            Ok("https://demo.test/prematch".to_owned())
        );
        assert_eq!(
            links.build_event_url("demo", Some("a/b"), "https://unused.test", true),
            Ok("https://demo.test/live/{event_id}".to_owned())
        );
        assert_eq!(
            links.build_event_url("demo", None, "https://unused.test", false),
            Ok("https://demo.test/prematch".to_owned())
        );

        for live_template in [json!(null), json!(""), json!(false), json!(0)] {
            let links = synthetic(json!({
                "demo": {
                    "supports_event_id": false,
                    "template": "https://demo.test/prematch",
                    "template_live": live_template
                }
            }));
            assert_eq!(
                links.build_event_url("demo", Some("42"), "https://unused.test", true),
                Ok("https://demo.test/prematch".to_owned())
            );
        }
    }

    #[test]
    fn builder_keeps_python_truthiness_for_malformed_support_values() {
        for (raw, supported) in [
            (json!(null), false),
            (json!(false), false),
            (json!(0), false),
            (json!(""), false),
            (json!([]), false),
            (json!({}), false),
            (json!(true), true),
            (json!(1), true),
            (json!("false"), true),
            (json!([0]), true),
            (json!({"x": 0}), true),
        ] {
            let links = synthetic(json!({
                "demo": {
                    "supports_event_id": raw,
                    "template": "https://demo.test/{event_id}",
                    "fallback": "https://demo.test/fallback"
                }
            }));
            let expected = if supported {
                "https://demo.test/42"
            } else {
                "https://demo.test/{event_id}"
            };
            assert_eq!(
                links.build_event_url("demo", Some("42"), "https://unused.test", false),
                Ok(expected.to_owned())
            );
        }
    }

    #[test]
    fn malformed_templates_raise_the_python_error_messages() {
        let cases = [
            (
                json!({"supports_event_id": true}),
                "Deep-link config for demo is missing template",
            ),
            (
                json!({"supports_event_id": true, "template": ""}),
                "Deep-link config for demo is missing template",
            ),
            (
                json!({"supports_event_id": true, "template": null}),
                "Deep-link config for demo is missing template",
            ),
            (
                json!({"supports_event_id": true, "template": "https://demo.test/no-event"}),
                "Deep-link config for demo must contain an event_id placeholder",
            ),
            (
                json!({"supports_event_id": true, "template": "https://demo.test/{event_id}/{other}"}),
                "Invalid deep-link template for demo: 'https://demo.test/{event_id}/{other}'",
            ),
            (
                json!({"supports_event_id": true, "template": "https://demo.test/{event_id}", "template_live": ""}),
                "Deep-link config for demo is missing template_live",
            ),
        ];
        for (declaration, expected) in cases {
            let links = synthetic(json!({"demo": declaration}));
            let live = expected.ends_with("template_live");
            assert_eq!(
                links.build_event_url("demo", Some("42"), "https://unused.test", live),
                Err(expected.to_owned())
            );
        }
    }

    #[test]
    fn python_template_braces_conversion_index_and_string_formatting_match() {
        let links = synthetic(json!({
            "demo": {
                "supports_event_id": true,
                "template": "https://demo.test/{event_id}/{{{event_id}}}/{event_id!r}/{event_id[0]}/{event_id:>8}/{event_id:.2}/{event_id!s}"
            }
        }));
        assert_eq!(
            links.build_event_url("demo", Some("a/b"), "https://unused.test", false),
            Ok("https://demo.test/a%2Fb/{a%2Fb}/'a%2Fb'/a/   a%2Fb/a%/a%2Fb".to_owned())
        );

        for template in [
            "https://demo.test/{event_id}/{event_id",
            "https://demo.test/{event_id}/event_id}",
            "https://demo.test/{event_id}/{}",
            "https://demo.test/{event_id}/{event_id!x}",
            "https://demo.test/{event_id}/{event_id:+}",
            "https://demo.test/{event_id}/{event_id[99]}",
        ] {
            let links = synthetic(json!({
                "demo": {"supports_event_id": true, "template": template}
            }));
            assert!(
                links
                    .build_event_url("demo", Some("42"), "https://unused.test", false)
                    .is_err(),
                "{template}"
            );
        }
    }

    #[test]
    fn settle_match_uses_the_models_proof_flag() {
        let links = synthetic(json!({
            "demo": {"supports_event_id": true}
        }));
        let mut listing: Match = serde_json::from_value(json!({
            "bookmaker": "demo",
            "home_team": "Home",
            "away_team": "Away",
            "event_id": "42",
            "url": "https://demo.test/42",
            "deep_link_verified": false
        }))
        .unwrap();
        assert_eq!(
            links.settle_match(&listing),
            settlement(false, REASON_LINK_UNVERIFIED)
        );
        listing.deep_link_verified = true;
        assert_eq!(
            links.settle_match(&listing),
            settlement(true, REASON_VERIFIED_LINK)
        );
    }
}
