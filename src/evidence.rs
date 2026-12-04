//! Durable machine evidence for mapping claims.
//!
//! This is a port of `engine/mapping_evidence.py`.  Only an accepted, non-stale
//! claim authorizes a mapping.  Loading bad data never manufactures a claim.

use chrono::DateTime;
use indexmap::IndexMap;
use rustc_hash::{FxBuildHasher, FxHashMap};
use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

pub const SCHEMA_VERSION: u32 = 1;
pub const DEFAULT_TTL_DAYS: i64 = 90;
pub const MIN_ACCEPT_CONFIDENCE: f64 = 0.80;
pub const DEFAULT_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/config/generated/mapping_evidence.json"
);

pub const ACCEPTED: &str = "accepted";
pub const REJECTED: &str = "rejected";
pub const QUARANTINED: &str = "quarantined";

const CLAIM_KINDS: [&str; 6] = [
    "team_alias",
    "league_equivalence",
    "league_fingerprint",
    "market_mapping",
    "book_absence",
    "market_absence",
];

pub fn evidence_weight(evidence_type: &str) -> f64 {
    match evidence_type {
        "betradar_shared_id" => 1.00,
        "exact_shared_fixture" => 0.95,
        "repeated_shared_fixture" | "cross_book_price" => 0.90,
        "league_fingerprint" => 0.85,
        "legacy_review" => 0.50,
        "similarity" => 0.30,
        "opponent_contradiction" => 0.00,
        _ => 0.0,
    }
}

pub fn is_claim_kind(kind: &str) -> bool {
    CLAIM_KINDS.contains(&kind)
}

pub fn is_claim_status(status: &str) -> bool {
    matches!(status, ACCEPTED | REJECTED | QUARANTINED)
}

/// The one lossless raw team-name fold used by claim keys.
pub use crate::name_identity::raw_team_key;

#[derive(Debug, Clone, PartialEq)]
pub struct Evidence {
    pub evidence_type: String,
    pub detail: Map<String, Value>,
    pub scan: String,
    pub books: Vec<String>,
    pub observed_at: String,
}

impl Evidence {
    pub fn new(evidence_type: impl Into<String>) -> Self {
        Self {
            evidence_type: evidence_type.into(),
            detail: Map::new(),
            scan: String::new(),
            books: Vec::new(),
            observed_at: String::new(),
        }
    }

    pub fn with_detail(mut self, detail: Map<String, Value>) -> Self {
        self.detail = detail;
        self
    }

    pub fn with_scan(mut self, scan: impl Into<String>) -> Self {
        self.scan = scan.into();
        self
    }

    pub fn with_books<I, S>(mut self, books: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        self.books = books.into_iter().map(Into::into).collect();
        self
    }

    pub fn observed_at(mut self, observed_at: impl Into<String>) -> Self {
        self.observed_at = observed_at.into();
        self
    }

    pub fn weight(&self) -> f64 {
        evidence_weight(&self.evidence_type)
    }

    pub fn to_value(&self) -> Value {
        let mut raw = Map::new();
        raw.insert("type".to_owned(), Value::String(self.evidence_type.clone()));
        raw.insert("detail".to_owned(), Value::Object(self.detail.clone()));
        raw.insert("scan".to_owned(), Value::String(self.scan.clone()));
        raw.insert(
            "books".to_owned(),
            Value::Array(self.books.iter().cloned().map(Value::String).collect()),
        );
        raw.insert(
            "observed_at".to_owned(),
            Value::String(self.observed_at.clone()),
        );
        Value::Object(raw)
    }

    /// `from_value` on an owned object: strings and the detail map are moved
    /// out instead of cloned.  Every tolerant coercion is unchanged.
    pub fn from_owned_value(raw: Value) -> Option<Self> {
        let Value::Object(mut object) = raw else {
            return None;
        };
        let evidence_type = match object.remove("type")? {
            Value::String(value) => value,
            _ => return None,
        };
        let detail = match object.remove("detail") {
            Some(Value::Object(map)) => map,
            _ => Map::new(),
        };
        let scan = match object.remove("scan") {
            Some(value) if python_truthy(Some(&value)) => python_str_owned(Some(value)),
            _ => String::new(),
        };
        let books = match object.remove("books") {
            Some(Value::Array(items)) => items
                .into_iter()
                .map(|item| python_str_owned(Some(item)))
                .collect(),
            _ => Vec::new(),
        };
        let observed_at = match object.remove("observed_at") {
            Some(value) if python_truthy(Some(&value)) => python_str_owned(Some(value)),
            _ => String::new(),
        };
        Some(Self {
            evidence_type,
            detail,
            scan,
            books,
            observed_at,
        })
    }

    pub fn from_value(raw: &Value) -> Option<Self> {
        let object = raw.as_object()?;
        let evidence_type = object.get("type")?.as_str()?;
        let detail = object
            .get("detail")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default();
        let scan = python_truthy(object.get("scan")).then(|| python_str(object.get("scan")));
        let books = object
            .get("books")
            .and_then(Value::as_array)
            .map(|items| items.iter().map(|item| python_str(Some(item))).collect())
            .unwrap_or_default();
        let observed_at =
            python_truthy(object.get("observed_at")).then(|| python_str(object.get("observed_at")));
        Some(Self {
            evidence_type: evidence_type.to_owned(),
            detail,
            scan: scan.unwrap_or_default(),
            books,
            observed_at: observed_at.unwrap_or_default(),
        })
    }

