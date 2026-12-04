//! Deterministic certainty gate. Ported from `engine/certainty.py`.
//!
//! The gate produces `verified` only when sport, league, kickoff, category,
//! team identity, orientation and both link halves all hold. Fuzzy similarity
//! is used only for a Betradar-id orientation decision with an absolute score
//! and a decisive margin, or inside an explicitly allowlisted football alias.

use crate::config::Config;
use crate::deeplinks::Deeplinks;
use crate::evidence::{league_equivalence_key, team_alias_key, MappingLedger};
use crate::fuzzy::{partial_ratio, token_set_ratio};
use crate::models::{Match, MatchEvidence, MatchGroup};
use crate::name_identity::{self, is_python_whitespace, nfkd_casefold, raw_team_key, tokens};
use crate::normalizer::{TeamNormalizer, GENERIC_LEAGUES};
use crate::sports::{self, FOOTBALL, TENNIS};
use crate::time::parse_timestamp;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, Mutex};

pub const VERIFIED: &str = "verified";
pub const SUGGESTED: &str = "suggested";
pub const REJECTED: &str = "rejected";

/// Evidence note (not a reason) for a league settled by an exact fixture.
pub const LEAGUE_UNMAPPED_TEAMS_EXACT: &str = "league_unmapped_teams_exact";
/// Evidence note (not a reason) for an approved pool/division exact fixture.
pub const LEAGUE_POOLED_DIVISION_EXACT: &str = "league_pooled_division_exact";

/// SR11-10: the only pooled league ids approved for exact-fixture bridging.
pub const APPROVED_POOLED_LEAGUES: &[&str] = &["nations_league"];

/// Reasons which make a non-verified pair a hard rejection. `sport_mismatch`
/// is returned explicitly before this set is consulted, as in Python.
pub const HARD_REJECT_REASONS: &[&str] = &[
    "league_mismatch",
    "category_mismatch",
    "betradar_mismatch",
    "leg_mismatch",
    "orientation_unresolved",
];

/// The two unchanged M8-2 orientation bars. Each team slot contributes 0..100.
pub const ORIENTATION_MIN_SCORE: f64 = 60.0;
pub const ORIENTATION_MIN_MARGIN: f64 = 20.0;

const DESIGNATOR_TOKENS: &[&str] = &[
    "fk", "fc", "nk", "hšk", "hsk", "sc", "sk", "bk", "if", "gnk", "rnk", "hnk", "ofk", "tsc",
    "rfk", "ask", "bsc", "afc", "ssc", "acf", "us", "as", "og", "cd", "cf", "ca", "rc", "rcd",
    "ud", "sd", "sp", "ss", "cs", "aif", "sv", "rb", "vfb", "tsg", "ssv", "ksv", "asv", "ev",
    "osk", "wac", "skn", "scr", "aks", "ac", "cfc", "bfc", "rfc", "vfl", "fsv", "ssg", "usc",
    "tss",
];

const GENERIC_CLUB_TOKENS: &[&str] = &[
    "city",
    "united",
    "utd",
    "fc",
    "cf",
    "sc",
    "ac",
    "afc",
    "club",
    "real",
    "sporting",
    "atletico",
    "deportivo",
    "inter",
    "town",
    "rovers",
    "wanderers",
    "athletic",
    "county",
    "state",
    "national",
    "reserve",
    "reserves",
    "women",
    "womens",
    "ladies",
    "ii",
    "b",
    "u17",
    "u19",
    "u20",
    "u21",
    "u23",
    "gc",
];

const AMBIGUOUS_SHARED_TOKENS: &[&str] = &[
    "sporting",
    "manchester",
    "milan",
    "madrid",
    "rome",
    "lisbon",
    "paris",
    "london",
    "tokyo",
    "seoul",
    "belgrade",
    "zagreb",
    "sofia",
    "bucharest",
    "istanbul",
    "athens",
    "cairo",
];

/// The deterministic gate result for a candidate pair or group member.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GateResult {
    pub status: String,
    pub reasons: Vec<String>,
    pub evidence: Vec<MatchEvidence>,
    pub is_swapped: bool,
}

impl GateResult {
    fn empty(status: &str) -> Self {
        Self {
            status: status.to_owned(),
            reasons: Vec::new(),
            evidence: Vec::new(),
            is_swapped: false,
        }
    }

    fn rejected(reason: &str, evidence: MatchEvidence) -> Self {
        Self {
            status: REJECTED.to_owned(),
            reasons: vec![reason.to_owned()],
            evidence: vec![evidence],
            is_swapped: false,
        }
    }
}

impl Default for GateResult {
    fn default() -> Self {
        Self::empty(SUGGESTED)
    }
}

#[derive(Debug, Clone)]
struct AllowlistCache {
    snapshot: (usize, usize),
    index: AllowlistIndex,
}

/// Reviewed alias pairs keyed by their two folded spellings, in sorted order.
type AllowlistIndex = std::collections::HashMap<(Arc<str>, Arc<str>), Vec<String>>;

/// Deterministic proofs that two matches are the same event.
#[derive(Debug)]
pub struct CertaintyGate {
    pub kickoff_window_minutes: f64,
    /// Public for the matcher's canonical-form additions. The index follows
    /// in-place additions through the Python-compatible identity/size snapshot.
    pub alias_allowlist: BTreeSet<String>,
    pub league_equivalences: BTreeSet<(String, String)>,
    normalizer: Arc<TeamNormalizer>,
    evidence: Option<Arc<MappingLedger>>,
    deeplinks: Arc<Deeplinks>,
    canonical_leagues: BTreeSet<String>,
    pool_of_division: BTreeMap<String, String>,
    /// Candidate what-if overrides. Both default off, so a normal gate keeps
    /// the declaration/ledger half untouched; remediation sets them per pair
    /// instead of deep-cloning the listings and copying the equivalence set.
    extra_equivalence: Option<(String, String)>,
    links_settled: bool,
    allowlist_cache: Mutex<Option<AllowlistCache>>,
    fingerprint_cache: Mutex<BTreeMap<String, BTreeSet<String>>>,
    /// Pure string folds the gate repeats: one candidate pair folds the same
    /// raw name a dozen times. Content-keyed, so a hit is exactly the fold.
    raw_key_cache: Mutex<std::collections::HashMap<String, Arc<str>>>,
    token_cache: Mutex<std::collections::HashMap<String, Arc<Vec<String>>>>,
}

impl Clone for CertaintyGate {
    /// A gate with the same declarations and fresh caches. Candidate walkers
    /// take one each for their what-if evaluations; the shared pieces are
    /// `Arc`s, so a clone costs a few small sets.
    fn clone(&self) -> Self {
        Self {
            kickoff_window_minutes: self.kickoff_window_minutes,
            alias_allowlist: self.alias_allowlist.clone(),
            league_equivalences: self.league_equivalences.clone(),
            normalizer: self.normalizer.clone(),
            evidence: self.evidence.clone(),
            deeplinks: self.deeplinks.clone(),
            canonical_leagues: self.canonical_leagues.clone(),
            pool_of_division: self.pool_of_division.clone(),
            extra_equivalence: self.extra_equivalence.clone(),
            links_settled: self.links_settled,
            allowlist_cache: Mutex::new(None),
            fingerprint_cache: Mutex::new(BTreeMap::new()),
            raw_key_cache: Mutex::new(std::collections::HashMap::new()),
            token_cache: Mutex::new(std::collections::HashMap::new()),
        }
    }
}

impl CertaintyGate {
    /// Replace the hypothetical alias set and invalidate the derived index.
    /// Candidate remediation uses this instead of assigning the public field,
    /// because two different alias sets can have the same length.
    pub fn set_alias_allowlist(&mut self, aliases: BTreeSet<String>) {
        self.alias_allowlist = aliases;
        *self
            .allowlist_cache
            .get_mut()
            .unwrap_or_else(|error| error.into_inner()) = None;
    }

    /// Replace league equivalences for a hypothetical what-if evaluation.
    pub fn set_league_equivalences(&mut self, equivalences: BTreeSet<(String, String)>) {
        self.league_equivalences = equivalences;
    }

    /// Add one hypothetical league equivalence on top of the gate's own set.
    /// Cheaper than copying the whole set for every what-if evaluation, and it
    /// leaves the configured equivalences in place.
    pub fn set_extra_equivalence(&mut self, equivalence: Option<(String, String)>) {
        self.extra_equivalence = equivalence;
    }

    /// Treat both link halves as browser-proven for this gate's evaluations.
    ///
    /// Review remediation answers "would the other reasons clear if the link
    /// were settled"; it must never grant that on the scan's real gate.
    pub fn set_links_settled(&mut self, settled: bool) {
        self.links_settled = settled;
    }

    /// Build a gate from already-loaded configuration and operator evidence.
    ///
    /// `ledger` is shared rather than copied because the operator ledger can be
    /// large. Missing configuration contributes no aliases, equivalences or link
    /// declarations and therefore fails closed.
    pub fn new(
        config: &Config,
        aliases: impl IntoIterator<Item = String>,
        equivalences: impl IntoIterator<Item = (String, String)>,
        ledger: Option<Arc<MappingLedger>>,
        kickoff_window_minutes: f64,
    ) -> Self {
        Self::new_with_shared(
            config,
            Arc::new(TeamNormalizer::new(config)),
            Arc::new(Deeplinks::new(config)),
            aliases,
            equivalences,
            ledger,
            kickoff_window_minutes,
        )
    }

    /// Build a gate that shares one scan's immutable normalization and link
    /// declarations. Loading them again costs about 30 ms each (the league
    /// mapping cleaner runs over every variation), and a scan builds several
    /// gates over the same config. The shared values are read-only apart from
    /// their own caches, so every gate sees identical data.
    #[allow(clippy::too_many_arguments)]
    pub fn new_with_shared(
        config: &Config,
        normalizer: Arc<TeamNormalizer>,
        deeplinks: Arc<Deeplinks>,
        aliases: impl IntoIterator<Item = String>,
        equivalences: impl IntoIterator<Item = (String, String)>,
        ledger: Option<Arc<MappingLedger>>,
        kickoff_window_minutes: f64,
    ) -> Self {
        let canonical_leagues = canonical_league_ids(config);
        let pool_of_division = load_pooled_divisions(config, &canonical_leagues);
        Self {
            kickoff_window_minutes,
            alias_allowlist: aliases.into_iter().collect(),
            league_equivalences: equivalences.into_iter().collect(),
            normalizer,
            evidence: ledger,
            deeplinks,
            canonical_leagues,
            pool_of_division,
            extra_equivalence: None,
            links_settled: false,
            allowlist_cache: Mutex::new(None),
            fingerprint_cache: Mutex::new(BTreeMap::new()),
            raw_key_cache: Mutex::new(std::collections::HashMap::new()),
            token_cache: Mutex::new(std::collections::HashMap::new()),
        }
    }

    /// Convenience constructor using the shipped allowlist/equivalences and the
    /// capabilities file's verified kickoff window (15 minutes, not the broader
    /// 120-minute candidate window).
    pub fn from_config(config: &Config, ledger: Option<Arc<MappingLedger>>) -> Self {
        Self::new(
            config,
            alias_allowlist_from_config(config),
            equivalences_from_config(config),
            ledger,
            config.capabilities.thresholds.verified_kickoff_minutes,
        )
    }

