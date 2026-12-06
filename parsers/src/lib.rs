//! `bh_arb_parse`: native decode, wire-schema check and structural
//! fingerprint for the largest scraper responses.
//!
//! Python stays the authority. Each function takes a raw response body and
//! returns either the exact values the Python path would have produced, or
//! `None`, in which case the adapter runs its Python path unchanged (and that
//! path produces any error). The decode, the schema check and the fingerprint
//! run without the GIL; only building the Python objects holds it.

#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;

pub mod json;
pub mod structure;
pub mod validate;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList, PyString, PyTuple};

use json::{get, kind, Kind, Value};
use structure::Shape;

/// One decoded, validated response.
pub struct Decoded {
    pub payload: Value,
    pub shape: Shape,
    pub unknown: Vec<(String, u64)>,
}

/// Decode, check and fingerprint one body; `None` sends the caller to Python.
pub fn decode(
    body: &[u8],
    accept: fn(&Value) -> bool,
    unknown: fn(&Value) -> Vec<(String, u64)>,
) -> Option<Decoded> {
    // `json.loads(bytes)` also takes UTF-16/32 and a BOM; those fail here and
    // go to Python, as does anything that is not exactly UTF-8 JSON.
    let text = std::str::from_utf8(body).ok()?;
    let payload: Value = sonic_rs::from_str(text).ok()?;
    if !json::exact(&payload) || !accept(&payload) {
        return None;
    }
    let shape = structure::shape(&payload)?;
    let unknown = unknown(&payload);
    Some(Decoded {
        payload,
        shape,
        unknown,
    })
}

/// How much of a value to keep when it becomes a Python object.
#[derive(Clone, Copy)]
enum Keep {
    /// The whole value.
    All,
    /// An MBet event: everything, but each odds-map entry keeps only the keys
    /// the adapter reads.
    MbetEvent,
    /// An MBet `odds` map.
    MbetOdds,
    /// One MBet odds-map entry.
    MbetOddEntry,
}

/// The keys `scrapers/mbet.py` reads from an odds-map entry (`_get_active_value`
/// and the two inline readers beside it); a Python test pins this list.
pub const MBET_ENTRY_KEYS: &[&str] = &["value", "market_status", "oddtype_status"];

fn to_py<'py>(py: Python<'py>, value: &Value, keep: Keep) -> PyResult<Bound<'py, PyAny>> {
    Ok(match kind(value) {
        Kind::Null => py.None().into_bound(py),
        Kind::Bool(b) => b.into_pyobject(py)?.to_owned().into_any(),
        Kind::Int(i) => i.into_pyobject(py)?.into_any(),
        Kind::UInt(u) => u.into_pyobject(py)?.into_any(),
        Kind::Float(f) => PyFloat::new(py, f).into_any(),
        Kind::Str(s) => PyString::new(py, s).into_any(),
        Kind::Arr(items) => {
            let list = PyList::empty(py);
            for item in items.iter() {
                list.append(to_py(py, item, Keep::All)?)?;
            }
            list.into_any()
        }
        Kind::Obj(map) => {
            let dict = PyDict::new(py);
            for (key, item) in map.iter() {
                let child = match keep {
                    Keep::All => Keep::All,
                    Keep::MbetEvent if key == "odds" => Keep::MbetOdds,
                    Keep::MbetEvent => Keep::All,
                    Keep::MbetOdds => Keep::MbetOddEntry,
                    Keep::MbetOddEntry => {
                        if !MBET_ENTRY_KEYS.contains(&key) {
                            continue;
                        }
                        Keep::All
                    }
                };
                dict.set_item(PyString::new(py, key), to_py(py, item, child)?)?;
            }
            dict.into_any()
        }
    })
}

/// `(payload, informative, points, optional, unknown)` for Python.
fn result<'py>(
    py: Python<'py>,
    payload: Bound<'py, PyAny>,
    decoded: &Decoded,
) -> PyResult<Bound<'py, PyTuple>> {
    let unknown = PyList::empty(py);
    for (path, count) in &decoded.unknown {
        unknown.append((path.as_str(), *count))?;
    }
    PyTuple::new(
        py,
        [
            payload,
            decoded
                .shape
                .informative
                .into_pyobject(py)?
                .to_owned()
                .into_any(),
            PyList::new(py, &decoded.shape.points)?.into_any(),
            PyList::new(py, &decoded.shape.optional)?.into_any(),
            unknown.into_any(),
        ],
    )
}