    /// The Python marker is `(type, scan, json.dumps(detail, sort_keys=True))`.
    fn marker(&self) -> (String, String, String) {
        (
            self.evidence_type.clone(),
            self.scan.clone(),
            canonical_json(&Value::Object(self.detail.clone())),
        )
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct MappingClaim {
    pub kind: String,
    pub key: String,
    pub status: String,
    pub confidence: f64,
    pub evidence: Vec<Evidence>,
    pub contradictions: Vec<String>,
    pub first_seen: String,
    pub last_seen: String,
    pub decided_at: String,
    pub reason: String,
    pub ttl_days: i64,
}

impl MappingClaim {
    pub fn new(kind: impl Into<String>, key: impl Into<String>) -> Self {
        Self {
            kind: kind.into(),
            key: key.into(),
            status: QUARANTINED.to_owned(),
            confidence: 0.0,
            evidence: Vec::new(),
            contradictions: Vec::new(),
            first_seen: String::new(),
            last_seen: String::new(),
            decided_at: String::new(),
            reason: String::new(),
            ttl_days: DEFAULT_TTL_DAYS,
        }
    }

    pub fn is_stale_at(&self, now: f64) -> bool {
        let Some(last) = parse_iso(&self.last_seen) else {
            return true;
        };
        now - last > self.ttl_days as f64 * 86_400.0
    }

    pub fn is_stale(&self) -> bool {
        self.is_stale_at(now_epoch())
    }

    pub fn is_authoritative_at(&self, now: f64) -> bool {
        self.status == ACCEPTED && !self.is_stale_at(now)
    }

    pub fn is_authoritative(&self) -> bool {
        self.is_authoritative_at(now_epoch())
    }

    pub fn to_value(&self) -> Value {
        let mut raw = Map::new();
        raw.insert("kind".to_owned(), Value::String(self.kind.clone()));
        raw.insert("key".to_owned(), Value::String(self.key.clone()));
        raw.insert("status".to_owned(), Value::String(self.status.clone()));
        raw.insert(
            "confidence".to_owned(),
            serde_json::Number::from_f64(crate::time::py_round(self.confidence, 4))
                .map_or(Value::Null, Value::Number),
        );
        raw.insert(
            "evidence".to_owned(),
            Value::Array(self.evidence.iter().map(Evidence::to_value).collect()),
        );
        raw.insert(
            "contradictions".to_owned(),
            Value::Array(
                self.contradictions
                    .iter()
                    .cloned()
                    .map(Value::String)
                    .collect(),
            ),
        );
        raw.insert(
            "first_seen".to_owned(),
            Value::String(self.first_seen.clone()),
        );
        raw.insert(
            "last_seen".to_owned(),
            Value::String(self.last_seen.clone()),
        );
        raw.insert(
            "decided_at".to_owned(),
            Value::String(self.decided_at.clone()),
        );
        raw.insert("reason".to_owned(), Value::String(self.reason.clone()));
        raw.insert("ttl_days".to_owned(), Value::Number(self.ttl_days.into()));
        Value::Object(raw)
    }

    /// `from_value` on an owned object: kind/key/status and every evidence
    /// item are moved, while the tolerant coercions (truthy, python_str,
    /// float/int, clamp, TTL) stay exactly as the borrowed path has them.
    pub fn from_owned_value(raw: Value) -> Option<Self> {
        let Value::Object(mut object) = raw else {
            return None;
        };
        let kind = match object.remove("kind")? {
            Value::String(value) => value,
            _ => return None,
        };
        let key = match object.remove("key")? {
            Value::String(value) => value,
            _ => return None,
        };
        if !is_claim_kind(&kind) || key.is_empty() {
            return None;
        }
        let status = match object.remove("status")? {
            Value::String(value) => value,
            _ => return None,
        };
        if !is_claim_status(&status) {
            return None;
        }
        let evidence = match object.remove("evidence") {
            Some(Value::Array(items)) => items
                .into_iter()
                .filter_map(Evidence::from_owned_value)
                .collect(),
            _ => Vec::new(),
        };
        let contradictions = match object.remove("contradictions") {
            Some(Value::Array(items)) => items
                .into_iter()
                .map(|item| python_str_owned(Some(item)))
                .collect(),
            _ => Vec::new(),
        };
        let mut confidence = object
            .remove("confidence")
            .and_then(python_float_owned)
            .unwrap_or(0.0);
        if !confidence.is_finite() {
            confidence = 0.0;
        }
        confidence = confidence.clamp(0.0, 1.0);
        let ttl_days = object
            .remove("ttl_days")
            .and_then(python_int_owned)
            .unwrap_or(DEFAULT_TTL_DAYS)
            .max(1);
        Some(Self {
            kind,
            key,
            status,
            confidence,
            evidence,
            contradictions,
            first_seen: python_string_field_owned(object.remove("first_seen")),
            last_seen: python_string_field_owned(object.remove("last_seen")),
            decided_at: python_string_field_owned(object.remove("decided_at")),
            reason: python_string_field_owned(object.remove("reason")),
            ttl_days,
        })
    }

    pub fn from_value(raw: &Value) -> Option<Self> {
        let object = raw.as_object()?;
        let kind = object.get("kind")?.as_str()?;
        let key = object.get("key")?.as_str()?;
        if !is_claim_kind(kind) || key.is_empty() {
            return None;
        }
        let status = object.get("status")?.as_str()?;
        if !is_claim_status(status) {
            return None;
        }
        let evidence = object
            .get("evidence")
            .and_then(Value::as_array)
            .map(|items| items.iter().filter_map(Evidence::from_value).collect())
            .unwrap_or_default();
        let contradictions = object
            .get("contradictions")
            .and_then(Value::as_array)
            .map(|items| items.iter().map(|item| python_str(Some(item))).collect())
            .unwrap_or_default();
        let mut confidence = python_float(object.get("confidence")).unwrap_or(0.0);
        if !confidence.is_finite() {
            confidence = 0.0;
        }
        confidence = confidence.clamp(0.0, 1.0);
        let ttl_days = python_int(object.get("ttl_days"))
            .unwrap_or(DEFAULT_TTL_DAYS)
            .max(1);
        Some(Self {
            kind: kind.to_owned(),
            key: key.to_owned(),
            status: status.to_owned(),
            confidence,
            evidence,
            contradictions,
            first_seen: python_string_field(object, "first_seen"),
            last_seen: python_string_field(object, "last_seen"),
            decided_at: python_string_field(object, "decided_at"),
            reason: python_string_field(object, "reason"),
            ttl_days,
        })
    }
}

impl Default for MappingClaim {
    fn default() -> Self {
        Self::new("", "")
    }
}

pub fn claim_id(kind: &str, key: &str) -> String {
    format!("{kind}:{key}")
}

pub fn team_alias_key(left: &str, right: &str) -> String {
    let mut keys = [raw_team_key(left), raw_team_key(right)];
    keys.sort();
    keys.join("|")
}

pub fn league_equivalence_key(left: &str, right: &str) -> String {
    let mut keys = [left.trim().to_owned(), right.trim().to_owned()];
    keys.sort();
    keys.join("|")
}

pub fn market_mapping_key<S>(
    bookmaker: &str,
    mode: &str,
    source_id: impl ToString,
    labels: &[S],
) -> String
where
    S: AsRef<str>,
{
    let mut labels: Vec<String> = labels
        .iter()
        .map(|label| label.as_ref().trim().to_owned())
        .filter(|label| !label.is_empty())
        .collect();
    labels.sort();
    format!(
        "{bookmaker}|{mode}|{}|{}",
        source_id.to_string(),
        labels.join(",")
    )
}

/// The Python evidence marker: `(type, scan, json.dumps(detail, sort_keys=True))`.
type EvidenceMarker = (String, String, String);

#[derive(Debug, Clone)]
pub struct MappingLedger {
    pub path: PathBuf,
    pub claims: IndexMap<String, MappingClaim, FxBuildHasher>,
    pub load_error: String,
    written: Arc<Mutex<Option<FileStamp>>>,
    /// Evidence markers already present per claim, built on first use.  The
    /// marker is a pure function of the evidence item, so keeping the set
    /// current turns a per-write rescan of every stored item into one insert.
    /// Any direct edit of a claim's evidence must drop its entry (`prune`
    /// clears the whole map, which is the only such edit inside the ledger).
    markers: FxHashMap<String, BTreeSet<EvidenceMarker>>,
}

impl MappingLedger {
    pub fn new(path: impl AsRef<Path>) -> Self {
        Self {
            path: path.as_ref().to_path_buf(),
            claims: IndexMap::with_hasher(FxBuildHasher),
            load_error: String::new(),
            written: Arc::new(Mutex::new(None)),
            markers: FxHashMap::default(),
        }
    }

    pub fn load(path: impl AsRef<Path>) -> Self {
        let path = path.as_ref();
        let mut ledger = Self::new(path);
        if !path.exists() {
            return ledger;
        }
        match fs::read(path) {
            Ok(bytes) => match serde_json::from_slice::<Value>(&bytes) {
                Ok(raw) => match Self::from_value(&raw) {
                    Ok(loaded) => {
                        ledger.claims = loaded.claims;
                        ledger.load_error = loaded.load_error;
                    }
                    Err(error) => ledger.load_error = format!("{}: {error}", path.display()),
                },
                Err(error) => {
                    ledger.load_error = format!("{}: {error}", path.display());
                }
            },
            Err(error) => ledger.load_error = format!("{}: {error}", path.display()),
        }
        ledger
    }

    /// Parse an already-loaded ledger document.  Whole-document errors fail
    /// closed; malformed individual claims are ignored, as in Python.
    pub fn from_value(raw: &Value) -> Result<Self, String> {
        let object = raw
            .as_object()
            .ok_or_else(|| "mapping evidence must contain a JSON object".to_owned())?;
        if object.get("schema").and_then(Value::as_f64) != Some(SCHEMA_VERSION as f64) {
            return Err("unsupported schema".to_owned());
        }
        let claims = object
            .get("claims")
            .and_then(Value::as_object)
            .ok_or_else(|| "claims is not an object".to_owned())?;
        let mut ledger = Self::new(DEFAULT_PATH);
        for (key, value) in claims {
            let Some(claim) = MappingClaim::from_value(value) else {
                continue;
            };
            if claim_id(&claim.kind, &claim.key) != *key {
                continue;
            }
            ledger.claims.insert(key.clone(), claim);
        }
        Ok(ledger)
    }

    /// [`MappingLedger::from_value`] on the owned state value: the claims map
    /// and every claim object move out, so a learned scan no longer deep-copies
    /// the persisted ledger before learning into it.  Only the learning path
    /// takes this (an unlearned scan returns the original value untouched), and
    /// the validation order and fail-closed rules are identical.
    pub fn from_owned_value(raw: Value) -> Result<Self, String> {
        let Value::Object(mut object) = raw else {
            return Err("mapping evidence must contain a JSON object".to_owned());
        };
        if object.get("schema").and_then(Value::as_f64) != Some(SCHEMA_VERSION as f64) {
            return Err("unsupported schema".to_owned());
        }
        let claims = match object.remove("claims") {
            Some(Value::Object(claims)) => claims,
            _ => return Err("claims is not an object".to_owned()),
        };
        let mut ledger = Self::new(DEFAULT_PATH);
        for (key, value) in claims {
            let Some(claim) = MappingClaim::from_owned_value(value) else {
                continue;
            };
            if claim_id(&claim.kind, &claim.key) != key {
                continue;
            }
            ledger.claims.insert(key, claim);
        }
        Ok(ledger)
    }

    pub fn save(&self) -> io::Result<()> {
        self.save_at(now_epoch())
    }

    pub fn save_at(&self, now: f64) -> io::Result<()> {
        let payload = self.to_value_at(now);
        let bytes = canonical_json(&payload).into_bytes();
        let parent = self.path.parent().unwrap_or_else(|| Path::new("."));
        fs::create_dir_all(parent)?;
        static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);
        let temp_path = loop {
            let nonce = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
            let name = format!(
                ".{}.{}.{}.tmp",
                self.path
                    .file_name()
                    .and_then(|name| name.to_str())
                    .unwrap_or("ledger"),
                std::process::id(),
                nonce
            );
            let candidate = parent.join(name);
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
            let metadata = file.metadata()?;
            fs::rename(&temp_path, &self.path)?;
            // `save` takes &self so a shared read-only ledger can be saved too.
            // A shared identity cell also keeps clones honest for `share_saved`.
            if let Ok(mut written) = self.written.lock() {
                *written = Some(file_stamp_from_metadata(&metadata));
            }
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temp_path);
        }
        result
    }