    /// Populate normalized fields for matches that do not already have them.
    pub fn normalize<'a>(&self, matches: &'a mut [Match]) -> &'a mut [Match] {
        for match_row in &mut *matches {
            if match_row.league_normalized.is_empty() {
                match_row.league_normalized = self.normalizer.normalize_league(&match_row.league);
            }
            if match_row.home_team_normalized.is_empty() {
                match_row.home_team_normalized =
                    self.normalizer.normalize_team(&match_row.home_team);
            }
            if match_row.away_team_normalized.is_empty() {
                match_row.away_team_normalized =
                    self.normalizer.normalize_team(&match_row.away_team);
            }
            if match_row.category_tags.is_empty() {
                match_row.category_tags = self.normalizer.detect_special_category(&format!(
                    "{} {} {}",
                    match_row.home_team, match_row.away_team, match_row.league
                ));
            }
        }
        matches
    }

    /// The one lossless raw-name fold shared with identity and review tooling.
    pub fn raw_team_key(name: &str) -> String {
        raw_team_key(name)
    }

    /// [`CertaintyGate::raw_team_key`] with a content-keyed memo. The fold is
    /// pure, so the cache cannot change a gate verdict.
    fn raw_key(&self, name: &str) -> Arc<str> {
        let mut cache = self
            .raw_key_cache
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if let Some(hit) = cache.get(name) {
            return hit.clone();
        }
        let value: Arc<str> = Arc::from(raw_team_key(name));
        cache.insert(name.to_owned(), value.clone());
        value
    }

    /// Identity tokens with the same content-keyed memo as [`raw_key`].
    fn token_list(&self, name: &str) -> Arc<Vec<String>> {
        let mut cache = self
            .token_cache
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if let Some(hit) = cache.get(name) {
            return hit.clone();
        }
        let value = Arc::new(tokens(name));
        cache.insert(name.to_owned(), value.clone());
        value
    }

    fn canonical_team_key(&self, name: &str) -> String {
        self.raw_key(&name.replace('_', " ")).to_string()
    }

    /// Two canonical ids of one raw spelling are one club (SR12-1).
    pub fn same_canonical(&self, left: &str, right: &str) -> bool {
        let left_key = self.canonical_team_key(left);
        let right_key = self.canonical_team_key(right);
        left_key == right_key || left_key.replace(' ', "") == right_key.replace(' ', "")
    }

    fn surface_team_key(name: &str) -> String {
        let trimmed = name.trim_matches(is_python_whitespace);
        let collapsed = name_identity::collapse_whitespace(trimmed);
        nfkd_casefold(collapsed.trim_end_matches('.'))
    }

    fn club_designator_key(&self, name: &str) -> String {
        let mut words: Vec<String> = self
            .raw_key(name)
            .split_whitespace()
            .map(str::to_owned)
            .collect();
        while words.len() > 1 && DESIGNATOR_TOKENS.contains(&words[0].as_str()) {
            words.remove(0);
        }
        while words.len() > 1 && DESIGNATOR_TOKENS.contains(&words[words.len() - 1].as_str()) {
            words.pop();
        }
        words.join(" ")
    }

    fn token_abbreviation_match(&self, left_raw: &str, right_raw: &str) -> bool {
        let left = self.token_list(left_raw);
        let right = self.token_list(right_raw);
        if left.is_empty() || left.len() != right.len() {
            return false;
        }
        for (left, right) in left.iter().zip(right.iter()) {
            let left = match left.as_str() {
                "utd" => "united",
                "st" => "saint",
                other => other,
            };
            let right = match right.as_str() {
                "utd" => "united",
                "st" => "saint",
                other => other,
            };
            if left == right {
                continue;
            }
            let shorter = left.chars().count().min(right.chars().count());
            if !(left.starts_with(right) || right.starts_with(left)) {
                return false;
            }
            if shorter != 1 && shorter < 3 {
                return false;
            }
        }
        true
    }

    fn one_sided_qualifier_match(&self, left_raw: &str, right_raw: &str) -> bool {
        let left = self.token_list(left_raw);
        let right = self.token_list(right_raw);
        if left.is_empty() || right.is_empty() || left == right {
            return false;
        }
        let mut left_sorted = left.as_ref().clone();
        let mut right_sorted = right.as_ref().clone();
        left_sorted.sort();
        right_sorted.sort();
        if left_sorted == right_sorted {
            return true;
        }

        let (shorter, longer) = if left.len() < right.len() {
            (&left, &right)
        } else {
            (&right, &left)
        };
        if shorter
            .iter()
            .any(|token| AMBIGUOUS_SHARED_TOKENS.contains(&token.as_str()))
        {
            return false;
        }
        let mut index = 0usize;
        let mut extras = Vec::new();
        for token in longer.iter() {
            if index < shorter.len() && token == &shorter[index] {
                index += 1;
            } else {
                extras.push(token);
            }
        }
        if index != shorter.len() || extras.is_empty() {
            return false;
        }
        !extras
            .iter()
            .any(|token| GENERIC_CLUB_TOKENS.contains(&token.as_str()))
    }

    /// An accepted ledger alias for this pair, under either observed spelling.
    pub fn ledger_alias(
        &self,
        left_raw: &str,
        right_raw: &str,
        left_source: &str,
        right_source: &str,
    ) -> bool {
        let Some(ledger) = self.evidence.as_deref() else {
            return false;
        };
        if self.ledger_team_alias(ledger, left_raw, right_raw) {
            return true;
        }
        let left_source = if left_source.is_empty() {
            left_raw
        } else {
            left_source
        };
        let right_source = if right_source.is_empty() {
            right_raw
        } else {
            right_source
        };
        if (left_source, right_source) == (left_raw, right_raw) {
            return false;
        }
        self.ledger_team_alias(ledger, left_source, right_source)
    }

    /// `team_alias` claim lookup on the gate's memoised raw keys. Same key as
    /// `evidence::team_alias_key`, without folding the names again.
    fn ledger_team_alias(&self, ledger: &MappingLedger, left: &str, right: &str) -> bool {
        let mut keys = [self.raw_key(left), self.raw_key(right)];
        keys.sort();
        ledger.is_accepted("team_alias", &format!("{}|{}", keys[0], keys[1]))
    }

    fn with_allowlist_index<R>(&self, read: impl FnOnce(&AllowlistIndex) -> R) -> R {
        let snapshot = (
            std::ptr::addr_of!(self.alias_allowlist) as usize,
            self.alias_allowlist.len(),
        );
        let mut cache = self
            .allowlist_cache
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if cache
            .as_ref()
            .is_none_or(|cached| cached.snapshot != snapshot)
        {
            let mut index: AllowlistIndex = std::collections::HashMap::new();
            for entry in &self.alias_allowlist {
                let mut parts: Vec<Arc<str>> = entry
                    .split('|')
                    .filter(|part| !part.trim_matches(is_python_whitespace).is_empty())
                    .map(|part| self.raw_key(part))
                    .collect();
                // A key is a *pair*: the old `BTreeSet` lookup could never
                // match one spare spelling with itself, and neither can this.
                if parts.len() != 2 {
                    continue;
                }
                parts.sort();
                if parts[0] == parts[1] {
                    continue;
                }
                let key = (parts[0].clone(), parts[1].clone());
                index.entry(key).or_default().push(entry.clone());
            }
            for entries in index.values_mut() {
                entries.sort();
            }
            *cache = Some(AllowlistCache { snapshot, index });
        }
        read(&cache.as_ref().expect("allowlist index initialized").index)
    }

    /// The unordered raw pair used as the allowlist index key. Empty when both
    /// spellings fold to the same key (no index entry can match it).
    fn allowlist_pair(&self, left: &str, right: &str) -> Option<(Arc<str>, Arc<str>)> {
        let mut parts = [self.raw_key(left), self.raw_key(right)];
        if parts[0] == parts[1] {
            return None;
        }
        parts.sort();
        let [left, right] = parts;
        Some((left, right))
    }

    /// Whether the unordered raw/canonical pair is explicitly allowlisted.
    pub fn is_allowlisted(&self, left: &str, right: &str) -> bool {
        if self.alias_allowlist.is_empty() {
            return false;
        }
        let Some(pair) = self.allowlist_pair(left, right) else {
            return false;
        };
        self.with_allowlist_index(|index| index.contains_key(&pair))
    }

    fn allowlist_entries_for_pair(
        &self,
        left_raw: &str,
        left_normalized: &str,
        right_raw: &str,
        right_normalized: &str,
    ) -> Vec<String> {
        if self.alias_allowlist.is_empty() {
            return Vec::new();
        }
        self.with_allowlist_index(|index| {
            let mut entries = Vec::new();
            for (left, right) in [(left_raw, right_raw), (left_normalized, right_normalized)] {
                let Some(pair) = self.allowlist_pair(left, right) else {
                    continue;
                };
                if let Some(found) = index.get(&pair) {
                    for entry in found {
                        if !entries.contains(entry) {
                            entries.push(entry.clone());
                        }
                    }
                }
            }
            entries
        })
    }

    fn proving_allowlist_entries(&self, a: &Match, b: &Match, is_swapped: bool) -> Vec<String> {
        if self.alias_allowlist.is_empty() {
            return Vec::new();
        }
        let pairs = if is_swapped {
            [
                (
                    &a.home_team,
                    &a.home_team_normalized,
                    &b.away_team,
                    &b.away_team_normalized,
                ),
                (
                    &a.away_team,
                    &a.away_team_normalized,
                    &b.home_team,
                    &b.home_team_normalized,
                ),
            ]
        } else {
            [
                (
                    &a.home_team,
                    &a.home_team_normalized,
                    &b.home_team,
                    &b.home_team_normalized,
                ),
                (
                    &a.away_team,
                    &a.away_team_normalized,
                    &b.away_team,
                    &b.away_team_normalized,
                ),
            ]
        };
        let mut entries = Vec::new();
        for (left_raw, left_normalized, right_raw, right_normalized) in pairs {
            for entry in self.allowlist_entries_for_pair(
                left_raw,
                left_normalized,
                right_raw,
                right_normalized,
            ) {
                if !entries.contains(&entry) {
                    entries.push(entry);
                }
            }
        }
        entries
    }

    /// Return `(ok, alias_source)` for one raw/canonical team pair.
    ///
    /// Source precedence is exact raw equality, ledger, then sport-specific
    /// proof. Football additionally permits an allowlisted surface alias and a
    /// leading/trailing club designator; non-football never uses those rules.
    #[allow(clippy::too_many_arguments)] // Mirrors the Python proof-input seam.
    pub fn team_pair_details(
        &self,
        left_raw: &str,
        left_normalized: &str,
        right_raw: &str,
        right_normalized: &str,
        sport: &str,
        left_source: &str,
        right_source: &str,
    ) -> (bool, &'static str) {
        if left_raw.is_empty()
            || left_normalized.is_empty()
            || right_raw.is_empty()
            || right_normalized.is_empty()
        {
            return (false, "");
        }
        let left_key = self.raw_key(left_raw);
        let right_key = self.raw_key(right_raw);
        if !left_key.is_empty() && left_key == right_key {
            return (self.same_canonical(left_normalized, right_normalized), "");
        }
        if self.ledger_alias(left_raw, right_raw, left_source, right_source) {
            return (true, "ledger");
        }
        if sport != FOOTBALL {
            if sport == TENNIS {
                let left_tokens = tokens(left_raw);
                let right_tokens = tokens(right_raw);
                if sports::tennis_name_match(left_raw, right_raw, &left_tokens, &right_tokens) {
                    return (true, "tennis_name");
                }
            }
            if self.token_abbreviation_match(left_raw, right_raw) {
                return (true, "abbreviation");
            }
            if self.one_sided_qualifier_match(left_raw, right_raw) {
                return (true, "qualifier");
            }
            return (false, "");
        }

        if self.is_allowlisted(left_raw, right_raw)
            || self.is_allowlisted(left_normalized, right_normalized)
        {
            let left_surface = Self::surface_team_key(left_raw);
            let right_surface = Self::surface_team_key(right_raw);
            let score = token_set_ratio(&left_surface, &right_surface)
                .max(partial_ratio(&left_surface, &right_surface));
            if score >= 90.0 {
                return (true, "allowlist");
            }
        }
        if left_normalized == right_normalized
            && self.club_designator_key(left_raw) == self.club_designator_key(right_raw)
        {
            return (true, "designator");
        }
        if self.token_abbreviation_match(left_raw, right_raw) {
            return (true, "abbreviation");
        }
        if self.one_sided_qualifier_match(left_raw, right_raw) {
            return (true, "qualifier");
        }
        (false, "")
    }

    /// Return `(ok, is_swapped, alias_source)` for a complete fixture.
    pub fn teams_match_details(&self, a: &Match, b: &Match) -> (bool, bool, &'static str) {
        if a.sport != b.sport {
            return (false, false, "");
        }
        if a.home_team_normalized.is_empty()
            || a.away_team_normalized.is_empty()
            || b.home_team_normalized.is_empty()
            || b.away_team_normalized.is_empty()
        {
            return (false, false, "");
        }
        if self.raw_key(&a.home_team) == self.raw_key(&b.home_team)
            && self.raw_key(&a.away_team) == self.raw_key(&b.away_team)
            && self.same_canonical(&a.home_team_normalized, &b.home_team_normalized)
            && self.same_canonical(&a.away_team_normalized, &b.away_team_normalized)
        {
            return (true, false, "");
        }
        if self.raw_key(&a.home_team) == self.raw_key(&b.away_team)
            && self.raw_key(&a.away_team) == self.raw_key(&b.home_team)
            && self.same_canonical(&a.home_team_normalized, &b.away_team_normalized)
            && self.same_canonical(&a.away_team_normalized, &b.home_team_normalized)
        {
            return (true, true, "");
        }

        let (direct_home_ok, direct_home_source) = self.team_pair_details(
            &a.home_team,
            &a.home_team_normalized,
            &b.home_team,
            &b.home_team_normalized,
            &a.sport,
            &a.home_team_source,
            &b.home_team_source,
        );
        let (direct_away_ok, direct_away_source) = self.team_pair_details(
            &a.away_team,
            &a.away_team_normalized,
            &b.away_team,
            &b.away_team_normalized,
            &a.sport,
            &a.away_team_source,
            &b.away_team_source,
        );
        if direct_home_ok && direct_away_ok {
            return (
                true,
                false,
                if direct_home_source.is_empty() {
                    direct_away_source
                } else {
                    direct_home_source
                },
            );
        }

        let (swapped_home_ok, swapped_home_source) = self.team_pair_details(
            &a.home_team,
            &a.home_team_normalized,
            &b.away_team,
            &b.away_team_normalized,
            &a.sport,
            &a.home_team_source,
            &b.away_team_source,
        );
        let (swapped_away_ok, swapped_away_source) = self.team_pair_details(
            &a.away_team,
            &a.away_team_normalized,
            &b.home_team,
            &b.home_team_normalized,
            &a.sport,
            &a.away_team_source,
            &b.home_team_source,
        );
        if swapped_home_ok && swapped_away_ok {
            return (
                true,
                true,
                if swapped_home_source.is_empty() {
                    swapped_away_source
                } else {
                    swapped_home_source
                },
            );
        }
        (false, false, "")
    }

    /// Return `(ok, is_swapped, reason)` for normalized team identities.
    pub fn teams_ok(&self, a: &Match, b: &Match) -> (bool, bool, &'static str) {
        let (ok, is_swapped, _) = self.teams_match_details(a, b);
        (ok, is_swapped, if ok { "" } else { "team_unresolved" })
    }

    /// Return the source that carried a non-exact team match, if any.
    pub fn teams_alias_source(&self, a: &Match, b: &Match) -> &'static str {
        self.teams_match_details(a, b).2
    }

    /// The unchanged absolute-score and margin decision for provider-id pairs.
    /// `None` means the names cannot safely orient the event.
    pub fn orientation_from_scores(direct: f64, swapped: f64) -> Option<bool> {
        if direct.max(swapped) < ORIENTATION_MIN_SCORE
            || (direct - swapped).abs() < ORIENTATION_MIN_MARGIN
        {
            None
        } else {
            Some(swapped > direct)
        }
    }

    /// Both teams agree on raw spelling and canonical form, in either orientation.
    pub fn exact_raw_teams(&self, a: &Match, b: &Match) -> bool {
        if a.home_team_normalized.is_empty()
            || a.away_team_normalized.is_empty()
            || b.home_team_normalized.is_empty()
            || b.away_team_normalized.is_empty()
        {
            return false;
        }
        let direct = self.raw_key(&a.home_team) == self.raw_key(&b.home_team)
            && self.raw_key(&a.away_team) == self.raw_key(&b.away_team)
            && self.same_canonical(&a.home_team_normalized, &b.home_team_normalized)
            && self.same_canonical(&a.away_team_normalized, &b.away_team_normalized);
        let swapped = self.raw_key(&a.home_team) == self.raw_key(&b.away_team)
            && self.raw_key(&a.away_team) == self.raw_key(&b.home_team)
            && self.same_canonical(&a.home_team_normalized, &b.away_team_normalized)
            && self.same_canonical(&a.away_team_normalized, &b.home_team_normalized);
        direct || swapped
    }

    /// Whether two normalized league ids are the same or explicitly equivalent.
    pub fn league_ok(&self, a_league: &str, b_league: &str, sport: &str) -> bool {
        if a_league.is_empty() || b_league.is_empty() {
            return false;
        }
        if a_league == b_league {
            return true;
        }
        if sport != FOOTBALL && sports::league_tokens_compatible(a_league, b_league) {
            return true;
        }
        if self.evidence.as_ref().is_some_and(|ledger| {
            ledger.is_accepted(
                "league_equivalence",
                &league_equivalence_key(a_league, b_league),
            )
        }) {
            return true;
        }
        if let Some((left, right)) = &self.extra_equivalence {
            if (left == a_league && right == b_league) || (left == b_league && right == a_league) {
                return true;
            }
        }
        self.league_equivalences
            .contains(&(a_league.to_owned(), b_league.to_owned()))
            || self
                .league_equivalences
                .contains(&(b_league.to_owned(), a_league.to_owned()))
    }

    /// Whether a normalized id came from the reviewed league mapping file.
    pub fn is_mapped_league(&self, league: &str) -> bool {
        self.canonical_leagues.contains(league)
    }

    fn fingerprint_teams(&self, league: &str) -> BTreeSet<String> {
        if league.is_empty() {
            return BTreeSet::new();
        }
        let mut cache = self
            .fingerprint_cache
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if let Some(cached) = cache.get(league) {
            return cached.clone();
        }
        let mut teams = BTreeSet::new();
        if let Some(claim) = self
            .evidence
            .as_ref()
            .and_then(|ledger| ledger.get("league_fingerprint", league))
            .filter(|claim| claim.is_authoritative())
        {
            for item in &claim.evidence {
                if let Some(raw) = item.detail.get("teams").and_then(Value::as_array) {
                    for team in raw {
                        teams.insert(self.normalizer.normalize_team(&python_str(team)));
                    }
                }
            }
        }
        cache.insert(league.to_owned(), teams.clone());
        teams
    }

    /// Adapter around the peer resolver's algorithm. It lives here because the
    /// peer resolver owns a filesystem-loaded normalizer and a mutable cache;
    /// the gate already owns both pieces and must use the same normalizer.
    fn same_competition(
        &self,
        left_league: &str,
        right_league: &str,
        home: &str,
        away: &str,
    ) -> bool {
        let left = self.fingerprint_teams(left_league);
        let right = self.fingerprint_teams(right_league);
        if left.is_empty() || right.is_empty() {
            return false;
        }
        let fixture = BTreeSet::from([
            self.normalizer.normalize_team(home),
            self.normalizer.normalize_team(away),
        ]);
        if !fixture.is_subset(&left) || !fixture.is_subset(&right) {
            return false;
        }
        if left == right {
            return GENERIC_LEAGUES.contains(&left_league)
                != GENERIC_LEAGUES.contains(&right_league);
        }
        let (smaller, larger) = if left.len() < right.len() {
            (&left, &right)
        } else {
            (&right, &left)
        };
        smaller.is_subset(larger)
    }

    /// Whether the exact, category- and kickoff-proven fixture settles league names.
    pub fn league_settled_by_teams(&self, a: &Match, b: &Match) -> bool {
        if a.sport != b.sport {
            return false;
        }
        let a_league = a.league_normalized.as_str();
        let b_league = b.league_normalized.as_str();
        if a.sport == FOOTBALL {
            if category_set(a) != category_set(b) {
                return false;
            }
            if a_league.is_empty() || b_league.is_empty() {
                return false;
            }
            if self.is_mapped_league(a_league) && self.is_mapped_league(b_league) {
                return false;
            }
        }
        if self
            .kickoff_delta_minutes(a, b)
            .is_none_or(|delta| delta > self.kickoff_window_minutes)
        {
            return false;
        }
        if a.sport != FOOTBALL {
            return self.teams_match_details(a, b).0;
        }
        self.exact_raw_teams(a, b)
    }

    /// The approved pool/division relation, never a division/division relation.
    pub fn pooled_pair(&self, a_league: &str, b_league: &str) -> bool {
        self.pool_of_division.get(a_league).map(String::as_str) == Some(b_league)
            || self.pool_of_division.get(b_league).map(String::as_str) == Some(a_league)
    }

    /// The leagues an approved pool/division pairing may offer this league.
    pub fn pooled_partners(&self, league: &str) -> BTreeSet<String> {
        if let Some(pool) = self.pool_of_division.get(league) {
            BTreeSet::from([pool.clone()])
        } else {
            self.pool_of_division
                .iter()
                .filter_map(|(division, owner)| (owner == league).then_some(division.clone()))
                .collect()
        }
    }

    /// SR11-10 exact-fixture proof for one approved pool and one division.
    pub fn pooled_division_fixture(&self, a: &Match, b: &Match) -> bool {
        if a.sport != FOOTBALL || b.sport != FOOTBALL {
            return false;
        }
        if !self.pooled_pair(&a.league_normalized, &b.league_normalized) {
            return false;
        }
        if category_set(a) != category_set(b) {
            return false;
        }
        if self
            .kickoff_delta_minutes(a, b)
            .is_none_or(|delta| delta > self.kickoff_window_minutes)
        {
            return false;
        }
        self.exact_raw_teams(a, b)
    }

    /// Absolute kickoff difference in minutes, or `None` if either is unreadable.
    pub fn kickoff_delta_minutes(&self, a: &Match, b: &Match) -> Option<f64> {
        let left = a.kickoff.as_deref().and_then(parse_timestamp)?;
        let right = b.kickoff.as_deref().and_then(parse_timestamp)?;
        Some((left - right).abs() / 60.0)
    }

    /// Return this match's link evidence record and whether it settles the link.
    pub fn link_evidence(&self, match_row: &Match) -> (MatchEvidence, bool) {
        if self.links_settled {
            return (
                evidence_record(
                    "link_evidence",
                    "rule",
                    1.0,
                    crate::deeplinks::REASON_VERIFIED_LINK,
                ),
                true,
            );
        }
        let settlement = self.deeplinks.settle_match(match_row);
        (
            evidence_record(
                "link_evidence",
                "rule",
                if settlement.settled { 1.0 } else { 0.0 },
                settlement.reason,
            ),
            settlement.settled,
        )
    }

    /// Evaluate a pair and return a deterministic status plus evidence.
    pub fn evaluate_pair(&self, a: &Match, b: &Match) -> GateResult {
        if a.sport != b.sport {
            return GateResult::rejected(
                "sport_mismatch",
                evidence_record("sport_identity", "rule", 0.0, "sport_mismatch"),
            );
        }

        let mut reasons = Vec::new();
        let mut evidence = Vec::new();
        let a_betradar = a.betradar_id.as_str();
        let b_betradar = b.betradar_id.as_str();
        let same_id = !a_betradar.is_empty() && a_betradar == b_betradar;
        let different_id =
            !a_betradar.is_empty() && !b_betradar.is_empty() && a_betradar != b_betradar;
        let a_leg = a.leg.trim_matches(is_python_whitespace);
        let b_leg = b.leg.trim_matches(is_python_whitespace);
        let leg_mismatch = !a_leg.is_empty() && !b_leg.is_empty() && a_leg != b_leg;

        let a_league = a.league_normalized.as_str();
        let b_league = b.league_normalized.as_str();
        let mut league_ok = self.league_ok(a_league, b_league, &a.sport);
        let mut league_reason = "";
        if same_id {
            league_ok = true;
            league_reason = "betradar_id";
        } else if !league_ok && self.league_settled_by_teams(a, b) {
            league_ok = true;
            league_reason = LEAGUE_UNMAPPED_TEAMS_EXACT;
        } else if !league_ok && self.pooled_division_fixture(a, b) {
            league_ok = true;
            league_reason = LEAGUE_POOLED_DIVISION_EXACT;
        } else if !league_ok
            && self.same_competition(
                a_league,
                b_league,
                if a.home_team_source.is_empty() {
                    &a.home_team
                } else {
                    &a.home_team_source
                },
                if a.away_team_source.is_empty() {
                    &a.away_team
                } else {
                    &a.away_team_source
                },
            )
        {
            league_ok = true;
            league_reason = "league_fingerprint";
        }
        if !league_ok {
            reasons.push("league_mismatch".to_owned());
        }
        let mut league_evidence = evidence_record(
            "league_identity",
            "rule",
            if league_ok { 1.0 } else { 0.0 },
            league_reason,
        );
        league_evidence.league_pair = vec![a_league.to_owned(), b_league.to_owned()];
        evidence.push(league_evidence);

        let delta = self.kickoff_delta_minutes(a, b);
        let mut kickoff_ok = delta.is_some_and(|value| value <= self.kickoff_window_minutes);
        if same_id {
            kickoff_ok = true;
        } else if delta.is_none() {
            reasons.push("kickoff_missing".to_owned());
        } else if !kickoff_ok {
            reasons.push("kickoff_delta".to_owned());
        }
        let mut kickoff_evidence = evidence_record(
            "kickoff",
            "rule",
            if delta.is_some_and(|value| value <= 5.0) {
                1.0
            } else if delta.is_some() {
                0.8
            } else {
                0.0
            },
            "",
        );
        kickoff_evidence.kickoff_delta_minutes = delta;
        evidence.push(kickoff_evidence);

        let a_tags = category_set(a);
        let b_tags = category_set(b);
        let mut category_ok = a_tags == b_tags;
        if same_id {
            category_ok = true;
        } else if a.sport == TENNIS
            && a_tags != b_tags
            && (a_tags.is_empty() || a_tags == BTreeSet::from(["Women"]))
            && (b_tags.is_empty() || b_tags == BTreeSet::from(["Women"]))
        {
            let tennis_teams_ok = self.teams_match_details(a, b).0;
            category_ok =
                tennis_teams_ok && delta.is_some_and(|value| value <= self.kickoff_window_minutes);
        }
        if !category_ok {
            reasons.push("category_mismatch".to_owned());
        }

        let (mut teams_ok, mut is_swapped, _) = self.teams_ok(a, b);
        let mut team_reason = if teams_ok { "" } else { "team_unresolved" };
        let mut alias_source = if teams_ok {
            self.teams_match_details(a, b).2
        } else {
            ""
        };
        if same_id {
            let (aliased, alias_swapped, _) = self.teams_match_details(a, b);
            if aliased {
                teams_ok = true;
                team_reason = "betradar_id";
                is_swapped = alias_swapped;
                alias_source = "";
            } else {
                let direct = token_set_ratio(&a.home_team_normalized, &b.home_team_normalized)
                    + token_set_ratio(&a.away_team_normalized, &b.away_team_normalized);
                let swapped = token_set_ratio(&a.home_team_normalized, &b.away_team_normalized)
                    + token_set_ratio(&a.away_team_normalized, &b.home_team_normalized);
                match Self::orientation_from_scores(direct, swapped) {
                    Some(swapped) => {
                        teams_ok = true;
                        team_reason = "betradar_id";
                        is_swapped = swapped;
                        alias_source = "";
                    }
                    None => {
                        teams_ok = false;
                        team_reason = "orientation_unresolved";
                        alias_source = "";
                    }
                }
            }
        }
        if !alias_source.is_empty() && !(league_ok && kickoff_ok && category_ok) {
            teams_ok = false;
            team_reason = "team_unresolved";
        }

        let exact_teams = a.home_team_normalized == b.home_team_normalized
            && a.away_team_normalized == b.away_team_normalized;
        let (team_source, team_confidence, team_evidence_reason) = if !teams_ok {
            ("rule", 0.0, team_reason)
        } else if same_id {
            ("rule", 1.0, "betradar_id")
        } else {
            match alias_source {
                "ledger" => (
                    "ledger",
                    1.0,
                    if is_swapped {
                        "swapped"
                    } else {
                        "ledger_alias"
                    },
                ),
                "designator" => (
                    "rule",
                    1.0,
                    if is_swapped {
                        "swapped"
                    } else {
                        "club_designator"
                    },
                ),
                "abbreviation" => (
                    "rule",
                    1.0,
                    if is_swapped {
                        "swapped"
                    } else {
                        "token_abbreviation"
                    },
                ),
                "qualifier" => (
                    "rule",
                    1.0,
                    if is_swapped {
                        "swapped"
                    } else {
                        "one_sided_qualifier"
                    },
                ),
                "" if exact_teams => ("rule", 1.0, "exact"),
                "" => ("rule", 1.0, if is_swapped { "swapped" } else { "exact" }),
                _ => (
                    "allowlist",
                    1.0,
                    if is_swapped {
                        "swapped"
                    } else {
                        "allowlisted_alias"
                    },
                ),
            }
        };
        if !teams_ok {
            reasons.push(team_evidence_reason.to_owned());
        }
        let mut team_evidence = evidence_record(
            "team_identity",
            team_source,
            team_confidence,
            team_evidence_reason,
        );
        if team_source == "allowlist" {
            team_evidence.allowlist_entries = self.proving_allowlist_entries(a, b, is_swapped);
        }
        if team_source == "ledger" {
            team_evidence.evidence_keys = if is_swapped {
                vec![
                    team_alias_key(&a.home_team, &b.away_team),
                    team_alias_key(&a.away_team, &b.home_team),
                ]
            } else {
                vec![
                    team_alias_key(&a.home_team, &b.home_team),
                    team_alias_key(&a.away_team, &b.away_team),
                ]
            };
        }
        evidence.push(team_evidence);

        let mut link_reasons = BTreeSet::new();
        for match_row in [a, b] {
            let (link_evidence, settled) = self.link_evidence(match_row);
            if !settled {
                link_reasons.insert(if link_evidence.reason == "link_unverified" {
                    "link_unverified"
                } else {
                    "no_event_link"
                });
            }
            evidence.push(link_evidence);
        }
        reasons.extend(link_reasons.into_iter().map(str::to_owned));

        if different_id {
            reasons.push("betradar_mismatch".to_owned());
        }
        if leg_mismatch {
            reasons.push("leg_mismatch".to_owned());
        }
        GateResult {
            status: status_for_reasons(&reasons).to_owned(),
            reasons,
            evidence,
            is_swapped,
        }
    }

    fn group_team_reference(
        &self,
        group_value: &str,
        anchor_home_raw: &str,
        anchor_home_normalized: &str,
        anchor_away_raw: &str,
        anchor_away_normalized: &str,
    ) -> (String, String) {
        if group_value == anchor_home_normalized {
            (anchor_home_raw.to_owned(), group_value.to_owned())
        } else if group_value == anchor_away_normalized {
            (anchor_away_raw.to_owned(), group_value.to_owned())
        } else {
            (
                group_value.to_owned(),
                self.normalizer.normalize_team(group_value),
            )
        }
    }

    /// Check a candidate against the group's canonical team fields.
    pub fn group_team_orientation(
        &self,
        match_row: &Match,
        group: &MatchGroup,
        anchor: &Match,
    ) -> Option<(bool, bool)> {
        if group.canonical_home.is_empty() || group.canonical_away.is_empty() {
            return None;
        }
        let (group_home_raw, group_home_normalized) = self.group_team_reference(
            &group.canonical_home,
            &anchor.home_team,
            &anchor.home_team_normalized,
            &anchor.away_team,
            &anchor.away_team_normalized,
        );
        let (group_away_raw, group_away_normalized) = self.group_team_reference(
            &group.canonical_away,
            &anchor.home_team,
            &anchor.home_team_normalized,
            &anchor.away_team,
            &anchor.away_team_normalized,
        );
        let direct =
            self.team_pair_details(
                &match_row.home_team,
                &match_row.home_team_normalized,
                &group_home_raw,
                &group_home_normalized,
                &match_row.sport,
                "",
                "",
            )
            .0 && self
                .team_pair_details(
                    &match_row.away_team,
                    &match_row.away_team_normalized,
                    &group_away_raw,
                    &group_away_normalized,
                    &match_row.sport,
                    "",
                    "",
                )
                .0;
        if direct {
            return Some((true, false));
        }
        let swapped =
            self.team_pair_details(
                &match_row.home_team,
                &match_row.home_team_normalized,
                &group_away_raw,
                &group_away_normalized,
                &match_row.sport,
                "",
                "",
            )
            .0 && self
                .team_pair_details(
                    &match_row.away_team,
                    &match_row.away_team_normalized,
                    &group_home_raw,
                    &group_home_normalized,
                    &match_row.sport,
                    "",
                    "",
                )
                .0;
        if swapped {
            return Some((true, true));
        }

        let canonical_supported = group.matches.iter().any(|member| {
            member.home_team_normalized == group.canonical_home
                && member.away_team_normalized == group.canonical_away
        });
        if !canonical_supported {
            return Some((false, false));
        }
        let mut orientations = BTreeSet::new();
        for member in &group.matches {
            let direct =
                self.team_pair_details(
                    &match_row.home_team,
                    &match_row.home_team_normalized,
                    &member.home_team,
                    &member.home_team_normalized,
                    &match_row.sport,
                    &match_row.home_team_source,
                    &member.home_team_source,
                )
                .0 && self
                    .team_pair_details(
                        &match_row.away_team,
                        &match_row.away_team_normalized,
                        &member.away_team,
                        &member.away_team_normalized,
                        &match_row.sport,
                        &match_row.away_team_source,
                        &member.away_team_source,
                    )
                    .0;
            if direct {
                orientations.insert(false);
                continue;
            }
            let swapped =
                self.team_pair_details(
                    &match_row.home_team,
                    &match_row.home_team_normalized,
                    &member.away_team,
                    &member.away_team_normalized,
                    &match_row.sport,
                    &match_row.home_team_source,
                    &member.away_team_source,
                )
                .0 && self
                    .team_pair_details(
                        &match_row.away_team,
                        &match_row.away_team_normalized,
                        &member.home_team,
                        &member.home_team_normalized,
                        &match_row.sport,
                        &match_row.away_team_source,
                        &member.home_team_source,
                    )
                    .0;
            if swapped {
                orientations.insert(true);
            }
        }
        if orientations.len() == 1 {
            orientations
                .into_iter()
                .next()
                .map(|swapped| (true, swapped))
        } else {
            Some((false, false))
        }
    }

    /// Return an additional kickoff reason for the group's canonical time.
    pub fn group_kickoff_reason(
        &self,
        match_row: &Match,
        group: &MatchGroup,
    ) -> Option<&'static str> {
        let candidate = match_row.kickoff.as_deref().and_then(parse_timestamp);
        let canonical = group.kickoff.as_deref().and_then(parse_timestamp);
        if candidate.is_none() {
            return canonical.is_some().then_some("kickoff_missing");
        }
        let candidate = candidate.expect("candidate checked above");
        if match_row.sport == FOOTBALL {
            let canonical = canonical?;
            return ((candidate - canonical).abs() / 60.0 > self.kickoff_window_minutes)
                .then_some("kickoff_delta");
        }
        let mut deltas: Vec<f64> = group
            .matches
            .iter()
            .filter_map(|member| member.kickoff.as_deref().and_then(parse_timestamp))
            .map(|kickoff| (candidate - kickoff).abs() / 60.0)
            .collect();
        if deltas.is_empty() {
            let canonical = canonical?;
            deltas.push((candidate - canonical).abs() / 60.0);
        }
        (deltas.into_iter().fold(f64::INFINITY, f64::min) > self.kickoff_window_minutes)
            .then_some("kickoff_delta")
    }

    /// Evaluate a match against the canonical fields of an existing group.
    pub fn evaluate(&self, match_row: &Match, group: &MatchGroup) -> GateResult {
        let Some(anchor) = group.matches.first() else {
            let mut result = GateResult::empty(REJECTED);
            result.reasons.push("team_unresolved".to_owned());
            return result;
        };
        let group_sports: BTreeSet<&str> = group
            .matches
            .iter()
            .map(|member| member.sport.as_str())
            .collect();
        if !group_sports.contains(match_row.sport.as_str())
            || group.sport != match_row.sport
            || group_sports.len() > 1
        {
            return GateResult::rejected(
                "sport_mismatch",
                evidence_record("sport_identity", "rule", 0.0, "sport_mismatch"),
            );
        }
        let group_ids: BTreeSet<&str> = group
            .matches
            .iter()
            .map(|member| member.betradar_id.as_str())
            .filter(|id| !id.is_empty())
            .collect();
        if group_ids.len() > 1
            || (!match_row.betradar_id.is_empty()
                && !group_ids.is_empty()
                && !group_ids.contains(match_row.betradar_id.as_str()))
        {
            return GateResult::rejected(
                "betradar_mismatch",
                evidence_record("betradar_identity", "rule", 0.0, "betradar_mismatch"),
            );
        }

        let anchor = if !match_row.betradar_id.is_empty() {
            group
                .matches
                .iter()
                .find(|member| member.betradar_id == match_row.betradar_id)
                .unwrap_or(anchor)
        } else if match_row.sport != FOOTBALL {
            group
                .matches
                .iter()
                .min_by(|left, right| {
                    compare_anchor_distance(
                        anchor_distance(match_row, left),
                        anchor_distance(match_row, right),
                    )
                })
                .unwrap_or(anchor)
        } else {
            anchor
        };
        let mut result = self.evaluate_pair(match_row, anchor);
        let team_proved_by_id = result
            .evidence
            .iter()
            .any(|item| item.rule == "team_identity" && item.reason == "betradar_id");
        let group_teams = if team_proved_by_id {
            None
        } else {
            self.group_team_orientation(match_row, group, anchor)
        };
        if let Some((group_teams_ok, group_is_swapped)) = group_teams {
            result.is_swapped = if group_teams_ok {
                group_is_swapped
            } else {
                false
            };
            if !group_teams_ok
                && !result
                    .reasons
                    .iter()
                    .any(|reason| reason == "team_unresolved")
            {
                result.reasons.push("team_unresolved".to_owned());
            } else if group_teams_ok
                && result
                    .reasons
                    .iter()
                    .any(|reason| reason == "orientation_unresolved")
            {
                result
                    .reasons
                    .retain(|reason| reason != "orientation_unresolved");
                for item in &mut result.evidence {
                    if item.rule == "team_identity" {
                        item.confidence = 1.0;
                        item.reason = "group_canonical_teams".to_owned();
                        break;
                    }
                }
            }
            if group_teams_ok && match_row.sport != FOOTBALL {
                if let Some(index) = result
                    .reasons
                    .iter()
                    .position(|reason| reason == "league_mismatch")
                {
                    result.reasons.remove(index);
                    for item in &mut result.evidence {
                        if item.rule == "league_identity" && item.confidence < 1.0 {
                            item.confidence = 1.0;
                            item.reason = "group_canonical_teams".to_owned();
                            break;
                        }
                    }
                }
            }
        }

        let same_provider =
            !match_row.betradar_id.is_empty() && group_ids.contains(match_row.betradar_id.as_str());
        if !same_provider {
            let group_kickoff_reason = self.group_kickoff_reason(match_row, group);
            if let Some(reason) = group_kickoff_reason {
                if !result.reasons.iter().any(|existing| existing == reason) {
                    result.reasons.push(reason.to_owned());
                }
            } else if let Some(index) = result
                .reasons
                .iter()
                .position(|reason| reason == "kickoff_delta")
            {
                result.reasons.remove(index);
                for item in &mut result.evidence {
                    if item.rule == "kickoff" && item.confidence < 1.0 {
                        item.confidence = 1.0;
                        item.reason = "group_member_kickoff".to_owned();
                        break;
                    }
                }
            }
        }

        let match_league = match_row.league_normalized.as_str();
        let group_league = group.league.as_str();
        let group_leagues: BTreeSet<&str> = group
            .matches
            .iter()
            .map(|member| member.league_normalized.as_str())
            .filter(|league| !league.is_empty())
            .collect();
        let canonical_league_supported = !group_league.is_empty()
            && (group_leagues.contains(group_league)
                || group_leagues
                    .iter()
                    .any(|league| self.league_ok(group_league, league, &match_row.sport)));
        let canonical_reference = BTreeSet::from([group_league]);
        let league_references: Vec<&str> = if canonical_league_supported {
            group_leagues.iter().copied().collect()
        } else if group_league.is_empty() {
            Vec::new()
        } else {
            canonical_reference.iter().copied().collect()
        };
        let group_league_settles = !match_league.is_empty()
            && league_references.iter().any(|league| {
                match_league == *league || self.league_ok(match_league, league, &match_row.sport)
            });
        if group_league_settles {
            for item in &mut result.evidence {
                if item.rule == "league_identity" && item.confidence < 1.0 {
                    item.confidence = 1.0;
                    item.reason = "group_canonical_league".to_owned();
                    item.league_pair = vec![match_league.to_owned(), group_league.to_owned()];
                    break;
                }
            }
            if let Some(index) = result
                .reasons
                .iter()
                .position(|reason| reason == "league_mismatch")
            {
                result.reasons.remove(index);
            }
        }

        if group_teams.is_some_and(|(ok, _)| ok) {
            if let Some(index) = result
                .reasons
                .iter()
                .position(|reason| reason == "team_unresolved")
            {
                result.reasons.remove(index);
                for item in &mut result.evidence {
                    if item.rule == "team_identity" && item.confidence < 1.0 {
                        item.confidence = 1.0;
                        item.reason = "group_canonical_teams".to_owned();
                        break;
                    }
                }
            }
        }

        let league_settled = group_league_settles
            || team_proved_by_id
            || result.evidence.iter().any(|item| {
                item.rule == "league_identity"
                    && matches!(
                        item.reason.as_str(),
                        LEAGUE_UNMAPPED_TEAMS_EXACT | LEAGUE_POOLED_DIVISION_EXACT
                    )
            });
        let match_pool = self.pool_of_division.get(match_league);
        if match_pool.is_some_and(|pool| {
            group_leagues.iter().any(|league| {
                self.pool_of_division.get(*league) == Some(pool) && *league != match_league
            })
        }) && !result
            .reasons
            .iter()
            .any(|reason| reason == "league_mismatch")
        {
            result.reasons.push("league_mismatch".to_owned());
        }
        if !group_league.is_empty()
            && !league_settled
            && !match_league.is_empty()
            && match_league != group_league
            && !self.league_ok(match_league, group_league, &match_row.sport)
            && self.is_mapped_league(match_league)
            && self.is_mapped_league(group_league)
            && !result
                .reasons
                .iter()
                .any(|reason| reason == "league_mismatch")
        {
            result.reasons.push("league_mismatch".to_owned());
        }

        result.status = status_for_reasons(&result.reasons).to_owned();
        result
    }
}

