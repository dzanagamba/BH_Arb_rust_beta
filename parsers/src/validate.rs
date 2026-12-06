//! Accept-side ports of the strict pydantic wire schemas in
//! `scrapers/wire_schemas.py` (`strict=True`, `extra="allow"`).
//!
//! Each check answers one question: would the Python validator accept this
//! payload? `true` only when it certainly would. Anything the port does not
//! model exactly (a rejected payload included) answers `false`, and the caller
//! runs the Python validator, which then produces the real error. So a gap in
//! this file can cost speed, never a different verdict.

use crate::json::{arr, get, kind, obj, Kind, Object, Value};

/// The field names each Python model declares (`Model.model_fields`), used for
/// unknown-key counting. A Python test pins these against the real models.
pub const MBET_RESPONSE_FIELDS: &[&str] = &["events"];
pub const MBET_ODD_FIELDS: &[&str] = &[
    "value",
    "market_key",
    "oddtype_key",
    "market_status",
    "oddtype_status",
];
pub const MOZZART_BA_LIST_FIELDS: &[&str] = &["total", "matches"];
pub const MOZZART_BA_MATCH_FIELDS: &[&str] = &[
    "id",
    "startTime",
    "matchNumber",
    "oddsCount",
    "countKodds",
    "competition_name_bs",
    "mainMatch",
    "specialType",
    "participants",
    "competition",
    "gameCounts",
];
pub const MOZZART_BA_PARTICIPANT_FIELDS: &[&str] = &["id", "name", "shortName", "description"];
pub const MOZZART_BA_COMPETITION_FIELDS: &[&str] = &[
    "id",
    "name",
    "shortName",
    "priority",
    "priorityByGroupation",
    "sport",
    "country",
];
pub const MOZZART_BA_ODD_FIELDS: &[&str] = &[
    "value",
    "winStatus",
    "specialOddValue",
    "id",
    "matchId",
    "subGame",
];
pub const MOZZART_BA_ROW_FIELDS: &[&str] = &["id", "gameCounts", "kodds"];

/// Strict `int`: an integer literal (never a bool, never `1.0`).
fn strict_int(v: &Value) -> bool {
    matches!(kind(v), Kind::Int(_) | Kind::UInt(_))
}

/// Strict `float`: any number, never a bool or a string.
fn strict_float(v: &Value) -> bool {
    matches!(kind(v), Kind::Int(_) | Kind::UInt(_) | Kind::Float(_))
}

fn is_str(v: &Value) -> bool {
    matches!(kind(v), Kind::Str(_))
}

fn is_object(v: &Value) -> bool {
    matches!(kind(v), Kind::Obj(_))
}

fn is_null(v: &Value) -> bool {
    matches!(kind(v), Kind::Null)
}

fn optional(v: Option<&Value>, check: fn(&Value) -> bool) -> bool {
    match v {
        None => true,
        Some(value) => is_null(value) || check(value),
    }
}

fn required_nullable(v: Option<&Value>, check: fn(&Value) -> bool) -> bool {
    match v {
        None => false,
        Some(value) => is_null(value) || check(value),
    }
}

fn field<'a>(o: &'a Object, key: &str) -> Option<&'a Value> {
    o.get(&key)
}

fn int_or_str(v: &Value) -> bool {
    strict_int(v) || is_str(v)
}

fn str_int_float(v: &Value) -> bool {
    is_str(v) || strict_float(v)
}

// ---- MBet ----------------------------------------------------------------

/// `MbetOdd | float | None` for one odds-map entry, strict.
fn mbet_odd(entry: &Value) -> bool {
    match kind(entry) {
        Kind::Null | Kind::Int(_) | Kind::UInt(_) | Kind::Float(_) => true,
        Kind::Obj(map) => {
            required_nullable(field(map, "value"), strict_float)
                && required_nullable(field(map, "market_key"), is_str)
                && required_nullable(field(map, "oddtype_key"), is_str)
                && required_nullable(field(map, "market_status"), is_str)
                && required_nullable(field(map, "oddtype_status"), strict_int)
        }
        _ => false,
    }
}

/// `validate_mbet_response`: the envelope plus every event's odds map.
pub fn mbet_response(payload: &Value) -> bool {
    let Some(events) = get(payload, "events").and_then(arr) else {
        return false;
    };
    for event in events.iter() {
        let Some(event) = obj(event) else {
            return false;
        };
        if let Some(odds) = field(event, "odds").and_then(obj) {
            if !odds.iter().all(|(_, entry)| mbet_odd(entry)) {
                return false;
            }
        }
    }
    true
}

// ---- Mozzart.ba ------------------------------------------------------------

fn mozzart_participant(v: &Value) -> bool {
    let Some(p) = obj(v) else { return false };
    optional(field(p, "id"), strict_int)
        && optional(field(p, "name"), is_str)
        && optional(field(p, "shortName"), is_str)
        && optional(field(p, "description"), is_str)
}

fn mozzart_competition(v: &Value) -> bool {
    let Some(c) = obj(v) else { return false };
    optional(field(c, "id"), strict_int)
        && optional(field(c, "name"), is_str)
        && optional(field(c, "shortName"), is_str)
        && optional(field(c, "priority"), strict_int)
        && optional(field(c, "priorityByGroupation"), is_object)
        && optional(field(c, "sport"), is_object)
        && optional(field(c, "country"), is_object)
}