    pub fn to_value(&self) -> Value {
        self.to_value_at(now_epoch())
    }

    pub fn to_value_at(&self, now: f64) -> Value {
        let mut raw = Map::new();
        raw.insert("schema".to_owned(), Value::Number(SCHEMA_VERSION.into()));
        raw.insert("generated_at".to_owned(), Value::String(iso_now(now)));
        let ordered: BTreeMap<&String, &MappingClaim> = self.claims.iter().collect();
        raw.insert(
            "claims".to_owned(),
            Value::Object(
                ordered
                    .into_iter()
                    .map(|(key, claim)| (key.clone(), claim.to_value()))
                    .collect(),
            ),
        );
        Value::Object(raw)
    }

    pub fn get(&self, kind: &str, key: &str) -> Option<&MappingClaim> {
        self.claims.get(&claim_id(kind, key))
    }

    pub fn get_mut(&mut self, kind: &str, key: &str) -> Option<&mut MappingClaim> {
        self.claims.get_mut(&claim_id(kind, key))
    }

    pub fn is_accepted(&self, kind: &str, key: &str) -> bool {
        self.get(kind, key)
            .is_some_and(|claim| claim.is_authoritative())
    }

    pub fn is_accepted_at(&self, kind: &str, key: &str, now: f64) -> bool {
        self.get(kind, key)
            .is_some_and(|claim| claim.is_authoritative_at(now))
    }