fn category_set(match_row: &Match) -> BTreeSet<&str> {
    match_row.category_tags.iter().map(String::as_str).collect()
}

fn status_for_reasons(reasons: &[String]) -> &'static str {
    if reasons
        .iter()
        .any(|reason| HARD_REJECT_REASONS.contains(&reason.as_str()))
    {
        REJECTED
    } else if reasons.is_empty() {
        VERIFIED
    } else {
        SUGGESTED
    }
}

fn evidence_record(rule: &str, source: &str, confidence: f64, reason: &str) -> MatchEvidence {
    MatchEvidence {
        rule: rule.to_owned(),
        source: source.to_owned(),
        confidence,
        reason: reason.to_owned(),
        league_pair: Vec::new(),
        kickoff_delta_minutes: None,
        allowlist_entries: Vec::new(),
        evidence_keys: Vec::new(),
    }
}

#[derive(Debug, Clone, Copy)]
struct AnchorDistance {
    delta: f64,
    league: i32,
    category: i32,
}

fn anchor_distance(match_row: &Match, member: &Match) -> AnchorDistance {
    AnchorDistance {
        delta: match_row
            .kickoff
            .as_deref()
            .and_then(parse_timestamp)
            .zip(member.kickoff.as_deref().and_then(parse_timestamp))
            .map_or(f64::INFINITY, |(left, right)| (left - right).abs() / 60.0),
        league: i32::from(member.league_normalized != match_row.league_normalized),
        category: i32::from(member.category_tags != match_row.category_tags),
    }
}