/// One MBet `events_cached` page. The payload is the validated `events` list.
#[pyfunction]
fn mbet_page<'py>(py: Python<'py>, body: &[u8]) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let decoded = py.detach(|| decode(body, validate::mbet_response, validate::mbet_unknown));
    let Some(decoded) = decoded else {
        return Ok(None);
    };
    let events = PyList::empty(py);
    if let Some(items) = get(&decoded.payload, "events").and_then(json::arr) {
        for event in items.iter() {
            events.append(to_py(py, event, Keep::MbetEvent)?)?;
        }
    }
    result(py, events.into_any(), &decoded).map(Some)
}

/// One Mozzart.ba `betOffer2` page. The payload is `{"total", "matches"}`.
#[pyfunction]
fn mozzart_list_page<'py>(py: Python<'py>, body: &[u8]) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let decoded =
        py.detach(|| decode(body, validate::mozzart_list, validate::mozzart_list_unknown));
    let Some(decoded) = decoded else {
        return Ok(None);
    };
    let page = PyDict::new(py);
    for key in ["total", "matches"] {
        let value = get(&decoded.payload, key).expect("checked by mozzart_list");
        page.set_item(key, to_py(py, value, Keep::All)?)?;
    }
    result(py, page.into_any(), &decoded).map(Some)
}

/// One Mozzart.ba `getBettingOdds` batch (or discovery probe): the row list.
#[pyfunction]
fn mozzart_odds_batch<'py>(py: Python<'py>, body: &[u8]) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let decoded =
        py.detach(|| decode(body, validate::mozzart_odds, validate::mozzart_odds_unknown));
    let Some(decoded) = decoded else {
        return Ok(None);
    };
    let rows = to_py(py, &decoded.payload, Keep::All)?;
    result(py, rows, &decoded).map(Some)
}

/// The decoded value and its structural pieces, for parity tests.
#[pyfunction]
fn shape<'py>(py: Python<'py>, body: &[u8]) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let decoded = py.detach(|| decode(body, |_| true, |_| Vec::new()));
    let Some(decoded) = decoded else {
        return Ok(None);
    };
    let payload = to_py(py, &decoded.payload, Keep::All)?;
    result(py, payload, &decoded).map(Some)
}

/// The field lists the port uses, keyed by Python model name, for parity tests.
#[pyfunction]
fn model_fields(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let out = PyDict::new(py);
    out.set_item("MbetResponse", validate::MBET_RESPONSE_FIELDS)?;
    out.set_item("MbetOdd", validate::MBET_ODD_FIELDS)?;
    out.set_item("MozzartBaListPage", validate::MOZZART_BA_LIST_FIELDS)?;
    out.set_item("MozzartBaMatch", validate::MOZZART_BA_MATCH_FIELDS)?;
    out.set_item(
        "MozzartBaParticipant",
        validate::MOZZART_BA_PARTICIPANT_FIELDS,
    )?;
    out.set_item(
        "MozzartBaCompetition",
        validate::MOZZART_BA_COMPETITION_FIELDS,
    )?;
    out.set_item("MozzartBaOdd", validate::MOZZART_BA_ODD_FIELDS)?;
    out.set_item("MozzartBaOddsRow", validate::MOZZART_BA_ROW_FIELDS)?;
    out.set_item("mbet_entry_keys", MBET_ENTRY_KEYS)?;
    Ok(out)
}

#[pymodule]
fn bh_arb_parse(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mbet_page, m)?)?;
    m.add_function(wrap_pyfunction!(mozzart_list_page, m)?)?;
    m.add_function(wrap_pyfunction!(mozzart_odds_batch, m)?)?;
    m.add_function(wrap_pyfunction!(shape, m)?)?;
    m.add_function(wrap_pyfunction!(model_fields, m)?)?;
    m.add("VERSION", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
