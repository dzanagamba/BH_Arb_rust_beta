//! Port of `engine.structural_drift._structure`, `_entries` and `_informative`.
//!
//! The Python module stays the owner of the baselines and the alarm; this only
//! computes the same `path:type` set from a decoded payload, so the drift
//! check no longer walks a multi-megabyte response in Python.
//!
//! Parity rule: the port is exact for ASCII object keys (Python's
//! `str.isdigit` and `len` agree with byte checks there). A payload with any
//! non-ASCII key returns `None` and the caller uses the Python path.

use crate::json::{kind, Kind, Value};
use std::collections::{BTreeSet, HashMap, HashSet};

const MAX_DEPTH: usize = 6;
const MAX_KEYS: usize = 60;
const MAX_ARRAY_ITEMS: usize = 50;
const MAX_PREFIX: usize = 200;

/// Type names as bits, in the order `sorted()` puts the names.
const TYPES: [(&str, u8); 6] = [
    ("array", 1 << 0),
    ("boolean", 1 << 1),
    ("null", 1 << 2),
    ("number", 1 << 3),
    ("object", 1 << 4),
    ("string", 1 << 5),
];
const NULL: u8 = 1 << 2;

/// Path name -> union of JSON type bits (Python's `dict[str, set[str]]`).
type Required = HashMap<String, u8>;

pub struct Shape {
    pub informative: bool,
    pub points: Vec<String>,
    pub optional: Vec<String>,
}

fn type_bit(value: &Value) -> u8 {
    match kind(value) {
        Kind::Arr(_) => 1 << 0,
        Kind::Bool(_) => 1 << 1,
        Kind::Null => 1 << 2,
        Kind::Int(_) | Kind::UInt(_) | Kind::Float(_) => 1 << 3,
        Kind::Obj(_) => 1 << 4,
        Kind::Str(_) => 1 << 5,
    }
}

fn is_container(value: &Value) -> bool {
    matches!(kind(value), Kind::Arr(_) | Kind::Obj(_))
}

fn add(required: &mut Required, name: &str, bits: u8) {
    if let Some(mask) = required.get_mut(name) {
        *mask |= bits;
    } else {
        required.insert(name.to_owned(), bits);
    }
}

/// `_informative`: whether the payload carries a shape worth comparing.
pub fn informative(payload: &Value) -> bool {
    match kind(payload) {
        Kind::Arr(items) => !items.is_empty(),
        Kind::Obj(map) => {
            let mut lists = map
                .iter()
                .filter_map(|(_, v)| match kind(v) {
                    Kind::Arr(list) => Some(list),
                    _ => None,
                })
                .peekable();
            if lists.peek().is_some() {
                return lists.any(|list| !list.is_empty());
            }
            map.iter()
                .any(|(_, v)| matches!(kind(v), Kind::Obj(inner) if !inner.is_empty()))
        }
        _ => false,
    }
}

/// Whether every object key in the payload is ASCII (the exact-parity domain).
pub fn ascii_keys(value: &Value) -> bool {
    match kind(value) {
        Kind::Obj(map) => map
            .iter()
            .all(|(key, item)| key.is_ascii() && ascii_keys(item)),
        Kind::Arr(items) => items.iter().all(ascii_keys),
        _ => true,
    }
}

fn is_digit_key(text: &str) -> bool {
    !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit())
}

/// `_collect`, with `path` as the prefix buffer (restored before returning).
fn collect(
    value: &Value,
    path: &mut String,
    depth: usize,
    required: &mut Required,
    optional: &mut HashSet<String>,
) {
    if depth > MAX_DEPTH || path.len() > MAX_PREFIX {
        return;
    }
    let base = path.len();
    match kind(value) {
        Kind::Obj(map) => {
            let mut entries: Vec<(&str, &Value)> = map.iter().collect();
            if entries.len() > MAX_KEYS {
                entries.sort_by(|a, b| a.0.cmp(b.0));
                entries.truncate(MAX_KEYS);
            }
            for (raw_key, item) in entries {
                let key = if is_digit_key(raw_key) {
                    "<id>"
                } else {
                    raw_key
                };
                if base > 0 {
                    path.push('.');
                }
                path.push_str(key);
                add(required, path, type_bit(item));
                if is_container(item) {
                    collect(item, path, depth + 1, required, optional);
                }
                path.truncate(base);
            }
        }
        Kind::Arr(items) => {
            path.push_str("[]");
            add(required, path, 1 << 0);
            let mut shapes: Vec<Required> = Vec::new();
            for item in items.iter().take(MAX_ARRAY_ITEMS) {
                let mut item_required = Required::new();
                collect(item, path, depth + 1, &mut item_required, optional);
                shapes.push(item_required);
            }
            path.truncate(base);
            if shapes.is_empty() {
                return;
            }
            // How many items carry each path, and the union of their types.
            let mut seen: HashMap<&str, (usize, u8)> = HashMap::new();
            for shape in &shapes {
                for (name, bits) in shape {
                    let entry = seen.entry(name.as_str()).or_insert((0, 0));
                    entry.0 += 1;
                    entry.1 |= *bits;
                }
            }
            let all = shapes.len();
            for (name, (count, bits)) in seen {
                if count == all {
                    add(required, name, bits);
                } else if !optional.contains(name) {
                    optional.insert(name.to_owned());
                }
            }
        }
        _ => {}
    }
}

/// `_structure` + `_entries`, sorted; `None` outside the exact-parity domain.
pub fn shape(payload: &Value) -> Option<Shape> {
    if !ascii_keys(payload) {
        return None;
    }
    let informative = informative(payload);
    if !informative {
        return Some(Shape {
            informative,
            points: Vec::new(),
            optional: Vec::new(),
        });
    }
    let mut required = Required::new();
    let mut optional = HashSet::new();
    let mut path = String::new();
    collect(payload, &mut path, 0, &mut required, &mut optional);
    let mut points = BTreeSet::new();
    for (name, bits) in &required {
        // `_normalise_types`: drop null when a real type is also present.
        let bits = if *bits & !NULL != 0 {
            *bits & !NULL
        } else {
            *bits
        };
        for (type_name, bit) in TYPES {
            if bits & bit != 0 {
                points.insert(format!("{name}:{type_name}"));
            }
        }
    }
    let mut optional: Vec<String> = optional.into_iter().collect();
    optional.sort();
    Some(Shape {
        informative,
        points: points.into_iter().collect(),
        optional,
    })
}