    fn upsert(&mut self, kind: &str, key: &str, now: f64) -> &mut MappingClaim {
        let full_key = claim_id(kind, key);
        if !self.claims.contains_key(&full_key) {
            let stamp = iso_now(now);
            self.claims.insert(
                full_key.clone(),
                MappingClaim {
                    first_seen: stamp.clone(),
                    last_seen: stamp,
                    ..MappingClaim::new(kind, key)
                },
            );
        }
        self.claims.get_mut(&full_key).expect("just inserted")
    }

    fn add_evidence(&mut self, full_key: &str, evidence: &[Evidence], now: f64) {
        let markers = match self.markers.get_mut(full_key) {
            Some(markers) => markers,
            None => {
                let claim = self.claims.get(full_key).expect("claim exists");
                let built: BTreeSet<EvidenceMarker> =
                    claim.evidence.iter().map(Evidence::marker).collect();
                self.markers.insert(full_key.to_owned(), built);
                self.markers.get_mut(full_key).expect("just inserted")
            }
        };
        let claim = self.claims.get_mut(full_key).expect("claim exists");
        for item in evidence {
            let marker = item.marker();
            if markers.insert(marker) {
                claim.evidence.push(item.clone());
            }
        }
        claim.last_seen = iso_now(now);
        claim.confidence = claim
            .evidence
            .iter()
            .map(Evidence::weight)
            .fold(0.0_f64, f64::max);
    }

    pub fn accept(
        &mut self,
        kind: &str,
        key: &str,
        evidence: &[Evidence],
        reason: &str,
    ) -> Result<&MappingClaim, String> {
        self.accept_at(kind, key, evidence, reason, now_epoch())
    }

    pub fn accept_at(
        &mut self,
        kind: &str,
        key: &str,
        evidence: &[Evidence],
        reason: &str,
        now: f64,
    ) -> Result<&MappingClaim, String> {
        validate_kind(kind)?;
        let full_key = claim_id(kind, key);
        self.upsert(kind, key, now);
        self.add_evidence(&full_key, evidence, now);
        let claim = self.claims.get_mut(&full_key).expect("claim exists");
        if claim.status == REJECTED
            && claim
                .contradictions
                .iter()
                .any(|item| item == "opponent_contradiction")
        {
            claim.reason = "revoked_opponent_contradiction".to_owned();
            claim.decided_at = iso_now(now);
            return Ok(claim);
        }
        if claim.confidence < MIN_ACCEPT_CONFIDENCE {
            claim.status = QUARANTINED.to_owned();
            claim.reason = if reason.is_empty() {
                "insufficient_evidence".to_owned()
            } else {
                reason.to_owned()
            };
        } else {
            claim.status = ACCEPTED.to_owned();
            claim.reason = reason.to_owned();
            claim.contradictions.clear();
        }
        claim.decided_at = iso_now(now);
        Ok(claim)
    }

    pub fn quarantine(
        &mut self,
        kind: &str,
        key: &str,
        evidence: &[Evidence],
        reason: &str,
        force: bool,
    ) -> Result<&MappingClaim, String> {
        self.quarantine_at(kind, key, evidence, reason, force, now_epoch())
    }

    pub fn quarantine_at(
        &mut self,
        kind: &str,
        key: &str,
        evidence: &[Evidence],
        reason: &str,
        force: bool,
        now: f64,
    ) -> Result<&MappingClaim, String> {
        validate_kind(kind)?;
        let full_key = claim_id(kind, key);
        self.upsert(kind, key, now);
        self.add_evidence(&full_key, evidence, now);
        let claim = self.claims.get_mut(&full_key).expect("claim exists");
        if claim.status == ACCEPTED && !force {
            return Ok(claim);
        }
        claim.status = QUARANTINED.to_owned();
        claim.reason = reason.to_owned();
        claim.decided_at = iso_now(now);
        Ok(claim)
    }

    pub fn reject(
        &mut self,
        kind: &str,
        key: &str,
        evidence: &[Evidence],
        reason: &str,
        contradiction: &str,
    ) -> Result<&MappingClaim, String> {
        self.reject_at(kind, key, evidence, reason, contradiction, now_epoch())
    }

    pub fn reject_at(
        &mut self,
        kind: &str,
        key: &str,
        evidence: &[Evidence],
        reason: &str,
        contradiction: &str,
        now: f64,
    ) -> Result<&MappingClaim, String> {
        validate_kind(kind)?;
        let full_key = claim_id(kind, key);
        self.upsert(kind, key, now);
        self.add_evidence(&full_key, evidence, now);
        let claim = self.claims.get_mut(&full_key).expect("claim exists");
        claim.status = REJECTED.to_owned();
        claim.reason = reason.to_owned();
        if !contradiction.is_empty()
            && !claim
                .contradictions
                .iter()
                .any(|item| item == contradiction)
        {
            claim.contradictions.push(contradiction.to_owned());
        }
        claim.decided_at = iso_now(now);
        Ok(claim)
    }