fn compare_anchor_distance(left: AnchorDistance, right: AnchorDistance) -> std::cmp::Ordering {
    left.delta
        .total_cmp(&right.delta)
        .then_with(|| left.league.cmp(&right.league))
        .then_with(|| left.category.cmp(&right.category))
}

fn canonical_league_ids(config: &Config) -> BTreeSet<String> {
    let Some(mappings) = config
        .file("config/league_mappings.json")
        .and_then(Value::as_object)
    else {
        return BTreeSet::new();
    };
    mappings
        .iter()
        .filter(|(canonical, _)| !canonical.starts_with('_'))
        .filter(|(_, variations)| {
            variations
                .as_array()
                .is_some_and(|items| items.iter().any(Value::is_string))
        })
        .map(|(canonical, _)| canonical.clone())
        .collect()
}

fn load_pooled_divisions(
    config: &Config,
    canonical: &BTreeSet<String>,
) -> BTreeMap<String, String> {
    let Some(declared) = config
        .file("config/league_mappings.json")
        .and_then(|value| value.get("_pooled_divisions"))
        .and_then(Value::as_object)
    else {
        return BTreeMap::new();
    };
    let mut result = BTreeMap::new();
    for (pool, divisions) in declared {
        if !APPROVED_POOLED_LEAGUES.contains(&pool.as_str()) || !canonical.contains(pool) {
            continue;
        }
        let Some(divisions) = divisions.as_array() else {
            continue;
        };
        for division in divisions.iter().filter_map(Value::as_str) {
            if canonical.contains(division) && division != pool {
                result.insert(division.to_owned(), pool.clone());
            }
        }
    }
    result
}

/// Read only well-formed allowlist entries; malformed data grants no aliases.
pub fn alias_allowlist_from_config(config: &Config) -> BTreeSet<String> {
    let Some(aliases) = config
        .file("config/team_alias_allowlist.json")
        .and_then(|value| value.get("aliases"))
        .and_then(Value::as_array)
    else {
        return BTreeSet::new();
    };
    aliases
        .iter()
        .filter_map(Value::as_str)
        .filter(|entry| entry.matches('|').count() == 1)
        .filter_map(|entry| {
            let mut parts = entry.split('|');
            let left = parts.next()?.trim_matches(is_python_whitespace);
            let right = parts.next()?.trim_matches(is_python_whitespace);
            (!left.is_empty() && !right.is_empty()).then(|| format!("{left}|{right}"))
        })
        .collect()
}

/// Read only two-string equivalence pairs; malformed data grants no licence.
pub fn equivalences_from_config(config: &Config) -> BTreeSet<(String, String)> {
    let Some(pairs) = config
        .file("config/league_equivalences.json")
        .and_then(|value| value.get("pairs"))
        .and_then(Value::as_array)
    else {
        return BTreeSet::new();
    };
    pairs
        .iter()
        .filter_map(|pair| pair.as_array())
        .filter(|pair| pair.len() == 2)
        .filter_map(|pair| match (&pair[0], &pair[1]) {
            (Value::String(left), Value::String(right)) => Some((left.clone(), right.clone())),
            _ => None,
        })
        .collect()
}

