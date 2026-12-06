//! One view over a decoded JSON value, with the decoder's exactness rules.

use sonic_rs::{JsonContainerTrait, JsonType, JsonValueTrait};

pub use sonic_rs::{Array, Object, Value};

/// A decoded value as the Python path would see it after `json.loads`.
pub enum Kind<'a> {
    Null,
    Bool(bool),
    Int(i64),
    UInt(u64),
    Float(f64),
    Str(&'a str),
    Arr(&'a Array),
    Obj(&'a Object),
}

pub fn kind(v: &Value) -> Kind<'_> {
    match v.get_type() {
        JsonType::Null => Kind::Null,
        JsonType::Boolean => Kind::Bool(v.as_bool().unwrap_or(false)),
        JsonType::Number => {
            if let Some(i) = v.as_i64() {
                Kind::Int(i)
            } else if let Some(u) = v.as_u64() {
                Kind::UInt(u)
            } else {
                Kind::Float(v.as_f64().unwrap_or(f64::NAN))
            }
        }
        JsonType::String => Kind::Str(v.as_str().unwrap_or("")),
        JsonType::Object => Kind::Obj(v.as_object().expect("object")),
        JsonType::Array => Kind::Arr(v.as_array().expect("array")),
    }
}

pub fn get<'a>(v: &'a Value, key: &str) -> Option<&'a Value> {
    v.as_object().and_then(|o| o.get(&key))
}

pub fn obj(v: &Value) -> Option<&Object> {
    v.as_object()
}

pub fn arr(v: &Value) -> Option<&Array> {
    v.as_array()
}

/// Whether the decoded value is exactly what `json.loads` makes of the body.
///
/// Declined (the caller then uses Python):
/// * an object with a repeated key (Python keeps one entry; the tree keeps both);
/// * a float of zero (the decoder drops the sign of `-0.0` and reads the
///   integer literal `-0` as a float);
/// * an integral float of 2^63 or more (an integer literal too wide for 64
///   bits arrives as a float, where Python keeps an exact `int`);
/// * a NaN (never produced by valid JSON; kept for safety).
pub fn exact(v: &Value) -> bool {
    match kind(v) {
        Kind::Float(f) => f != 0.0 && !f.is_nan() && !(f.fract() == 0.0 && f.abs() >= 9.2e18),
        Kind::Arr(items) => items.iter().all(exact),
        Kind::Obj(map) => unique_keys(map) && map.iter().all(|(_, item)| exact(item)),
        _ => true,
    }
}

fn unique_keys(map: &Object) -> bool {
    let n = map.len();
    if n < 2 {
        return true;
    }
    if n <= 16 {
        let keys: Vec<&str> = map.iter().map(|(k, _)| k).collect();
        return (1..n).all(|i| !keys[..i].contains(&keys[i]));
    }
    let mut seen = std::collections::HashSet::with_capacity(n);
    map.iter().all(|(k, _)| seen.insert(k))
}