    pub fn revoke(
        &mut self,
        kind: &str,
        key: &str,
        reason: &str,
        evidence: Option<&[Evidence]>,
    ) -> Result<&MappingClaim, String> {
        self.revoke_at(kind, key, reason, evidence, now_epoch())
    }

    pub fn revoke_at(
        &mut self,
        kind: &str,
        key: &str,
        reason: &str,
        evidence: Option<&[Evidence]>,
        now: f64,
    ) -> Result<&MappingClaim, String> {
        validate_kind(kind)?;
        let full_key = claim_id(kind, key);
        self.upsert(kind, key, now);
        if evidence.is_some_and(|items| !items.is_empty()) {
            self.add_evidence(&full_key, evidence.unwrap_or_default(), now);
        }
        let claim = self.claims.get_mut(&full_key).expect("claim exists");
        claim.status = REJECTED.to_owned();
        claim.reason = reason.to_owned();
        if !reason.is_empty() && !claim.contradictions.iter().any(|item| item == reason) {
            claim.contradictions.push(reason.to_owned());
        }
        claim.decided_at = iso_now(now);
        Ok(claim)
    }

    pub fn prune(&mut self, max_evidence: usize) -> usize {
        self.markers.clear();
        let mut dropped = 0;
        for claim in self.claims.values_mut() {
            if claim.kind == "league_fingerprint" {
                let mut teams = BTreeSet::new();
                for item in &claim.evidence {
                    if let Some(values) = item.detail.get("teams").and_then(Value::as_array) {
                        teams.extend(values.iter().map(|item| python_str(Some(item))));
                    }
                }
                if let Some(latest) = claim.evidence.last() {
                    let mut detail = Map::new();
                    detail.insert(
                        "teams".to_owned(),
                        Value::Array(teams.into_iter().map(Value::String).collect()),
                    );
                    claim.evidence = vec![Evidence {
                        evidence_type: latest.evidence_type.clone(),
                        detail,
                        scan: latest.scan.clone(),
                        books: latest.books.clone(),
                        observed_at: latest.observed_at.clone(),
                    }];
                }
                continue;
            }
            if claim.evidence.len() <= max_evidence {
                continue;
            }
            let mut keep: Vec<Evidence> = claim.evidence.clone();
            keep.sort_by(|left, right| {
                right
                    .weight()
                    .total_cmp(&left.weight())
                    .then_with(|| right.observed_at.cmp(&left.observed_at))
            });
            keep.truncate(max_evidence);
            dropped += claim.evidence.len() - keep.len();
            keep.sort_by(|left, right| left.observed_at.cmp(&right.observed_at));
            claim.evidence = keep;
        }
        dropped
    }

    pub fn diff(&self, previous: Option<&Self>) -> Value {
        let old = previous.map_or_else(BTreeMap::new, |ledger| {
            ledger
                .claims
                .iter()
                .map(|(key, claim)| (key.clone(), (claim.status.clone(), claim.confidence)))
                .collect::<BTreeMap<_, _>>()
        });
        self.diff_states(&old)
    }

    pub(crate) fn diff_states(&self, old: &BTreeMap<String, (String, f64)>) -> Value {
        let mut added: Vec<String> = self
            .claims
            .keys()
            .filter(|key| !old.contains_key(*key))
            .cloned()
            .collect();
        added.sort();
        let removed: Vec<String> = old
            .keys()
            .filter(|key| !self.claims.contains_key(*key))
            .cloned()
            .collect();
        let mut changed: Vec<String> = self
            .claims
            .iter()
            .filter_map(|(key, claim)| {
                old.get(key)
                    .filter(|(status, confidence)| {
                        *status != claim.status || *confidence != claim.confidence
                    })
                    .map(|_| key.clone())
            })
            .collect();
        changed.sort();
        let mut counts = BTreeMap::from([
            (ACCEPTED.to_owned(), 0_u64),
            (REJECTED.to_owned(), 0_u64),
            (QUARANTINED.to_owned(), 0_u64),
        ]);
        for claim in self.claims.values() {
            *counts.entry(claim.status.clone()).or_default() += 1;
        }
        let counts: Map<String, Value> = [ACCEPTED, REJECTED, QUARANTINED]
            .into_iter()
            .map(|status| {
                (
                    status.to_owned(),
                    Value::Number(counts.get(status).copied().unwrap_or_default().into()),
                )
            })
            .collect();
        let mut raw = Map::new();
        raw.insert("added".to_owned(), Value::Array(strings(added)));
        raw.insert("removed".to_owned(), Value::Array(strings(removed)));
        raw.insert("changed".to_owned(), Value::Array(strings(changed)));
        raw.insert("counts".to_owned(), Value::Object(counts));
        Value::Object(raw)
    }
}

impl Default for MappingLedger {
    fn default() -> Self {
        Self::new(DEFAULT_PATH)
    }
}

fn validate_kind(kind: &str) -> Result<(), String> {
    if is_claim_kind(kind) {
        Ok(())
    } else {
        Err(format!("unknown claim kind: {kind}"))
    }
}

fn strings(values: impl IntoIterator<Item = String>) -> Vec<Value> {
    values.into_iter().map(Value::String).collect()
}

fn python_string_field(object: &Map<String, Value>, key: &str) -> String {
    if python_truthy(object.get(key)) {
        python_str(object.get(key))
    } else {
        String::new()
    }
}

fn python_truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(value)) => *value,
        Some(Value::Number(value)) => value.as_f64().is_some_and(|number| number != 0.0),
        Some(Value::String(value)) => !value.is_empty(),
        Some(Value::Array(value)) => !value.is_empty(),
        Some(Value::Object(value)) => !value.is_empty(),
    }
}