fn python_str(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Null => "None".to_owned(),
        Value::Bool(value) => if *value { "True" } else { "False" }.to_owned(),
        other => other.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::deeplinks::DEEPLINK_CONFIG_PATH;
    use crate::evidence::Evidence;
    use crate::models::{Market, OddsValue};
    use crate::time::format_naive_seconds;
    use serde_json::{json, Map};
    use std::fs;
    use std::path::Path;
    use std::sync::OnceLock;

    const K: &str = "2026-09-25T18:00:00";

    fn config() -> &'static Config {
        static CONFIG: OnceLock<Config> = OnceLock::new();
        CONFIG.get_or_init(|| Config::load(env!("CARGO_MANIFEST_DIR")).unwrap())
    }

    fn gate() -> CertaintyGate {
        CertaintyGate::new(config(), BTreeSet::new(), BTreeSet::new(), None, 15.0)
    }

    fn gate_with(
        aliases: &[&str],
        equivalences: &[(&str, &str)],
        ledger: Option<Arc<MappingLedger>>,
    ) -> CertaintyGate {
        CertaintyGate::new(
            config(),
            aliases.iter().map(|entry| (*entry).to_owned()),
            equivalences
                .iter()
                .map(|(left, right)| ((*left).to_owned(), (*right).to_owned())),
            ledger,
            15.0,
        )
    }

    fn listing(bookmaker: &str, home: &str, away: &str, league: &str) -> Match {
        Match {
            bookmaker: bookmaker.to_owned(),
            sport: FOOTBALL.to_owned(),
            home_team: home.to_owned(),
            away_team: away.to_owned(),
            home_team_normalized: home.to_lowercase(),
            away_team_normalized: away.to_lowercase(),
            home_team_source: String::new(),
            away_team_source: String::new(),
            league: league.to_owned(),
            league_normalized: league.to_lowercase().replace(' ', "_"),
            country: String::new(),
            country_normalized: String::new(),
            kickoff: Some(K.to_owned()),
            markets: Vec::new(),
            url: String::new(),
            match_code: String::new(),
            event_id: String::new(),
            betradar_id: String::new(),
            leg: String::new(),
            source_context: BTreeMap::new(),
            deep_link_verified: true,
            category_tags: Vec::new(),
            is_swapped: false,
            is_live: false,
            fetched_at: None,
            source_updated_at: None,
        }
    }

    fn at(seconds: i64) -> String {
        format_naive_seconds(parse_timestamp(K).unwrap() + seconds as f64)
    }

    fn group_of(match_row: &Match) -> MatchGroup {
        MatchGroup {
            canonical_home: match_row.home_team_normalized.clone(),
            canonical_away: match_row.away_team_normalized.clone(),
            sport: match_row.sport.clone(),
            league: match_row.league_normalized.clone(),
            kickoff: match_row.kickoff.clone(),
            matches: vec![match_row.clone()],
            status: SUGGESTED.to_owned(),
            evidence: Vec::new(),
        }
    }

    fn item<'a>(result: &'a GateResult, rule: &str) -> &'a MatchEvidence {
        result
            .evidence
            .iter()
            .find(|item| item.rule == rule)
            .unwrap_or_else(|| panic!("missing {rule} evidence: {result:?}"))
    }

    fn accept_alias(ledger: &mut MappingLedger, left: &str, right: &str) {
        ledger
            .accept(
                "team_alias",
                &team_alias_key(left, right),
                &[Evidence::new("betradar_shared_id").with_scan("s1")],
                "proven",
            )
            .unwrap();
    }

    fn fingerprint(ledger: &mut MappingLedger, league: &str, teams: &[&str]) {
        let mut detail = Map::new();
        detail.insert(
            "teams".into(),
            Value::Array(
                teams
                    .iter()
                    .map(|team| Value::String((*team).into()))
                    .collect(),
            ),
        );
        ledger
            .accept(
                "league_fingerprint",
                league,
                &[Evidence::new("league_fingerprint").with_detail(detail)],
                "teams",
            )
            .unwrap();
    }

    fn config_at(root: &Path, declarations: Option<&str>) -> Config {
        let mut config = config().clone();
        config.root = root.to_path_buf();
        config.files.remove(DEEPLINK_CONFIG_PATH);
        config.errors.clear();
        if let Some(declarations) = declarations {
            let path = root.join(DEEPLINK_CONFIG_PATH);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, declarations).unwrap();
        }
        config
    }

    fn synthetic_gate(root: &Path, declarations: Value) -> CertaintyGate {
        CertaintyGate::new(
            &config_at(root, Some(&declarations.to_string())),
            BTreeSet::new(),
            BTreeSet::new(),
            None,
            15.0,
        )
    }

    #[test]
    fn result_defaults_and_evidence_defaults_match_python() {
        let result = GateResult::default();
        assert_eq!(result.status, SUGGESTED);
        assert!(result.reasons.is_empty());
        assert!(result.evidence.is_empty());
        assert!(!result.is_swapped);
        let evidence = evidence_record("rule", "rule", 0.0, "reason");
        assert!(evidence.league_pair.is_empty());
        assert_eq!(evidence.kickoff_delta_minutes, None);
        assert!(evidence.allowlist_entries.is_empty());
        assert!(evidence.evidence_keys.is_empty());
    }

    #[test]
    fn all_gates_pass_with_the_complete_evidence_order() {
        let gate = gate();
        let mut a = listing("mdshop", "Sarajevo", "Zeljeznicar", "BiH - Premier Liga");
        let mut b = listing("mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH");
        a.league_normalized.clear();
        b.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut a));
        gate.normalize(std::slice::from_mut(&mut b));
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(result.reasons.is_empty());
        assert_eq!(
            result
                .evidence
                .iter()
                .map(|item| item.rule.as_str())
                .collect::<Vec<_>>(),
            [
                "league_identity",
                "kickoff",
                "team_identity",
                "link_evidence",
                "link_evidence"
            ]
        );
        assert_eq!(item(&result, "team_identity").reason, "exact");
        assert_eq!(item(&result, "league_identity").confidence, 1.0);
        assert_eq!(item(&result, "kickoff").kickoff_delta_minutes, Some(0.0));
    }

    #[test]
    fn normalize_only_fills_missing_fields() {
        let gate = gate();
        let mut first = listing("a", "Sarajevo U21", "Zeljeznicar", "BiH - Premier Liga");
        first.league_normalized.clear();
        let mut matches = vec![
            first,
            Match {
                league_normalized: "kept_league".into(),
                home_team_normalized: "kept_home".into(),
                away_team_normalized: "kept_away".into(),
                category_tags: vec!["Kept".into()],
                ..listing("b", "Other", "Sides", "Other League")
            },
        ];
        gate.normalize(&mut matches);
        assert_eq!(matches[0].league_normalized, "premier_liga_bih");
        assert!(matches[0].category_tags.contains(&"U21".to_owned()));
        assert_eq!(matches[1].league_normalized, "kept_league");
        assert_eq!(matches[1].home_team_normalized, "kept_home");
        assert_eq!(matches[1].away_team_normalized, "kept_away");
        assert_eq!(matches[1].category_tags, ["Kept"]);
    }

    #[test]
    fn shipped_config_loads_without_lowering_the_verified_window() {
        let gate = CertaintyGate::from_config(config(), None);
        assert_eq!(gate.kickoff_window_minutes, 15.0);
        assert_eq!(
            config().capabilities.thresholds.kickoff_window_minutes,
            120.0
        );
        assert!(gate.alias_allowlist.contains("zeljeznicar|željezničar"));
        assert!(gate
            .league_equivalences
            .contains(&("europa_league".into(), "conference_league".into())));
    }

    #[test]
    fn malformed_optional_config_grants_no_aliases_or_equivalences() {
        let mut custom = config().clone();
        custom.files.insert(
            "config/team_alias_allowlist.json".into(),
            json!({"aliases": ["good|pair", "too|many|parts", "|empty", 4]}),
        );
        custom.files.insert(
            "config/league_equivalences.json".into(),
            json!({"pairs": [["a", "b"], ["c"], ["d", 4], "bad"]}),
        );
        assert_eq!(
            alias_allowlist_from_config(&custom),
            BTreeSet::from(["good|pair".to_owned()])
        );
        assert_eq!(
            equivalences_from_config(&custom),
            BTreeSet::from([("a".into(), "b".into())])
        );
    }

    #[test]
    fn aware_and_naive_kickoffs_compare_equal_in_both_orders() {
        let gate = gate();
        let a = listing("a", "Alpha", "Bravo", "League");
        let b = Match {
            kickoff: Some("2026-09-25T20:00:00+02:00".into()),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        assert_eq!(gate.evaluate_pair(&a, &b).status, VERIFIED);
        assert_eq!(gate.evaluate_pair(&b, &a).status, VERIFIED);
        assert_eq!(gate.kickoff_delta_minutes(&a, &b), Some(0.0));
    }

    #[test]
    fn kickoff_window_is_inclusive_and_missing_or_malformed_fails_closed() {
        let gate = gate();
        let a = listing("a", "Alpha", "Bravo", "League");
        let inside = Match {
            kickoff: Some(at(15 * 60)),
            ..a.clone()
        };
        let outside = Match {
            kickoff: Some(at(15 * 60 + 1)),
            ..a.clone()
        };
        let missing = Match {
            kickoff: None,
            ..a.clone()
        };
        let malformed = Match {
            kickoff: Some("2026-09-25T18:00:00CEST".into()),
            ..a.clone()
        };
        assert_eq!(gate.evaluate_pair(&a, &inside).status, VERIFIED);
        assert_eq!(gate.evaluate_pair(&a, &outside).reasons, ["kickoff_delta"]);
        assert_eq!(
            gate.evaluate_pair(&a, &missing).reasons,
            ["kickoff_missing"]
        );
        assert_eq!(
            gate.evaluate_pair(&a, &malformed).reasons,
            ["kickoff_missing"]
        );
        assert_eq!(
            item(&gate.evaluate_pair(&a, &outside), "kickoff").confidence,
            0.8
        );
    }

    #[test]
    fn kickoff_across_midnight_inside_the_window_verifies() {
        let gate = gate();
        let a = Match {
            kickoff: Some("2030-01-01T23:55:00".into()),
            ..listing("a", "Alpha", "Bravo", "League")
        };
        let b = Match {
            kickoff: Some("2030-01-02T00:05:00".into()),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        assert_eq!(gate.evaluate_pair(&a, &b).status, VERIFIED);
    }

    #[test]
    fn league_mismatch_is_a_hard_reject_even_for_exact_teams() {
        let gate = gate();
        let mut a = listing("a", "Alpha", "Bravo", "BiH - Premier Liga");
        let mut b = listing("b", "Alpha", "Bravo", "Engleska - Premier liga");
        a.league_normalized.clear();
        b.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut a));
        gate.normalize(std::slice::from_mut(&mut b));
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["league_mismatch"]);
        assert_eq!(item(&result, "league_identity").confidence, 0.0);
    }

    #[test]
    fn an_unmapped_league_is_settled_only_by_an_exact_fixture() {
        let gate = gate();
        let a = listing("a", "Alpha", "Bravo", "Known Competition");
        let b = listing("b", "Alpha", "Bravo", "Liga totally unknown");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(
            item(&result, "league_identity").reason,
            LEAGUE_UNMAPPED_TEAMS_EXACT
        );
        let changed = listing("b", "Alpha", "Different", "Liga totally unknown");
        let refused = gate.evaluate_pair(&a, &changed);
        assert!(refused.reasons.contains(&"league_mismatch".to_owned()));
        let late = Match {
            kickoff: Some(at(16 * 60)),
            ..b
        };
        assert!(gate
            .evaluate_pair(&a, &late)
            .reasons
            .contains(&"league_mismatch".to_owned()));
    }

    #[test]
    fn explicit_and_ledger_league_equivalences_are_pair_scoped() {
        let pair = [("europa_league", "conference_league")];
        let gate = gate_with(&[], &pair, None);
        assert!(gate.league_ok("europa_league", "conference_league", FOOTBALL));
        assert!(gate.league_ok("conference_league", "europa_league", FOOTBALL));
        assert!(!gate.league_ok("europa_league", "champions_league", FOOTBALL));

        let mut ledger = MappingLedger::new("unused");
        ledger
            .accept(
                "league_equivalence",
                &league_equivalence_key("alpha_league", "beta_league"),
                &[Evidence::new("exact_shared_fixture")],
                "fixture",
            )
            .unwrap();
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        assert!(gate.league_ok("alpha_league", "beta_league", FOOTBALL));
        assert!(!gate.league_ok("alpha_league", "gamma_league", FOOTBALL));
    }

    #[test]
    fn stale_quarantined_and_rejected_ledger_claims_never_authorize() {
        for state in ["stale", "quarantined", "rejected"] {
            let mut ledger = MappingLedger::new("unused");
            ledger
                .accept(
                    "team_alias",
                    &team_alias_key("Alpha", "Delta"),
                    &[Evidence::new(if state == "quarantined" {
                        "similarity"
                    } else {
                        "betradar_shared_id"
                    })],
                    "test",
                )
                .unwrap();
            let claim = ledger
                .get_mut("team_alias", &team_alias_key("Alpha", "Delta"))
                .unwrap();
            if state == "stale" {
                claim.last_seen = "2020-01-01T00:00:00".into();
            } else if state == "rejected" {
                claim.status = crate::evidence::REJECTED.into();
            }
            let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
            assert!(!gate.ledger_alias("Alpha", "Delta", "", ""), "{state}");
        }
    }

    #[test]
    fn league_fingerprints_require_fixture_subset_and_a_specific_relation() {
        let mut ledger = MappingLedger::new("unused");
        fingerprint(&mut ledger, "generic", &["alpha", "beta", "gamma", "delta"]);
        fingerprint(&mut ledger, "specific", &["alpha", "beta"]);
        fingerprint(&mut ledger, "other", &["alpha", "beta"]);
        fingerprint(&mut ledger, "unrelated", &["epsilon", "zeta"]);
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        assert!(gate.same_competition("generic", "specific", "Alpha", "Beta"));
        assert!(gate.same_competition("generic", "other", "Alpha", "Beta"));
        assert!(!gate.same_competition("bundesliga", "deutschland, bundesliga", "Mainz", "Bayern"));
        assert!(!gate.same_competition("generic", "unrelated", "Alpha", "Beta"));
        assert!(!gate.same_competition("generic", "specific", "Alpha", "Epsilon"));
    }

    #[test]
    fn equal_fingerprint_sets_require_exactly_one_generic_name() {
        let mut ledger = MappingLedger::new("unused");
        for league in ["bundesliga", "deutschland, bundesliga", "other"] {
            fingerprint(&mut ledger, league, &["mainz", "bayern"]);
        }
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        assert!(gate.same_competition("bundesliga", "deutschland, bundesliga", "Mainz", "Bayern"));
        assert!(!gate.same_competition("other", "deutschland, bundesliga", "Mainz", "Bayern"));
        assert!(!gate.same_competition("bundesliga", "deutschland, bundesliga", "Alpha", "Beta"));
    }

    #[test]
    fn a_fingerprint_league_acceptance_has_the_exact_evidence_note() {
        let mut ledger = MappingLedger::new("unused");
        fingerprint(
            &mut ledger,
            "europa_league",
            &["alpha", "beta", "gamma", "delta"],
        );
        fingerprint(&mut ledger, "conference_league", &["alpha", "beta"]);
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        let a = listing("a", "Alpha", "Beta", "First");
        let b = listing("b", "Alpha", "Beta", "Second");
        let mut a = a;
        let mut b = b;
        a.league_normalized = "europa_league".into();
        b.league_normalized = "conference_league".into();
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(
            item(&result, "league_identity").reason,
            "league_fingerprint"
        );
    }

    #[test]
    fn category_comparison_is_a_set_and_mismatch_is_a_hard_reject() {
        let gate = gate();
        let a = Match {
            category_tags: vec!["Women".into(), "U21".into()],
            ..listing("a", "Alpha", "Bravo", "League")
        };
        let b = Match {
            category_tags: vec!["U21".into(), "Women".into(), "Women".into()],
            ..listing("b", "Alpha", "Bravo", "League")
        };
        assert_eq!(gate.evaluate_pair(&a, &b).status, VERIFIED);
        let senior = listing("b", "Alpha", "Bravo", "League");
        let result = gate.evaluate_pair(&a, &senior);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["category_mismatch"]);
    }

    #[test]
    fn a_shared_provider_id_bridges_a_missing_category_but_not_a_sport() {
        let gate = gate();
        let mut a = listing("a", "Alba Berlin", "Panathinaikos", "Group C");
        let mut b = listing("b", "Alba Berlin W", "Panathinaikos W", "Evrokup Ž");
        a.sport = "basketball".into();
        b.sport = "basketball".into();
        a.betradar_id = "75214250".into();
        b.betradar_id = "75214250".into();
        b.category_tags = vec!["Women".into()];
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        a.sport = FOOTBALL.into();
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["sport_mismatch"]);
        assert_eq!(result.evidence.len(), 1);
        assert_eq!(item(&result, "sport_identity").reason, "sport_mismatch");
    }

    #[test]
    fn tennis_missing_women_marker_requires_proven_players_and_kickoff() {
        let gate = gate();
        let mut a = listing("a", "Zverev A.", "Musetti L.", "ITF");
        let mut b = listing("b", "Alexander Zverev", "Lorenzo Musetti", "ITF");
        a.sport = TENNIS.into();
        b.sport = TENNIS.into();
        a.home_team_normalized = "zverev a".into();
        a.away_team_normalized = "musetti l".into();
        b.home_team_normalized = "alexander zverev".into();
        b.away_team_normalized = "lorenzo musetti".into();
        b.category_tags = vec!["Women".into()];
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(item(&result, "team_identity").reason, "allowlisted_alias");
        b.kickoff = Some(at(16 * 60));
        let result = gate.evaluate_pair(&a, &b);
        assert!(result.reasons.contains(&"category_mismatch".to_owned()));
        assert!(result.reasons.contains(&"team_unresolved".to_owned()));
    }

    #[test]
    fn sport_mismatch_is_outermost_for_every_sport_pair() {
        let gate = gate();
        let sports = [FOOTBALL, "basketball", TENNIS, "ice_hockey"];
        for left in sports {
            for right in sports {
                if left == right {
                    continue;
                }
                let a = Match {
                    sport: left.into(),
                    betradar_id: "same".into(),
                    ..listing("a", "Same", "Names", "League")
                };
                let b = Match {
                    sport: right.into(),
                    betradar_id: "same".into(),
                    ..listing("b", "Same", "Names", "League")
                };
                let result = gate.evaluate_pair(&a, &b);
                assert_eq!(result.status, REJECTED);
                assert_eq!(result.reasons, ["sport_mismatch"]);
                assert_eq!(result.evidence.len(), 1);
            }
        }
    }

    #[test]
    fn exact_swap_and_exact_direct_are_rule_evidence() {
        let gate = gate_with(&["alpha|alpha beta"], &[], None);
        let a = listing("a", "Alpha", "Alpha Beta", "League");
        let b = listing("b", "Alpha Beta", "Alpha", "League");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED);
        assert!(result.is_swapped);
        assert_eq!(item(&result, "team_identity").source, "rule");
        assert_eq!(item(&result, "team_identity").reason, "swapped");
    }

    #[test]
    fn fuzzy_swap_requires_both_team_slots() {
        let gate = gate_with(&["alpha united|alpha"], &[], None);
        let a = listing("a", "Alpha United", "Bravo United", "League");
        let b = listing("b", "Gamma United", "Alpha", "League");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, SUGGESTED);
        assert_eq!(result.reasons, ["team_unresolved"]);
        assert!(!result.is_swapped);
    }

    #[test]
    fn a_complete_alias_swap_is_proven_and_survives_other_failed_gates() {
        let gate = gate_with(&["alpha united|alpha"], &[], None);
        let a = listing("a", "Alpha United", "Bravo United", "League A");
        let b = listing("b", "Bravo United", "Alpha", "League B");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, REJECTED);
        assert!(result.reasons.contains(&"league_mismatch".to_owned()));
        assert!(result.is_swapped);
        assert_eq!(item(&result, "team_identity").source, "rule");
        assert_eq!(item(&result, "team_identity").reason, "team_unresolved");
    }

    #[test]
    fn fuzzy_normalizer_collision_requires_an_explicit_alias() {
        let gate = gate();
        let mut a = listing("a", "Sarajevo", "Thun", "Liga Evrope");
        let mut b = listing("b", "Sarjevo", "Thun", "Liga Evrope");
        a.home_team_normalized.clear();
        a.away_team_normalized.clear();
        b.home_team_normalized.clear();
        b.away_team_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut a));
        gate.normalize(std::slice::from_mut(&mut b));
        assert_eq!(a.home_team_normalized, b.home_team_normalized);
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, SUGGESTED);
        assert_eq!(result.reasons, ["team_unresolved"]);
        let allowed = gate_with(&["sarjevo|sarajevo"], &[], None).evaluate_pair(&a, &b);
        assert_eq!(allowed.status, VERIFIED, "{allowed:?}");
        assert_eq!(item(&allowed, "team_identity").source, "allowlist");
    }

    #[test]
    fn allowlist_evidence_names_only_the_proving_entries() {
        let proving = ["alpha united|alpha", "bravo city|bravo"];
        let mut aliases = proving
            .iter()
            .map(|entry| (*entry).to_owned())
            .collect::<BTreeSet<_>>();
        for index in 0..2000 {
            aliases.insert(format!("unrelated {index}|other {index}"));
        }
        let gate = CertaintyGate::new(config(), aliases, BTreeSet::new(), None, 15.0);
        let a = listing("a", "Alpha United", "Bravo City", "League");
        let b = listing("b", "Alpha", "Bravo", "League");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        let team = item(&result, "team_identity");
        assert_eq!(team.source, "allowlist");
        assert_eq!(team.allowlist_entries.len(), 2);
        assert!(proving
            .iter()
            .all(|entry| team.allowlist_entries.iter().any(|found| found == entry)));
    }

    #[test]
    fn allowlist_index_follows_in_place_additions() {
        let mut aliases = BTreeSet::from(["unrelated one|unrelated two".to_owned()]);
        let mut gate = CertaintyGate::new(config(), aliases.clone(), BTreeSet::new(), None, 15.0);
        assert!(!gate.is_allowlisted("Alpha United", "Alpha"));
        aliases.insert("alpha united|alpha".into());
        gate.alias_allowlist = aliases;
        assert!(gate.is_allowlisted("Alpha United", "Alpha"));
        gate.alias_allowlist.insert("bravo city|bravo".into());
        assert!(gate.is_allowlisted("Bravo City", "Bravo"));
    }

    #[test]
    fn ledger_alias_precedes_allowlist_and_uses_book_source_spellings() {
        let mut ledger = MappingLedger::new("unused");
        accept_alias(&mut ledger, "Pr.Munster/Ž", "Preussen Munster Wom.");
        let gate = gate_with(
            &["pr munster ž|preussen munster ž"],
            &[],
            Some(Arc::new(ledger)),
        );
        assert!(gate.ledger_alias(
            "Pr.Munster (W)",
            "Preussen Munster (W)",
            "Pr.Munster/Ž",
            "Preussen Munster Wom.",
        ));
        assert!(!gate.ledger_alias(
            "Pr.Munster (W)",
            "Arminia Bielefeld (W)",
            "Pr.Munster/Ž",
            "Arminia Bielefeld Wom.",
        ));
        let (ok, source) = gate.team_pair_details(
            "Pr.Munster (W)",
            "pr munster w",
            "Preussen Munster (W)",
            "preussen munster w",
            FOOTBALL,
            "Pr.Munster/Ž",
            "Preussen Munster Wom.",
        );
        assert!(ok);
        assert_eq!(source, "ledger");
    }

    #[test]
    fn ledger_alias_verifies_without_the_legacy_allowlist_and_records_keys() {
        let mut ledger = MappingLedger::new("unused");
        let key = team_alias_key("Man. Utd", "Manchester United");
        accept_alias(&mut ledger, "Man. Utd", "Manchester United");
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        let a = listing("a", "Como", "Manchester United", "England 1");
        let b = listing("b", "Como", "Man. Utd", "England 1");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        let team = item(&result, "team_identity");
        assert_eq!(team.source, "ledger");
        assert_eq!(team.reason, "ledger_alias");
        assert!(team.evidence_keys.contains(&key));
    }

    #[test]
    fn a_ledger_alias_never_leaks_to_another_pair() {
        let mut ledger = MappingLedger::new("unused");
        accept_alias(&mut ledger, "Man. Utd", "Manchester United");
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        let a = listing("a", "Como", "Manchester United", "England 1");
        let b = listing("b", "Como", "Man. City", "England 1");
        assert!(gate
            .evaluate_pair(&a, &b)
            .reasons
            .contains(&"team_unresolved".to_owned()));
    }

    #[test]
    fn ledger_aliases_can_prove_a_shared_id_orientation() {
        let mut ledger = MappingLedger::new("unused");
        accept_alias(&mut ledger, "Alpha", "Delta");
        accept_alias(&mut ledger, "Bravo", "Charlie");
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        let a = Match {
            betradar_id: "111".into(),
            ..listing("a", "Alpha", "Bravo", "League")
        };
        let b = Match {
            betradar_id: "111".into(),
            ..listing("b", "Charlie", "Delta", "League")
        };
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(result.is_swapped);
        assert_eq!(item(&result, "team_identity").reason, "betradar_id");
    }

    #[test]
    fn club_designators_are_dropped_but_identity_words_are_not() {
        let gate = gate();
        for (left, right) in [
            ("FC Liefering", "Liefering"),
            ("SV Austria Salzburg", "Austria Salzburg"),
        ] {
            let canonical = match left {
                "FC Liefering" => "liefering",
                "SV Austria Salzburg" => "austria salzburg",
                other => other,
            };
            let (ok, source) =
                gate.team_pair_details(left, canonical, right, canonical, FOOTBALL, "", "");
            assert!(ok, "{left} / {right}");
            assert_eq!(source, "designator");
        }
        assert!(
            !gate
                .team_pair_details(
                    "Atletico Madrid",
                    "madrid",
                    "Madrid",
                    "madrid",
                    FOOTBALL,
                    "",
                    ""
                )
                .0
        );
    }

    #[test]
    fn token_abbreviations_and_lossless_raw_keys_match_python() {
        let gate = gate();
        for (left, right) in [
            ("Man Utd", "Manchester Utd"),
            ("Dynamo D", "Dynamo Dresden"),
            ("Qingdao H", "Qingdao Hainiu"),
            ("Cambridge United", "Cambridge Utd"),
            ("St Mirren", "Saint Mirren"),
        ] {
            let (ok, source) =
                gate.team_pair_details(left, "left", right, "right", FOOTBALL, "", "");
            assert!(ok, "{left} / {right}");
            assert_eq!(source, "abbreviation");
        }
        assert_eq!(
            CertaintyGate::raw_team_key("Wingate&Finchley"),
            CertaintyGate::raw_team_key("Wingate & Finchley")
        );
        assert!(
            gate.team_pair_details(
                "Shimizu S-Pulse",
                "shimizu s-pulse",
                "Shimizu S Pulse",
                "shimizu s pulse",
                FOOTBALL,
                "",
                ""
            )
            .0
        );
        assert!(
            !gate
                .team_pair_details(
                    "Manchester Utd",
                    "manchester_utd",
                    "Manchester City",
                    "manchester_city",
                    FOOTBALL,
                    "",
                    ""
                )
                .0
        );
        assert_eq!(
            gate.team_pair_details(
                "Central Coast (W)",
                "central coast w",
                "Central Coast Mariners (W)",
                "central coast mariners w",
                FOOTBALL,
                "",
                ""
            )
            .1,
            "qualifier"
        );
    }

    #[test]
    fn one_sided_qualifiers_preserve_distinctive_tokens_only() {
        let gate = gate();
        for (left, right) in [
            ("Werder", "Werder Bremen"),
            ("Bayern", "Bayern Munich"),
            ("Central Coast (W)", "Central Coast Mariners (W)"),
            ("Slatina CSM", "CSM Slatina"),
        ] {
            assert_eq!(
                gate.team_pair_details(left, "left", right, "right", FOOTBALL, "", "")
                    .1,
                "qualifier",
                "{left} / {right}"
            );
        }
        for (left, right) in [
            ("Manchester", "Manchester City"),
            ("Milan", "Inter Milan"),
            ("Madrid", "Real Madrid"),
            ("Atletico Madrid", "Madrid"),
            ("Sporting", "Sporting CP"),
        ] {
            assert!(
                !gate
                    .team_pair_details(left, "left", right, "right", FOOTBALL, "", "")
                    .0,
                "{left} / {right}"
            );
        }
    }

    #[test]
    fn nonfootball_names_use_only_sport_safe_rules() {
        let gate = gate_with(&["alpha|delta"], &[], None);
        assert!(
            !gate
                .team_pair_details("Alpha", "alpha", "Delta", "delta", "basketball", "", "")
                .0
        );
        assert!(
            gate.team_pair_details(
                "Zverev A.",
                "zverev a",
                "Zverev, Alexander",
                "zverev alexander",
                TENNIS,
                "",
                ""
            )
            .0
        );
        assert!(
            !gate
                .team_pair_details(
                    "Zverev M.",
                    "zverev m",
                    "Zverev, Alexander",
                    "zverev alexander",
                    TENNIS,
                    "",
                    ""
                )
                .0
        );
        assert_eq!(
            gate.team_pair_details(
                "Man Utd",
                "man utd",
                "Manchester Utd",
                "manchester utd",
                "basketball",
                "",
                ""
            )
            .1,
            "abbreviation"
        );
    }

    #[test]
    fn canonical_same_ignores_only_punctuation_spacing() {
        let gate = gate();
        assert!(gate.same_canonical("o higgins", "ohiggins"));
        assert!(!gate.same_canonical("o higgins", "o higginz"));
        assert_eq!(
            CertaintyGate::surface_team_key("  Željezničar...  "),
            "zeljeznicar"
        );
    }

    #[test]
    fn different_provider_ids_and_legs_are_late_hard_rejections() {
        let gate = gate();
        let a = Match {
            betradar_id: "111".into(),
            leg: "1".into(),
            ..listing("a", "Alpha", "Bravo", "League")
        };
        let b = Match {
            betradar_id: "222".into(),
            leg: "2".into(),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["betradar_mismatch", "leg_mismatch"]);
        let same_leg = Match {
            leg: "1".into(),
            ..b.clone()
        };
        assert!(gate
            .evaluate_pair(&a, &same_leg)
            .reasons
            .contains(&"betradar_mismatch".to_owned()));
        let mut whitespace = a.clone();
        whitespace.leg = " 1 ".into();
        assert_eq!(
            gate.evaluate_pair(&whitespace, &same_leg).reasons,
            ["betradar_mismatch"]
        );
    }

    #[test]
    fn a_shared_provider_id_overrides_league_kickoff_and_category_only() {
        let gate = gate();
        let mut a = Match {
            betradar_id: "111".into(),
            ..listing("a", "Manchester City", "Arsenal", "England 1")
        };
        let b = Match {
            betradar_id: "111".into(),
            kickoff: Some(at(60 * 60)),
            category_tags: vec!["Women".into()],
            league: "Other League".into(),
            league_normalized: "other_league".into(),
            home_team: "Manchester City FC".into(),
            home_team_normalized: "manchester city fc".into(),
            away_team: "Arsenal London".into(),
            away_team_normalized: "arsenal london".into(),
            ..listing("b", "", "", "")
        };
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(item(&result, "league_identity").reason, "betradar_id");
        assert_eq!(item(&result, "team_identity").reason, "betradar_id");
        assert_eq!(item(&result, "kickoff").kickoff_delta_minutes, Some(60.0));
        let mut wrong_leg = b.clone();
        wrong_leg.leg = "2".into();
        a.leg = "1".into();
        assert!(gate
            .evaluate_pair(&a, &wrong_leg)
            .reasons
            .contains(&"leg_mismatch".to_owned()));
    }

    #[test]
    fn a_one_sided_provider_id_changes_nothing() {
        let gate = gate();
        let a = Match {
            betradar_id: "111".into(),
            ..listing("a", "Manchester City", "Arsenal", "England 1")
        };
        let b = listing(
            "b",
            "Arsenal London",
            "Manchester City FC",
            "Premier League",
        );
        let result = gate.evaluate_pair(&a, &b);
        assert_ne!(result.status, VERIFIED);
        assert!(result.reasons.contains(&"team_unresolved".to_owned()));
    }

    #[test]
    fn provider_orientation_has_unchanged_absolute_and_margin_bars() {
        assert_eq!(
            CertaintyGate::orientation_from_scores(60.0, 40.0),
            Some(false)
        );
        assert_eq!(
            CertaintyGate::orientation_from_scores(40.0, 60.0),
            Some(true)
        );
        assert_eq!(
            CertaintyGate::orientation_from_scores(80.0, 60.0),
            Some(false)
        );
        assert_eq!(CertaintyGate::orientation_from_scores(59.999, 40.0), None);
        assert_eq!(CertaintyGate::orientation_from_scores(79.999, 60.0), None);
        assert_eq!(CertaintyGate::orientation_from_scores(50.0, 50.0), None);
    }

    #[test]
    fn provider_id_refuses_noise_only_orientation_and_accepts_a_decisive_reversal() {
        let gate = gate();
        let a = Match {
            betradar_id: "111".into(),
            ..listing("a", "Torque", "Racing Club", "Uruguay 1")
        };
        let mut b = Match {
            betradar_id: "111".into(),
            ..listing("b", "Montevideo City", "RC Montevideo", "Uruguay 1")
        };
        b.home_team_normalized = "montevideo city".into();
        b.away_team_normalized = "montevideo".into();
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["orientation_unresolved"]);
        assert!(!result.is_swapped);

        let a = Match {
            betradar_id: "111".into(),
            ..listing("a", "Sarajevo", "Zeljeznicar", "BiH Premier Liga")
        };
        let b = Match {
            betradar_id: "111".into(),
            ..listing("b", "FK Zeljeznicar", "Sarajevo", "Premijer Liga")
        };
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(result.is_swapped);
    }

    #[test]
    fn fuzzy_similarity_alone_never_verifies_identity() {
        let gate = gate();
        let names = [
            "Arsenal",
            "Chelsea",
            "Sarajevo",
            "Zeljeznicar",
            "Real Madrid",
            "Barcelona",
            "Bayern Munich",
            "Borussia Dortmund",
            "Manchester United",
            "Manchester City",
        ];
        for left in names {
            for right in names {
                if CertaintyGate::raw_team_key(left) == CertaintyGate::raw_team_key(right) {
                    continue;
                }
                let a = listing("a", left, "Fixed Away", "League");
                let b = listing("b", right, "Fixed Away", "League");
                assert_ne!(
                    gate.evaluate_pair(&a, &b).status,
                    VERIFIED,
                    "{left} / {right}"
                );
            }
        }
    }

    #[test]
    fn every_rejection_reason_and_combined_order_is_reachable() {
        let gate = gate();
        let mut a = Match {
            betradar_id: "111".into(),
            leg: "1".into(),
            deep_link_verified: false,
            ..listing("undeclared", "Alpha", "Bravo", "BiH - Premier Liga")
        };
        let mut b = Match {
            betradar_id: "222".into(),
            leg: "2".into(),
            kickoff: None,
            deep_link_verified: false,
            category_tags: vec!["U21".into()],
            ..listing(
                "also_undeclared",
                "Gamma",
                "Delta",
                "Engleska - Premier liga",
            )
        };
        b.url = "https://example.test/unproven".into();
        a.league_normalized.clear();
        b.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut a));
        gate.normalize(std::slice::from_mut(&mut b));
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, REJECTED);
        assert_eq!(
            result.reasons,
            [
                "league_mismatch",
                "kickoff_missing",
                "category_mismatch",
                "team_unresolved",
                "link_unverified",
                "no_event_link",
                "betradar_mismatch",
                "leg_mismatch"
            ]
        );
        let orientation = gate.evaluate_pair(
            &Match {
                betradar_id: "333".into(),
                ..listing("a", "Aa", "Bb", "League")
            },
            &Match {
                betradar_id: "333".into(),
                ..listing("b", "Cc", "Dd", "League")
            },
        );
        assert!(orientation
            .reasons
            .contains(&"orientation_unresolved".to_owned()));
        for reason in HARD_REJECT_REASONS {
            assert!(
                result
                    .reasons
                    .iter()
                    .chain(&orientation.reasons)
                    .any(|found| found == reason),
                "{reason}"
            );
        }
        assert!(!HARD_REJECT_REASONS.contains(&"sport_mismatch"));
    }

    #[test]
    fn browser_proof_wins_over_every_declaration_state() {
        let temp = tempfile::tempdir().unwrap();
        let gate = synthetic_gate(
            temp.path(),
            json!({
                "silent": {},
                "route": {"supports_event_id": true},
                "pattern": {"supports_event_id": true, "route_pattern_verified": true},
                "no_route": {"supports_event_id": false}
            }),
        );
        for bookmaker in ["silent", "route", "pattern", "no_route"] {
            let a = Match {
                bookmaker: bookmaker.into(),
                deep_link_verified: true,
                ..listing(bookmaker, "Alpha", "Bravo", "League")
            };
            let b = Match {
                bookmaker: "no_route".into(),
                ..listing("no_route", "Alpha", "Bravo", "League")
            };
            let result = gate.evaluate_pair(&a, &b);
            assert_eq!(result.status, VERIFIED, "{bookmaker}: {result:?}");
            let links: Vec<_> = result
                .evidence
                .iter()
                .filter(|item| item.rule == "link_evidence")
                .collect();
            assert_eq!(links[0].reason, "verified_link");
            assert_eq!(links[0].confidence, 1.0);
        }
    }

    #[test]
    fn route_pattern_needs_an_id_and_explicit_false_settles_with_url_or_id() {
        let temp = tempfile::tempdir().unwrap();
        let gate = synthetic_gate(
            temp.path(),
            json!({
                "pattern": {"supports_event_id": true, "route_pattern_verified": true},
                "no_route": {"supports_event_id": false},
                "unproven": {"supports_event_id": true}
            }),
        );
        let partner = Match {
            deep_link_verified: false,
            ..listing("no_route", "Alpha", "Bravo", "League")
        };
        let with_id = Match {
            bookmaker: "pattern".into(),
            event_id: "42".into(),
            deep_link_verified: false,
            ..listing("pattern", "Alpha", "Bravo", "League")
        };
        let result = gate.evaluate_pair(&with_id, &partner);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(
            result
                .evidence
                .iter()
                .find(|item| item.rule == "link_evidence")
                .unwrap()
                .reason,
            "route_pattern_verified"
        );
        let without_id = Match {
            event_id: String::new(),
            ..with_id
        };
        assert_eq!(
            gate.evaluate_pair(&without_id, &partner).reasons,
            ["link_unverified"]
        );
        let no_route = Match {
            bookmaker: "no_route".into(),
            event_id: "42".into(),
            url: "https://fallback.test/".into(),
            deep_link_verified: false,
            ..listing("no_route", "Alpha", "Bravo", "League")
        };
        let result = gate.evaluate_pair(&no_route, &partner);
        assert_eq!(result.status, VERIFIED);
        let links: Vec<_> = result
            .evidence
            .iter()
            .filter(|item| item.rule == "link_evidence")
            .collect();
        assert!(links
            .iter()
            .all(|item| item.reason == "no_event_link" && item.confidence == 1.0));
    }

    #[test]
    fn silence_declared_routes_and_capture_gaps_have_distinct_link_reasons() {
        let temp = tempfile::tempdir().unwrap();
        let gate = synthetic_gate(temp.path(), json!({"route": {"supports_event_id": true}}));
        let silent = Match {
            bookmaker: "silent".into(),
            deep_link_verified: false,
            ..listing("silent", "Alpha", "Bravo", "League")
        };
        let declared = Match {
            bookmaker: "route".into(),
            deep_link_verified: false,
            ..listing("route", "Alpha", "Bravo", "League")
        };
        let result = gate.evaluate_pair(&silent, &declared);
        assert_eq!(result.status, SUGGESTED);
        assert_eq!(result.reasons, ["link_unverified", "no_event_link"]);
        let notes: Vec<_> = result
            .evidence
            .iter()
            .filter(|item| item.rule == "link_evidence")
            .collect();
        assert_eq!(notes.len(), 2);
        assert!(notes.iter().all(|item| item.confidence == 0.0));
        let with_url = Match {
            url: "https://silent.test/event".into(),
            ..silent
        };
        assert_eq!(
            gate.evaluate_pair(&with_url, &declared).reasons,
            ["link_unverified"]
        );
    }

    #[test]
    fn malformed_or_missing_declarations_fail_safe() {
        for declarations in [
            json!({"missingkey": {"template": "https://x.test/"}, "stringy": {"supports_event_id": "false"}, "nulled": {"supports_event_id": null}, "declared": {"supports_event_id": false}}),
            json!([]),
            json!(null),
        ] {
            let temp = tempfile::tempdir().unwrap();
            let gate = synthetic_gate(temp.path(), declarations);
            let partner = Match {
                bookmaker: "declared".into(),
                deep_link_verified: false,
                ..listing("declared", "Alpha", "Bravo", "League")
            };
            for bookmaker in ["missingkey", "stringy", "nulled", "unknown"] {
                let candidate = Match {
                    bookmaker: bookmaker.into(),
                    deep_link_verified: false,
                    ..listing(bookmaker, "Alpha", "Bravo", "League")
                };
                let result = gate.evaluate_pair(&candidate, &partner);
                assert_ne!(result.status, VERIFIED, "{bookmaker}");
                assert!(
                    result.reasons.contains(&"no_event_link".to_owned()),
                    "{bookmaker}: {result:?}"
                );
            }
        }
        let temp = tempfile::tempdir().unwrap();
        let gate = CertaintyGate::new(
            &config_at(temp.path(), None),
            BTreeSet::new(),
            BTreeSet::new(),
            None,
            15.0,
        );
        let a = Match {
            bookmaker: "mbet".into(),
            deep_link_verified: false,
            ..listing("mbet", "Alpha", "Bravo", "League")
        };
        let b = Match {
            bookmaker: "wwin".into(),
            deep_link_verified: false,
            ..listing("wwin", "Alpha", "Bravo", "League")
        };
        assert_eq!(gate.evaluate_pair(&a, &b).reasons, ["no_event_link"]);
    }

    #[test]
    fn group_empty_and_sport_corruption_return_early_evidence() {
        let gate = gate();
        let a = listing("a", "Alpha", "Bravo", "League");
        let empty = MatchGroup {
            canonical_home: String::new(),
            canonical_away: String::new(),
            sport: FOOTBALL.into(),
            league: String::new(),
            kickoff: None,
            matches: Vec::new(),
            status: SUGGESTED.into(),
            evidence: Vec::new(),
        };
        let result = gate.evaluate(&a, &empty);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["team_unresolved"]);
        assert!(result.evidence.is_empty());

        let mut group = group_of(&a);
        group.sport = "basketball".into();
        let result = gate.evaluate(&a, &group);
        assert_eq!(result.reasons, ["sport_mismatch"]);
        assert_eq!(result.evidence.len(), 1);
        group.sport = FOOTBALL.into();
        group.matches.push(Match {
            sport: TENNIS.into(),
            ..a.clone()
        });
        assert_eq!(gate.evaluate(&a, &group).reasons, ["sport_mismatch"]);
    }

    #[test]
    fn group_checks_every_provider_id_including_when_anchor_has_none() {
        let gate = gate();
        let anchor = listing("a", "Alpha", "Bravo", "League");
        let other = Match {
            betradar_id: "111".into(),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        let candidate = Match {
            betradar_id: "222".into(),
            ..listing("c", "Alpha", "Bravo", "League")
        };
        let mut group = group_of(&anchor);
        group.matches.push(other.clone());
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["betradar_mismatch"]);
        assert_eq!(result.evidence.len(), 1);
        assert_eq!(
            item(&result, "betradar_identity").reason,
            "betradar_mismatch"
        );

        let second = Match {
            betradar_id: "222".into(),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        let mut corrupted = group_of(&anchor);
        corrupted.matches.push(other.clone());
        corrupted.matches.push(second);
        assert_eq!(
            gate.evaluate(&candidate, &corrupted).reasons,
            ["betradar_mismatch"]
        );
    }

    #[test]
    fn group_canonical_fuzzy_name_still_requires_allowlist() {
        let gate = gate();
        let a = listing("a", "Sarajevo", "Thun", "Liga Evrope");
        let b = listing("b", "Sarajevo", "Thun", "Liga Evrope");
        let mut group = group_of(&a);
        group.canonical_home = "Sarjevo".into();
        let result = gate.evaluate(&b, &group);
        assert_eq!(result.status, SUGGESTED);
        assert_eq!(result.reasons, ["team_unresolved"]);
        let allowed = gate_with(&["sarjevo|sarajevo"], &[], None).evaluate(&b, &group);
        assert_eq!(allowed.status, VERIFIED, "{allowed:?}");
        assert!(!allowed.is_swapped);
    }

    #[test]
    fn group_orientation_uses_the_canonical_frame_not_the_anchor_swap() {
        let gate = gate();
        let a = listing("a", "Alpha", "Bravo", "League");
        let b = listing("b", "Bravo", "Alpha", "League");
        let mut group = group_of(&a);
        group.canonical_home = a.away_team_normalized.clone();
        group.canonical_away = a.home_team_normalized.clone();
        assert!(gate.evaluate_pair(&b, &a).is_swapped);
        let result = gate.evaluate(&b, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(!result.is_swapped);
    }

    #[test]
    fn a_group_member_can_prove_what_the_anchor_cannot() {
        let gate = gate();
        let anchor = listing("betole", "Liefering", "A. Salzburg", "Austria, 2. Liga");
        let peer = listing(
            "mdshop",
            "Liefering",
            "Austria Salzburg",
            "Austrian 2. Liga",
        );
        let candidate = listing(
            "maxbet",
            "FC Liefering",
            "SV Austria Salzburg",
            "Austrian 2. Liga",
        );
        let mut anchor = anchor;
        let mut peer = peer;
        let mut candidate = candidate;
        anchor.league_normalized = "austria, 2. liga".into();
        anchor.away_team_normalized = "a salzburg".into();
        peer.league_normalized = "austrian_2_liga".into();
        candidate.league_normalized = "austrian_2_liga".into();
        candidate.home_team_normalized = "liefering".into();
        candidate.away_team_normalized = "austria salzburg".into();
        let mut group = group_of(&anchor);
        group.canonical_away = "austria salzburg".into();
        group.league = "austrian_2_liga".into();
        group.matches.push(peer);
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
    }

    #[test]
    fn unsupported_group_canonical_fields_remain_authoritative_and_block() {
        let gate = gate();
        let a = listing("a", "Alpha", "Bravo", "League");
        let b = listing("b", "Alpha", "Bravo", "League");
        let mut group = group_of(&a);
        group.canonical_home = "different_home".into();
        group.canonical_away = "different_away".into();
        assert_eq!(gate.evaluate(&b, &group).reasons, ["team_unresolved"]);

        let mut a = a;
        let mut b = b;
        a.league_normalized = "premier_liga_bih".into();
        b.league_normalized = "premier_league".into();
        let mut group = group_of(&a);
        group.league = "serie_a".into();
        let result = gate.evaluate(&b, &group);
        assert_eq!(result.status, REJECTED);
        assert!(result.reasons.contains(&"league_mismatch".to_owned()));
    }

    #[test]
    fn group_canonical_league_may_be_supported_by_any_member() {
        let gate = gate_with(&["rb leipzig|leipzig"], &[], None);
        let mut anchor = listing("betole", "RB Leipzig", "Augsburg", "Germany, Bundesliga");
        let mut peer = listing("mdshop", "RB Leipzig", "Augsburg", "Bundesliga");
        let mut candidate = listing("premier_kladionica", "Leipzig", "Augsburg", "Bundesliga");
        anchor.home_team_normalized = "rb_leipzig".into();
        peer.home_team_normalized = "rb_leipzig".into();
        candidate.home_team_normalized = "rb_leipzig".into();
        anchor.league_normalized = "germany, bundesliga".into();
        peer.league_normalized = "bundesliga".into();
        candidate.league_normalized = "bundesliga".into();
        let mut group = group_of(&anchor);
        group.league = "bundesliga".into();
        group.matches.push(peer);
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(
            item(&result, "league_identity").reason,
            "group_canonical_league"
        );
        assert_eq!(
            item(&result, "team_identity").reason,
            "group_canonical_teams"
        );
    }

    #[test]
    fn group_kickoff_uses_football_canonical_and_nonfootball_member_clocks() {
        let gate = gate();
        let mut anchor = listing("a", "Alpha", "Bravo", "League");
        let mut peer = Match {
            kickoff: Some(at(10 * 60)),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        let mut candidate = Match {
            kickoff: Some(at(20 * 60)),
            ..listing("c", "Alpha", "Bravo", "League")
        };
        let mut group = group_of(&anchor);
        group.matches.push(peer.clone());
        assert_eq!(
            gate.group_kickoff_reason(&candidate, &group),
            Some("kickoff_delta")
        );
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, SUGGESTED);
        assert_eq!(result.reasons, ["kickoff_delta"]);

        for match_row in [&mut anchor, &mut peer, &mut candidate] {
            match_row.sport = "basketball".into();
        }
        group.sport = "basketball".into();
        assert_eq!(gate.group_kickoff_reason(&candidate, &group), None);
        group.kickoff = Some(at(60 * 60));
        assert_eq!(gate.group_kickoff_reason(&candidate, &group), None);
        group.matches.clear();
        assert_eq!(
            gate.group_kickoff_reason(&candidate, &group),
            Some("kickoff_delta")
        );
    }

    #[test]
    fn missing_group_kickoff_and_shared_provider_rules_are_preserved() {
        let gate = gate();
        let anchor = listing("a", "Alpha", "Bravo", "League");
        let candidate = Match {
            kickoff: None,
            ..listing("b", "Alpha", "Bravo", "League")
        };
        let group = group_of(&anchor);
        assert_eq!(
            gate.group_kickoff_reason(&candidate, &group),
            Some("kickoff_missing")
        );
        let mut no_time_group = group;
        no_time_group.kickoff = None;
        assert_eq!(gate.group_kickoff_reason(&candidate, &no_time_group), None);

        let anchor = Match {
            betradar_id: "111".into(),
            ..anchor
        };
        let candidate = Match {
            betradar_id: "111".into(),
            kickoff: Some(at(60 * 60)),
            ..listing("b", "Alpha", "Bravo", "League")
        };
        let mut group = group_of(&anchor);
        group.kickoff = Some(at(3 * 60 * 60));
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
    }

    #[test]
    fn approved_pool_bridges_one_division_only_on_an_exact_fixture() {
        let gate = gate();
        let mut pooled = listing("mdshop", "Denmark", "Norway", "Liga Nacija");
        let mut division = listing("mbet", "Denmark", "Norway", "Liga Nacija A");
        pooled.league_normalized.clear();
        division.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut pooled));
        gate.normalize(std::slice::from_mut(&mut division));
        assert_eq!(pooled.league_normalized, "nations_league");
        assert_eq!(division.league_normalized, "nations_league_a");
        assert_eq!(
            gate.pooled_partners("nations_league"),
            BTreeSet::from([
                "nations_league_a".into(),
                "nations_league_b".into(),
                "nations_league_c".into(),
                "nations_league_d".into()
            ])
        );
        assert_eq!(
            gate.pooled_partners("nations_league_a"),
            BTreeSet::from(["nations_league".into()])
        );
        assert!(gate.pooled_pair("nations_league", "nations_league_a"));
        assert!(!gate.pooled_pair("nations_league_a", "nations_league_b"));
        let mut five = division.clone();
        five.kickoff = Some(at(5 * 60));
        let result = gate.evaluate_pair(&pooled, &five);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(
            item(&result, "league_identity").reason,
            LEAGUE_POOLED_DIVISION_EXACT
        );
        let reverse = gate.evaluate_pair(&five, &pooled);
        assert_eq!(reverse.status, VERIFIED);
        assert_eq!(
            item(&reverse, "league_identity").reason,
            LEAGUE_POOLED_DIVISION_EXACT
        );

        let swapped = listing("mbet", "Norway", "Denmark", "Liga Nacija A");
        let mut swapped = swapped;
        swapped.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut swapped));
        let result = gate.evaluate_pair(&pooled, &swapped);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(result.is_swapped);
    }

    #[test]
    fn pooled_bridge_rejects_other_opponents_spelling_kickoff_and_category() {
        let gate = gate();
        let mut pooled = listing("mdshop", "Denmark", "Norway", "Liga Nacija");
        gate.normalize(std::slice::from_mut(&mut pooled));
        let cases = [
            listing("mbet", "Denmark", "Sweden", "Liga Nacija A"),
            listing("mbet", "Danska", "Norway", "Liga Nacija A"),
            Match {
                kickoff: Some(at(3 * 60 * 60)),
                ..listing("mbet", "Denmark", "Norway", "Liga Nacija A")
            },
            Match {
                category_tags: vec!["U21".into()],
                ..listing("mbet", "Denmark", "Norway", "Liga Nacija A")
            },
        ];
        for mut other in cases {
            other.league_normalized.clear();
            gate.normalize(std::slice::from_mut(&mut other));
            let result = gate.evaluate_pair(&pooled, &other);
            assert_ne!(result.status, VERIFIED, "{other:?}");
            assert!(
                result.reasons.contains(&"league_mismatch".to_owned()),
                "{result:?}"
            );
        }
    }

    #[test]
    fn two_divisions_never_match_and_a_second_division_cannot_join_through_pool() {
        let gate = gate();
        let pooled = listing("mdshop", "Denmark", "Norway", "Liga Nacija");
        let a = listing("mbet", "Denmark", "Norway", "Liga Nacija A");
        let b = listing(
            "mozzartbet",
            "Denmark",
            "Norway",
            "Liga Nacija Liga B - Grupa 2",
        );
        let same = listing("wwin", "Denmark", "Norway", "Liga Nacija A");
        let mut pooled = pooled;
        let mut a = a;
        let mut b = b;
        let mut same = same;
        pooled.league_normalized.clear();
        a.league_normalized.clear();
        b.league_normalized.clear();
        same.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut pooled));
        gate.normalize(std::slice::from_mut(&mut a));
        gate.normalize(std::slice::from_mut(&mut b));
        gate.normalize(std::slice::from_mut(&mut same));
        assert_eq!(gate.evaluate_pair(&a, &b).status, REJECTED);
        let mut group = group_of(&pooled);
        group.matches.push(a);
        let result = gate.evaluate(&b, &group);
        assert_eq!(result.status, REJECTED);
        assert!(result.reasons.contains(&"league_mismatch".to_owned()));
        assert_eq!(gate.evaluate(&same, &group).status, VERIFIED);
    }

    #[test]
    fn malformed_and_unapproved_pool_declarations_contribute_nothing() {
        let mut custom = config().clone();
        let mut mappings = custom.file("config/league_mappings.json").unwrap().clone();
        let object = mappings.as_object_mut().unwrap();
        object.insert("nations_league".into(), json!(["Liga Nacija"]));
        object.insert("nations_league_a".into(), json!(["Liga Nacija A"]));
        object.insert("custom_pool".into(), json!(["Custom Pool"]));
        object.insert("custom_division".into(), json!(["Custom Division"]));
        object.insert(
            "_pooled_divisions".into(),
            json!({
                "nations_league": ["nations_league_a", "unknown", 4, "nations_league"],
                "custom_pool": ["custom_division"],
                "broken": "not-an-array"
            }),
        );
        custom
            .files
            .insert("config/league_mappings.json".into(), mappings);
        let gate = CertaintyGate::new(&custom, BTreeSet::new(), BTreeSet::new(), None, 15.0);
        assert_eq!(
            gate.pooled_partners("nations_league"),
            BTreeSet::from(["nations_league_a".into()])
        );
        assert!(gate.pooled_partners("custom_pool").is_empty());
        assert!(gate.pooled_partners("custom_division").is_empty());
    }

    #[test]
    fn nonfootball_league_containment_keeps_numbers_and_sport_boundaries() {
        let gate = gate();
        assert!(gate.league_ok("nba", "sad nba", "basketball"));
        assert!(!gate.league_ok("nba", "wnba", "basketball"));
        assert!(!gate.league_ok("aba liga", "aba liga 2", "basketball"));
        assert!(!gate.league_ok("nba", "sad nba", FOOTBALL));
        assert!(!gate.league_ok("", "nba", "basketball"));
    }

    #[test]
    fn nonfootball_team_proof_can_settle_a_differently_named_league() {
        let gate = gate();
        let a = Match {
            sport: "basketball".into(),
            league_normalized: "1 liga".into(),
            ..listing("a", "Liepaja", "Keila Coolbet", "1. LIGA")
        };
        let b = Match {
            sport: "basketball".into(),
            league_normalized: "latvia estonian league".into(),
            home_team_normalized: "liepaja".into(),
            away_team_normalized: "keila".into(),
            ..listing("b", "BK Liepaja", "Keila", "LATVIA-ESTONIAN LEAGUE")
        };
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert_eq!(
            item(&result, "league_identity").reason,
            LEAGUE_UNMAPPED_TEAMS_EXACT
        );
        let unproven = Match {
            home_team: "Ventspils".into(),
            home_team_normalized: "ventspils".into(),
            ..b
        };
        let result = gate.evaluate_pair(&a, &unproven);
        assert_ne!(result.status, VERIFIED);
        assert!(result.reasons.contains(&"team_unresolved".to_owned()));
        assert!(result.reasons.contains(&"league_mismatch".to_owned()));
    }

    #[test]
    fn market_settlement_identity_is_not_weakened_or_rewritten_by_the_gate() {
        let gate = gate();
        let mut a = listing("a", "Alpha", "Bravo", "League");
        let mut b = listing("b", "Alpha", "Bravo", "League");
        a.markets.push(Market {
            market_type: "moneyline".into(),
            odds: vec![OddsValue {
                label: "1".into(),
                value: 2.0,
                source_updated_at: None,
                stale_price: false,
                stale_reason: String::new(),
            }],
            source_id: String::new(),
            source_context: BTreeMap::new(),
            outcome_ids: BTreeMap::new(),
            settlement: sports::settlement_for("basketball", "moneyline").into(),
            period: "full_time".into(),
            source_updated_at: None,
            stale_price: false,
            stale_reason: String::new(),
        });
        b.markets.push(Market {
            settlement: "regulation".into(),
            ..a.markets[0].clone()
        });
        let before = (a.markets.clone(), b.markets.clone());
        assert_ne!(
            sports::settlement_for("basketball", "moneyline"),
            sports::settlement_for("basketball", "handicap")
        );
        assert_eq!(
            config()
                .capabilities
                .settlement_for("basketball", "moneyline"),
            "full_time_incl_ot"
        );
        assert_eq!(
            config()
                .capabilities
                .settlement_for("basketball", "handicap"),
            "regulation"
        );
        gate.evaluate_pair(&a, &b);
        assert_eq!((a.markets, b.markets), before);
    }

    #[test]
    fn canonical_allowlist_forms_are_consulted_and_recorded() {
        let gate = gate_with(&["alpha_u|alpha"], &[], None);
        let a = listing("a", "Alpha United", "Bravo", "League");
        let b = listing("b", "Alpha", "Bravo", "League");
        let mut a = a;
        let mut b = b;
        a.home_team_normalized = "alpha_u".into();
        b.home_team_normalized = "alpha".into();
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        let team = item(&result, "team_identity");
        assert_eq!(team.source, "allowlist");
        assert_eq!(team.allowlist_entries, ["alpha_u|alpha"]);
    }

    #[test]
    fn swapped_ledger_evidence_records_both_slot_keys() {
        let mut ledger = MappingLedger::new("unused");
        accept_alias(&mut ledger, "Alpha", "Delta");
        accept_alias(&mut ledger, "Bravo", "Charlie");
        let gate = gate_with(&[], &[], Some(Arc::new(ledger)));
        let a = listing("a", "Alpha", "Bravo", "League");
        let b = listing("b", "Charlie", "Delta", "League");
        let result = gate.evaluate_pair(&a, &b);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(result.is_swapped);
        let team = item(&result, "team_identity");
        assert_eq!(team.source, "ledger");
        assert_eq!(team.reason, "swapped");
        assert_eq!(
            team.evidence_keys,
            [
                team_alias_key("Alpha", "Delta"),
                team_alias_key("Bravo", "Charlie")
            ]
        );
    }

    #[test]
    fn another_group_member_can_resolve_a_shared_id_orientation() {
        let gate = gate();
        let anchor = Match {
            betradar_id: "111".into(),
            ..listing("a", "Aa", "Bb", "League")
        };
        let peer = Match {
            betradar_id: "111".into(),
            ..listing("b", "Cc", "Dd", "League")
        };
        let candidate = Match {
            betradar_id: "111".into(),
            ..listing("c", "Cc", "Dd", "League")
        };
        let pair = gate.evaluate_pair(&candidate, &anchor);
        assert_eq!(pair.reasons, ["orientation_unresolved"]);
        let mut group = group_of(&anchor);
        group.canonical_home = "cc".into();
        group.canonical_away = "dd".into();
        group.matches.push(peer);
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(!result
            .reasons
            .contains(&"orientation_unresolved".to_owned()));
        assert_eq!(
            item(&result, "team_identity").reason,
            "group_canonical_teams"
        );
    }

    #[test]
    fn nonfootball_group_teams_can_clear_an_anchor_league_mismatch() {
        let gate = gate();
        let anchor = Match {
            sport: "basketball".into(),
            league_normalized: "first competition".into(),
            ..listing("a", "Alpha", "Bravo", "First")
        };
        let peer = Match {
            sport: "basketball".into(),
            league_normalized: "first competition".into(),
            ..listing("peer", "Gamma", "Delta", "First")
        };
        let candidate = Match {
            sport: "basketball".into(),
            league_normalized: "second competition".into(),
            ..listing("b", "Gamma", "Delta", "Second")
        };
        let pair = gate.evaluate_pair(&candidate, &anchor);
        assert!(pair.reasons.contains(&"league_mismatch".to_owned()));
        let mut group = group_of(&anchor);
        group.canonical_home = "gamma".into();
        group.canonical_away = "delta".into();
        group.matches.push(peer);
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
        assert!(!result.reasons.contains(&"league_mismatch".to_owned()));
        assert_eq!(
            item(&result, "league_identity").reason,
            "group_canonical_teams"
        );
    }

    #[test]
    fn group_appends_a_real_league_reject_after_soft_link_reasons() {
        let temp = tempfile::tempdir().unwrap();
        let gate = synthetic_gate(
            temp.path(),
            json!({"admiralbet": {"supports_event_id": true}}),
        );
        let mut anchor = listing("mdshop", "Alpha", "Bravo", "BiH - Premier Liga");
        let mut candidate = Match {
            bookmaker: "admiralbet".into(),
            url: "https://example.test/unproven".into(),
            deep_link_verified: false,
            ..listing("admiralbet", "Alpha", "Bravo", "Premijer Liga BiH")
        };
        anchor.league_normalized.clear();
        candidate.league_normalized.clear();
        gate.normalize(std::slice::from_mut(&mut anchor));
        gate.normalize(std::slice::from_mut(&mut candidate));
        let mut group = group_of(&anchor);
        group.league = "serie_a".into();
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, REJECTED);
        assert_eq!(result.reasons, ["link_unverified", "league_mismatch"]);
    }

    #[test]
    fn group_evaluation_accepts_declared_no_link_books() {
        let gate = gate();
        let anchor = Match {
            bookmaker: "mbet".into(),
            deep_link_verified: false,
            ..listing("mbet", "Alpha", "Bravo", "League")
        };
        for bookmaker in ["mbet", "wwin", "sportplus", "betole"] {
            let candidate = Match {
                bookmaker: bookmaker.into(),
                deep_link_verified: false,
                ..listing(bookmaker, "Alpha", "Bravo", "League")
            };
            let result = gate.evaluate(&candidate, &group_of(&anchor));
            assert_eq!(result.status, VERIFIED, "{bookmaker}: {result:?}");
            assert!(result.reasons.is_empty());
            assert!(result
                .evidence
                .iter()
                .filter(|item| item.rule == "link_evidence")
                .all(|item| { item.reason == "no_event_link" && item.confidence == 1.0 }));
        }
    }

    #[test]
    fn nonfootball_anchor_uses_league_and_category_tie_breakers() {
        let gate = gate();
        let first = Match {
            sport: "basketball".into(),
            league_normalized: "first".into(),
            category_tags: vec!["Women".into()],
            ..listing("a", "Alpha", "Bravo", "First")
        };
        let second = Match {
            sport: "basketball".into(),
            league_normalized: "second".into(),
            ..listing("b", "Alpha", "Bravo", "Second")
        };
        let candidate = Match {
            sport: "basketball".into(),
            league_normalized: "second".into(),
            ..listing("c", "Alpha", "Bravo", "Second")
        };
        let mut group = group_of(&first);
        group.league = "second".into();
        group.matches.push(second);
        let result = gate.evaluate(&candidate, &group);
        assert_eq!(result.status, VERIFIED, "{result:?}");
    }

    #[test]
    fn a_refused_group_orientation_clears_a_pair_swap_flag() {
        let gate = gate();
        let anchor = listing("a", "Alpha", "Bravo", "League");
        let candidate = listing("b", "Bravo", "Alpha", "League");
        let mut group = group_of(&anchor);
        group.canonical_home = "unsupported".into();
        group.canonical_away = "unsupported_away".into();
        let result = gate.evaluate(&candidate, &group);
        assert_ne!(result.status, VERIFIED);
        assert!(!result.is_swapped);
        assert!(result.reasons.contains(&"team_unresolved".to_owned()));
    }
}