fn mozzart_match(m: &Object) -> bool {
    let participants_ok = match field(m, "participants") {
        None => true,
        Some(v) => arr(v).is_some_and(|items| items.iter().all(mozzart_participant)),
    };
    field(m, "id").is_some_and(strict_int)
        && optional(field(m, "startTime"), strict_int)
        && optional(field(m, "matchNumber"), int_or_str)
        && optional(field(m, "oddsCount"), strict_int)
        && optional(field(m, "countKodds"), strict_int)
        && optional(field(m, "competition_name_bs"), is_str)
        && optional(field(m, "mainMatch"), is_str)
        && optional(field(m, "specialType"), int_or_str)
        && participants_ok
        && optional(field(m, "competition"), mozzart_competition)
        && optional(field(m, "gameCounts"), is_object)
}

/// `validate_mozzart_ba_list`, including its `total >= 0` check.
pub fn mozzart_list(payload: &Value) -> bool {
    let total_ok = match get(payload, "total").map(kind) {
        Some(Kind::Int(t)) => t >= 0,
        Some(Kind::UInt(_)) => true,
        _ => false,
    };
    let Some(matches) = get(payload, "matches").and_then(arr) else {
        return false;
    };
    total_ok && matches.iter().all(|m| obj(m).is_some_and(mozzart_match))
}

fn mozzart_odd(v: &Value) -> bool {
    match kind(v) {
        Kind::Null => true,
        Kind::Obj(o) => {
            optional(field(o, "value"), str_int_float)
                && optional(field(o, "winStatus"), is_str)
                && optional(field(o, "specialOddValue"), str_int_float)
                && optional(field(o, "id"), strict_int)
                && optional(field(o, "matchId"), strict_int)
                && optional(field(o, "subGame"), is_object)
        }
        _ => false,
    }
}

/// `validate_mozzart_ba_odds`: a list of `MozzartBaOddsRow`.
pub fn mozzart_odds(payload: &Value) -> bool {
    let Some(rows) = arr(payload) else {
        return false;
    };
    rows.iter().all(|row| {
        let Some(r) = obj(row) else { return false };
        field(r, "id").is_some_and(strict_int)
            && optional(field(r, "gameCounts"), is_object)
            && field(r, "kodds")
                .and_then(obj)
                .is_some_and(|k| k.iter().all(|(_, odd)| mozzart_odd(odd)))
    })
}

// ---- Unknown keys ----------------------------------------------------------

/// `_count_unknown`: one `level.key` count per key outside `allowed`, in the
/// order Python's walk meets them.
pub fn count_unknown<'a>(
    value: &'a Value,
    allowed: &[&str],
    level: &'static str,
    counts: &mut Counts<'a>,
) {
    let Some(map) = obj(value) else { return };
    for (key, _) in map.iter() {
        if !allowed.contains(&key) {
            counts.add(level, key);
        }
    }
}

/// Unknown-key counts in first-seen order, formatted only once at the end.
#[derive(Default)]
pub struct Counts<'a> {
    order: Vec<(&'static str, &'a str, u64)>,
}

impl<'a> Counts<'a> {
    fn add(&mut self, level: &'static str, key: &'a str) {
        // Few distinct unknown keys per payload: a linear scan beats hashing.
        match self
            .order
            .iter_mut()
            .find(|(l, k, _)| *l == level && *k == key)
        {
            Some(entry) => entry.2 += 1,
            None => self.order.push((level, key, 1)),
        }
    }

    pub fn finish(self) -> Vec<(String, u64)> {
        self.order
            .into_iter()
            .map(|(level, key, count)| (format!("{level}.{key}"), count))
            .collect()
    }
}

pub fn mbet_unknown(payload: &Value) -> Vec<(String, u64)> {
    let mut counts = Counts::default();
    count_unknown(payload, MBET_RESPONSE_FIELDS, "root", &mut counts);
    if let Some(events) = get(payload, "events").and_then(arr) {
        for event in events.iter() {
            if let Some(odds) = get(event, "odds").and_then(obj) {
                for (_, entry) in odds.iter() {
                    count_unknown(entry, MBET_ODD_FIELDS, "odd", &mut counts);
                }
            }
        }
    }
    counts.finish()
}

pub fn mozzart_list_unknown(payload: &Value) -> Vec<(String, u64)> {
    let mut counts = Counts::default();
    count_unknown(payload, MOZZART_BA_LIST_FIELDS, "root", &mut counts);
    if let Some(matches) = get(payload, "matches").and_then(arr) {
        for m in matches.iter() {
            count_unknown(m, MOZZART_BA_MATCH_FIELDS, "match", &mut counts);
            if let Some(participants) = get(m, "participants").and_then(arr) {
                for p in participants.iter() {
                    count_unknown(p, MOZZART_BA_PARTICIPANT_FIELDS, "participant", &mut counts);
                }
            }
        }
    }
    counts.finish()
}

pub fn mozzart_odds_unknown(payload: &Value) -> Vec<(String, u64)> {
    let mut counts = Counts::default();
    if let Some(rows) = arr(payload) {
        for row in rows.iter() {
            count_unknown(row, MOZZART_BA_ROW_FIELDS, "oddsrow", &mut counts);
            if let Some(kodds) = get(row, "kodds").and_then(obj) {
                for (_, odd) in kodds.iter() {
                    count_unknown(odd, MOZZART_BA_ODD_FIELDS, "baodd", &mut counts);
                }
            }
        }
    }
    counts.finish()
}