fn python_str(value: Option<&Value>) -> String {
    match value {
        None | Some(Value::Null) => "None".to_owned(),
        Some(Value::Bool(true)) => "True".to_owned(),
        Some(Value::Bool(false)) => "False".to_owned(),
        Some(Value::String(value)) => value.clone(),
        Some(Value::Number(value)) => value.to_string(),
        Some(Value::Array(values)) => format!(
            "[{}]",
            values
                .iter()
                .map(python_repr)
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Some(Value::Object(values)) => format!(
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

fn python_repr(value: &Value) -> String {
    match value {
        Value::String(text) => format!("'{}'", text.replace('\'', "\\'")),
        _ => python_str(Some(value)),
    }
}

fn python_float(value: Option<&Value>) -> Option<f64> {
    match value? {
        Value::Bool(value) => Some(if *value { 1.0 } else { 0.0 }),
        Value::Number(value) => value.as_f64(),
        Value::String(value) => value.parse().ok(),
        _ => None,
    }
}

fn python_int(value: Option<&Value>) -> Option<i64> {
    match value? {
        Value::Bool(value) => Some(i64::from(*value)),
        Value::Number(value) => value
            .as_i64()
            .or_else(|| value.as_f64().map(|number| number.trunc() as i64)),
        Value::String(value) => value.trim().replace('_', "").parse().ok(),
        _ => None,
    }
}

fn python_str_owned(value: Option<Value>) -> String {
    match value {
        None | Some(Value::Null) => "None".to_owned(),
        Some(Value::Bool(true)) => "True".to_owned(),
        Some(Value::Bool(false)) => "False".to_owned(),
        Some(Value::String(value)) => value,
        Some(Value::Number(value)) => value.to_string(),
        Some(Value::Array(values)) => format!(
            "[{}]",
            values
                .iter()
                .map(python_repr)
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Some(Value::Object(values)) => format!(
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

fn python_string_field_owned(value: Option<Value>) -> String {
    match value {
        Some(value) if python_truthy(Some(&value)) => python_str_owned(Some(value)),
        _ => String::new(),
    }
}

fn python_float_owned(value: Value) -> Option<f64> {
    match value {
        Value::Bool(value) => Some(if value { 1.0 } else { 0.0 }),
        Value::Number(value) => value.as_f64(),
        Value::String(value) => value.parse().ok(),
        _ => None,
    }
}

fn python_int_owned(value: Value) -> Option<i64> {
    match value {
        Value::Bool(value) => Some(i64::from(value)),
        Value::Number(value) => value
            .as_i64()
            .or_else(|| value.as_f64().map(|number| number.trunc() as i64)),
        Value::String(value) => value.trim().replace('_', "").parse().ok(),
        _ => None,
    }
}

pub(crate) fn now_epoch() -> f64 {
    let duration = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    duration.as_secs() as f64 + f64::from(duration.subsec_nanos()) / 1_000_000_000.0
}

pub(crate) fn iso_now(epoch: f64) -> String {
    crate::time::datetime_utc(epoch)
        .naive_utc()
        .format("%Y-%m-%dT%H:%M:%S")
        .to_string()
}

pub(crate) fn parse_iso(value: &str) -> Option<f64> {
    if value.is_empty() || value.trim() != value {
        return None;
    }
    if let Ok(parsed) = DateTime::parse_from_rfc3339(value) {
        return Some(
            parsed.timestamp() as f64 + f64::from(parsed.timestamp_subsec_micros()) / 1_000_000.0,
        );
    }
    if value.len() == 10 {
        if let Ok(date) = chrono::NaiveDate::parse_from_str(value, "%Y-%m-%d") {
            return Some(date.and_hms_opt(0, 0, 0)?.and_utc().timestamp() as f64);
        }
    }
    crate::time::parse_timestamp(value)
}

/// JSON with recursively sorted object keys and compact separators.  This is
/// the on-disk representation used by the Python ledger (`sort_keys=True`).
pub(crate) fn canonical_json(value: &Value) -> String {
    let mut output = String::new();
    write_canonical_json(value, &mut output);
    output
}

fn write_canonical_json(value: &Value, output: &mut String) {
    match value {
        Value::Null => output.push_str("null"),
        Value::Bool(value) => output.push_str(if *value { "true" } else { "false" }),
        Value::Number(value) => output.push_str(&value.to_string()),
        Value::String(value) => output.push_str(&serde_json::to_string(value).expect("string")),
        Value::Array(values) => {
            output.push('[');
            for (index, value) in values.iter().enumerate() {
                if index > 0 {
                    output.push(',');
                }
                write_canonical_json(value, output);
            }
            output.push(']');
        }
        Value::Object(values) => {
            output.push('{');
            let mut keys: Vec<&String> = values.keys().collect();
            keys.sort();
            for (index, key) in keys.into_iter().enumerate() {
                if index > 0 {
                    output.push(',');
                }
                output.push_str(&serde_json::to_string(key).expect("key"));
                output.push(':');
                write_canonical_json(&values[key], output);
            }
            output.push('}');
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct FileStamp {
    inode: u64,
    modified_ns: u128,
    changed_ns: u128,
    size: u64,
}

fn file_stamp(path: &Path) -> Option<FileStamp> {
    let metadata = fs::metadata(path).ok()?;
    Some(file_stamp_from_metadata(&metadata))
}

#[cfg(unix)]
fn file_stamp_from_metadata(metadata: &fs::Metadata) -> FileStamp {
    use std::os::unix::fs::MetadataExt;
    FileStamp {
        inode: metadata.ino(),
        modified_ns: metadata.mtime_nsec().max(0) as u128,
        changed_ns: metadata.ctime_nsec().max(0) as u128,
        size: metadata.len(),
    }
}

#[cfg(not(unix))]
fn file_stamp_from_metadata(metadata: &fs::Metadata) -> FileStamp {
    FileStamp {
        inode: 0,
        modified_ns: metadata
            .modified()
            .ok()
            .and_then(|time| time.duration_since(UNIX_EPOCH).ok())
            .map_or(0, |duration| duration.as_nanos()),
        changed_ns: 0,
        size: metadata.len(),
    }
}

#[derive(Debug, Clone)]
struct SharedEntry {
    stamp: FileStamp,
    ledger: Arc<MappingLedger>,
}

static SHARED: OnceLock<Mutex<BTreeMap<PathBuf, SharedEntry>>> = OnceLock::new();

fn shared_cache() -> &'static Mutex<BTreeMap<PathBuf, SharedEntry>> {
    SHARED.get_or_init(|| Mutex::new(BTreeMap::new()))
}

fn normalized_path(path: &Path) -> PathBuf {
    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("."))
            .join(path)
    };
    if let Ok(canonical) = absolute.canonicalize() {
        return canonical;
    }
    let mut result = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                result.pop();
            }
            other => result.push(other.as_os_str()),
        }
    }
    result
}

pub fn shared_ledger(path: impl AsRef<Path>) -> Arc<MappingLedger> {
    let path = path.as_ref();
    let key = normalized_path(path);
    let stamp = file_stamp(path);
    if let (Some(stamp), Ok(cache)) = (stamp, shared_cache().lock()) {
        if let Some(entry) = cache.get(&key) {
            if entry.stamp == stamp {
                return Arc::clone(&entry.ledger);
            }
        }
    }
    let ledger = Arc::new(MappingLedger::load(path));
    if let Ok(mut cache) = shared_cache().lock() {
        if let Some(stamp) = stamp {
            cache.insert(
                key,
                SharedEntry {
                    stamp,
                    ledger: Arc::clone(&ledger),
                },
            );
        } else {
            cache.remove(&normalized_path(path));
        }
    }
    ledger
}

pub fn share_saved(ledger: &MappingLedger) -> bool {
    let key = normalized_path(&ledger.path);
    let Some(stamp) = file_stamp(&ledger.path) else {
        return false;
    };
    let written = ledger.written.lock().ok().and_then(|entry| *entry);
    let Some(written) = written else {
        return false;
    };
    if (stamp.inode, stamp.modified_ns, stamp.size)
        != (written.inode, written.modified_ns, written.size)
    {
        return false;
    }
    if let Ok(mut cache) = shared_cache().lock() {
        cache.insert(
            key,
            SharedEntry {
                stamp,
                ledger: Arc::new(ledger.clone()),
            },
        );
        true
    } else {
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn evidence(kind: &str, scan: &str) -> Evidence {
        Evidence::new(kind)
            .with_scan(scan)
            .with_books(["mdshop", "wwin"])
            .observed_at("2026-11-03T12:00:00")
    }

    #[test]
    fn key_helpers_are_order_insensitive() {
        assert_eq!(
            team_alias_key("Man. Utd", "Manchester United"),
            team_alias_key("Manchester United", "Man. Utd")
        );
        assert_eq!(
            league_equivalence_key(" England 1 ", "Premier League"),
            league_equivalence_key("Premier League", "England 1")
        );
        assert_eq!(
            market_mapping_key("mbet", "prematch", 5, &["1", "X", "2"]),
            market_mapping_key("mbet", "prematch", 5, &["2", "1", "X"])
        );
        assert_eq!(raw_team_key("Bodo/Glimt"), "bodo glimt");
        assert_eq!(raw_team_key("Željezničar"), "zeljeznicar");
        assert_eq!(raw_team_key("Łódź & Ørn"), "lodz orn");
    }

    #[test]
    fn round_trip_is_compact_and_atomic() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("nested/evidence.json");
        let mut ledger = MappingLedger::new(&path);
        let key = team_alias_key("A", "B");
        ledger
            .accept(
                "team_alias",
                &key,
                &[evidence("betradar_shared_id", "s1")],
                "proven",
            )
            .unwrap();
        ledger.save().unwrap();
        let text = fs::read_to_string(&path).unwrap();
        assert!(!text.contains('\n'));
        let raw: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(raw["schema"], 1);
        assert_eq!(fs::read_dir(path.parent().unwrap()).unwrap().count(), 1);
        let loaded = MappingLedger::load(&path);
        assert!(loaded.load_error.is_empty());
        assert!(loaded.is_accepted("team_alias", &key));
        assert_eq!(loaded.get("team_alias", &key).unwrap().evidence.len(), 1);
    }

    #[test]
    fn malformed_documents_fail_closed() {
        for raw in [
            json!(null),
            json!({"schema": 99, "claims": {}}),
            json!({"schema": 1, "claims": []}),
        ] {
            assert!(MappingLedger::from_value(&raw).is_err());
        }
        let raw = json!({"schema": 1, "claims": {
            "not_a_kind:x": {"kind": "not_a_kind", "key": "x", "status": "accepted"},
            "team_alias:good": {"kind": "team_alias", "key": "good", "status": "accepted", "confidence": "bad"}
        }});
        let ledger = MappingLedger::from_value(&raw).unwrap();
        assert_eq!(ledger.claims.len(), 1);
        assert_eq!(ledger.claims["team_alias:good"].confidence, 0.0);
    }

    #[test]
    fn unreadable_files_and_unknown_claims_fail_closed() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("evidence.json");
        fs::write(&path, "{not json").unwrap();
        let corrupt = MappingLedger::load(&path);
        assert!(corrupt.claims.is_empty());
        assert!(!corrupt.load_error.is_empty());

        fs::write(&path, json!({"schema": 99, "claims": {}}).to_string()).unwrap();
        let unsupported = MappingLedger::load(&path);
        assert!(unsupported.claims.is_empty());
        assert!(unsupported.load_error.contains("schema"));

        fs::write(
            &path,
            json!({"schema": 1, "claims": {
                "not_a_kind:x": {"kind": "not_a_kind", "key": "x", "status": "accepted"},
                "team_alias:wrong": {"kind": "team_alias", "key": "right", "status": "accepted"}
            }})
            .to_string(),
        )
        .unwrap();
        let malformed = MappingLedger::load(&path);
        assert!(malformed.claims.is_empty());
    }

    #[test]
    fn dedup_uses_type_scan_and_sorted_detail_only() {
        let mut ledger = MappingLedger::new("unused.json");
        let key = team_alias_key("A", "B");
        let mut first = evidence("betradar_shared_id", "s1");
        first.detail = Map::from_iter([("a".into(), json!(1)), ("b".into(), json!(2))]);
        let mut duplicate = first.clone();
        duplicate.detail = Map::from_iter([("b".into(), json!(2)), ("a".into(), json!(1))]);
        duplicate.observed_at = "later".into();
        ledger
            .accept("team_alias", &key, &[first, duplicate], "")
            .unwrap();
        assert_eq!(ledger.get("team_alias", &key).unwrap().evidence.len(), 1);
        ledger
            .accept(
                "team_alias",
                &key,
                &[evidence("betradar_shared_id", "s2")],
                "",
            )
            .unwrap();
        assert_eq!(ledger.get("team_alias", &key).unwrap().evidence.len(), 2);
    }

    #[test]
    fn confidence_gate_and_durable_contradiction() {
        let mut ledger = MappingLedger::new("unused.json");
        let key = team_alias_key("A", "B");
        assert_eq!(
            ledger
                .accept("team_alias", &key, &[evidence("similarity", "s1")], "")
                .unwrap()
                .status,
            QUARANTINED
        );
        assert!(!ledger.is_accepted("team_alias", &key));
        ledger
            .accept(
                "team_alias",
                &key,
                &[evidence("exact_shared_fixture", "s2")],
                "proven",
            )
            .unwrap();
        ledger
            .quarantine(
                "team_alias",
                &key,
                &[evidence("similarity", "s3")],
                "weak",
                false,
            )
            .unwrap();
        assert_eq!(ledger.get("team_alias", &key).unwrap().status, ACCEPTED);
        ledger
            .revoke("team_alias", &key, "opponent_contradiction", None)
            .unwrap();
        let claim = ledger
            .accept(
                "team_alias",
                &key,
                &[evidence("betradar_shared_id", "s4")],
                "new",
            )
            .unwrap();
        assert_eq!(claim.status, REJECTED);
        assert_eq!(claim.reason, "revoked_opponent_contradiction");
    }

    #[test]
    fn staleness_and_diff_match_python() {
        let mut previous = MappingLedger::new("unused.json");
        let a = team_alias_key("A", "B");
        previous
            .accept_at(
                "team_alias",
                &a,
                &[evidence("betradar_shared_id", "s1")],
                "",
                1_800_000_000.0,
            )
            .unwrap();
        let now = 1_800_000_000.0 + (DEFAULT_TTL_DAYS as f64 + 1.0) * 86_400.0;
        assert!(!previous.is_accepted_at("team_alias", &a, now));
        let mut current = MappingLedger::new("unused.json");
        current
            .accept_at("team_alias", &a, &[evidence("similarity", "s2")], "", now)
            .unwrap();
        current
            .accept_at(
                "team_alias",
                &team_alias_key("C", "D"),
                &[evidence("betradar_shared_id", "s3")],
                "",
                now,
            )
            .unwrap();
        let diff = current.diff(Some(&previous));
        assert_eq!(diff["changed"], json!([claim_id("team_alias", &a)]));
        assert_eq!(diff["counts"]["accepted"], 1);
        assert_eq!(diff["counts"]["quarantined"], 1);
    }

    #[test]
    fn save_keeps_all_evidence_and_force_quarantine_overrides() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("evidence.json");
        let mut ledger = MappingLedger::new(&path);
        let key = team_alias_key("A", "B");
        let records: Vec<Evidence> = (0..9)
            .map(|index| {
                Evidence::new("betradar_shared_id")
                    .with_scan(format!("scan-{index}"))
                    .with_books(["mdshop", "wwin"])
                    .observed_at(format!("2026-11-{:02}T12:00:00", index + 1))
            })
            .collect();
        ledger.accept("team_alias", &key, &records, "nine").unwrap();
        ledger.save().unwrap();
        assert_eq!(
            MappingLedger::load(&path)
                .get("team_alias", &key)
                .unwrap()
                .evidence
                .len(),
            9
        );
        ledger
            .quarantine(
                "team_alias",
                &key,
                &[evidence("similarity", "weak")],
                "ambiguous",
                true,
            )
            .unwrap();
        assert_eq!(ledger.get("team_alias", &key).unwrap().status, QUARANTINED);
    }

    #[test]
    fn shared_reads_follow_file_identity_and_reject_replaced_saves() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("evidence.json");
        let mut ours = MappingLedger::new(&path);
        ours.accept(
            "team_alias",
            &team_alias_key("A", "B"),
            &[evidence("betradar_shared_id", "s1")],
            "proven",
        )
        .unwrap();
        ours.save().unwrap();
        let first = shared_ledger(&path);
        let second = shared_ledger(&path);
        assert!(Arc::ptr_eq(&first, &second));
        assert!(share_saved(&ours));
        let theirs = MappingLedger::new(&path);
        theirs.save().unwrap();
        assert!(!share_saved(&ours));
        assert!(shared_ledger(&path).claims.is_empty());
    }

    #[test]
    fn prune_keeps_strongest_and_fingerprint_union() {
        let mut ledger = MappingLedger::new("unused.json");
        let key = team_alias_key("A", "B");
        for index in 0..10 {
            let kind = if index % 2 == 0 {
                "exact_shared_fixture"
            } else {
                "similarity"
            };
            ledger
                .accept(
                    "team_alias",
                    &key,
                    &[evidence(kind, &format!("s{index}"))],
                    "test",
                )
                .unwrap();
        }
        assert!(ledger.prune(3) > 0);
        assert_eq!(ledger.get("team_alias", &key).unwrap().evidence.len(), 3);
        for teams in [json!(["a", "b"]), json!(["c", "d"])] {
            let mut item = Evidence::new("league_fingerprint");
            item.detail.insert("teams".into(), teams);
            ledger
                .accept("league_fingerprint", "test league", &[item], "teams")
                .unwrap();
        }
        ledger.prune(8);
        assert_eq!(
            ledger
                .get("league_fingerprint", "test league")
                .unwrap()
                .evidence[0]
                .detail["teams"],
            json!(["a", "b", "c", "d"])
        );
    }
}
