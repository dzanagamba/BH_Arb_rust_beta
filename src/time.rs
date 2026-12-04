use chrono::{DateTime, NaiveDateTime, SecondsFormat, Utc};
use std::time::{SystemTime, UNIX_EPOCH};

/// The production clock: UTC epoch seconds, the same scale [`parse_timestamp`]
/// returns. Tests and the differential harness inject clock values instead.
pub fn now_epoch() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs_f64())
        .unwrap_or(0.0)
}

/// Parse the ISO forms emitted by Pydantic and Python's datetime.isoformat.
/// Naive values are UTC by BH_Arb's clock contract.
pub fn parse_timestamp(value: &str) -> Option<f64> {
    let text = value.trim();
    if text.is_empty() {
        return None;
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(text) {
        let total_micros = dt.timestamp() * 1_000_000 + i64::from(dt.timestamp_subsec_micros());
        return Some(total_micros as f64 / 1_000_000.0);
    }
    let naive = NaiveDateTime::parse_from_str(text, "%Y-%m-%dT%H:%M:%S%.f")
        .or_else(|_| NaiveDateTime::parse_from_str(text, "%Y-%m-%d %H:%M:%S%.f"))
        .or_else(|_| NaiveDateTime::parse_from_str(text, "%Y-%m-%dT%H:%M:%S"))
        .or_else(|_| NaiveDateTime::parse_from_str(text, "%Y-%m-%d %H:%M:%S"))
        .ok()?;
    let utc = naive.and_utc();
    let total_micros = utc.timestamp() * 1_000_000 + i64::from(utc.timestamp_subsec_micros());
    Some(total_micros as f64 / 1_000_000.0)
}

pub fn datetime_utc(epoch: f64) -> DateTime<Utc> {
    let total_micros = (epoch * 1_000_000.0).round() as i64;
    let secs = total_micros.div_euclid(1_000_000);
    let micros = total_micros.rem_euclid(1_000_000) as u32;
    DateTime::<Utc>::from_timestamp(secs, micros * 1000)
        .unwrap_or_else(|| DateTime::<Utc>::from_timestamp(0, 0).unwrap())
}

pub fn format_naive_seconds(epoch: f64) -> String {
    datetime_utc(epoch)
        .naive_utc()
        .format("%Y-%m-%dT%H:%M:%S")
        .to_string()
}

pub fn format_naive_minutes(epoch: f64) -> String {
    datetime_utc(epoch)
        .naive_utc()
        .format("%Y-%m-%dT%H:%M")
        .to_string()
}

pub fn format_naive_iso(epoch: f64) -> String {
    let datetime = datetime_utc(epoch).naive_utc();
    let mut rendered = datetime.format("%Y-%m-%dT%H:%M:%S").to_string();
    let micros = datetime.and_utc().timestamp_subsec_micros();
    if micros != 0 {
        rendered.push_str(&format!(".{micros:06}"));
    }
    rendered
}

pub fn format_utc_z(epoch: f64) -> String {
    datetime_utc(epoch).to_rfc3339_opts(SecondsFormat::AutoSi, true)
}

pub fn format_utc_offset(epoch: f64) -> String {
    datetime_utc(epoch).to_rfc3339_opts(SecondsFormat::AutoSi, false)
}

pub fn format_naive_micros(epoch: f64) -> String {
    let datetime = datetime_utc(epoch).naive_utc();
    format!(
        "{}.{:06}",
        datetime.format("%Y-%m-%dT%H:%M:%S"),
        datetime.and_utc().timestamp_subsec_micros()
    )
}

/// Python's round is ties-to-even and decimal-correct. Rust's fixed-precision
/// formatter has the same rounding rule; reparsing gives the exact f64 Python
/// returns for the practical range used by odds and stakes.
pub fn py_round(value: f64, digits: i32) -> f64 {
    if !value.is_finite() {
        return value;
    }
    if digits == 0 {
        return format!("{value:.0}").parse::<f64>().unwrap_or(value);
    }
    let width = digits.unsigned_abs() as usize;
    let rendered = format!("{value:.width$}");
    rendered.parse::<f64>().unwrap_or(value)
}

pub fn py_round_int(value: f64) -> f64 {
    py_round(value, 0)
}

pub fn naive_utc_text(value: &str) -> String {
    parse_timestamp(value)
        .map(format_naive_iso)
        .unwrap_or_else(|| value.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso_microseconds_round_trip_at_current_epochs() {
        for micros in [1, 292_817, 500_001, 999_999] {
            let epoch = 1_795_860_868.0 + f64::from(micros) / 1_000_000.0;
            let rendered = format_naive_iso(epoch);
            assert_eq!(rendered, format!("2026-11-28T10:14:28.{micros:06}"));
            assert_eq!(parse_timestamp(&rendered), Some(epoch));
        }
    }

    #[test]
    fn python_rounding_examples() {
        assert_eq!(py_round(2.675, 2).to_bits(), 2.67f64.to_bits());
        assert_eq!(py_round(2.5, 0).to_bits(), 2.0f64.to_bits());
        assert_eq!(py_round(3.5, 0).to_bits(), 4.0f64.to_bits());
        assert!(py_round(-0.004, 2).is_sign_negative());
    }
}
