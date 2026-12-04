//! Exact closing-line capture for open bets. Ported from engine/closing_line.py.

use crate::arbitrage::event_identity;
use crate::destinations::selection_line;
use crate::models::{Market, Match, MatchGroup};
use crate::time::{format_naive_seconds, parse_timestamp};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

pub const REASON_NO_KICKOFF: &str = "no_kickoff";
pub const REASON_AFTER_CUTOFF: &str = "after_kickoff";
pub const REASON_EVENT_NOT_FOUND: &str = "event_not_in_scan";
pub const REASON_BOOK_NOT_FOUND: &str = "book_not_in_scan";
pub const REASON_BOOK_QUARANTINED: &str = "book_quarantined";
pub const REASON_MARKET_NOT_OFFERED: &str = "market_not_offered";
pub const REASON_SETTLEMENT_MISMATCH: &str = "settlement_mismatch";
pub const REASON_LINE_MISMATCH: &str = "line_mismatch";
pub const REASON_OUTCOME_NOT_OFFERED: &str = "outcome_not_offered";
pub const REASON_STALE_PRICE: &str = "stale_price";
pub const DEFAULT_SETTLEMENT: &str = "full_time";

fn text(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

fn casefold_trim(value: &str) -> String {
    use unicode_casefold::UnicodeCaseFold;
    value.trim().chars().case_fold().collect()
}

fn parse_kickoff(value: Option<&Value>) -> Option<f64> {
    match value? {
        Value::String(raw) => parse_timestamp(raw),
        Value::Number(number) => number.as_f64(),
        _ => None,
    }
}

fn market_types(bet_market: &str, leg_market: &str) -> Vec<String> {
    let market_type = if leg_market.trim().is_empty() {
        bet_market.trim().to_lowercase()
    } else {
        leg_market.trim().to_lowercase()
    };
    if market_type.is_empty() {
        Vec::new()
    } else if market_type == "double_chance" {
        vec!["double_chance".to_owned(), "1x2".to_owned()]
    } else {
        vec![market_type]
    }
}

fn event_matches(bet: &Value, group: &MatchGroup) -> bool {
    if group.status != "verified" {
        return false;
    }
    let event_key = text(bet, "event_key");
    if !event_key.is_empty() {
        return event_identity(group) == event_key;
    }
    let sport = if text(bet, "sport").is_empty() {
        "football".to_owned()
    } else {
        text(bet, "sport")
    };
    if sport != group.sport {
        return false;
    }
    let Some(kickoff) = parse_kickoff(bet.get("kickoff")) else {
        return false;
    };
    let Some(group_kickoff) = group.kickoff.as_deref().and_then(parse_timestamp) else {
        return false;
    };
    if kickoff != group_kickoff {
        return false;
    }
    casefold_trim(&text(bet, "home_team")) == casefold_trim(&group.canonical_home)
        && casefold_trim(&text(bet, "away_team")) == casefold_trim(&group.canonical_away)
}

fn find_market<'a>(
    match_row: &'a Match,
    market_types: &[String],
    label: &str,
    settlement: &str,
) -> (Option<&'a Market>, &'static str) {
    let mut saw_type = false;
    let mut saw_settlement = false;
    let mut saw_stale = false;
    for market in &match_row.markets {
        if !market_types.iter().any(|kind| kind == &market.market_type) {
            continue;
        }
        saw_type = true;
        let market_settlement = if market.settlement.is_empty() {
            DEFAULT_SETTLEMENT
        } else {
            market.settlement.as_str()
        };
        if market_settlement != settlement {
            saw_settlement = true;
            continue;
        }
        if market.stale_price {
            saw_stale = true;
            continue;
        }
        if !market
            .odds
            .iter()
            .any(|odd| odd.label == label && odd.value > 1.0)
        {
            continue;
        }
        return (Some(market), "");
    }
    if saw_settlement {
        (None, REASON_SETTLEMENT_MISMATCH)
    } else if saw_stale {
        (None, REASON_STALE_PRICE)
    } else if saw_type {
        (None, REASON_OUTCOME_NOT_OFFERED)
    } else {
        (None, REASON_MARKET_NOT_OFFERED)
    }
}

fn capture_leg(
    bet: &Value,
    leg: &Value,
    group: Option<&MatchGroup>,
    excluded_books: &BTreeSet<String>,
) -> (Option<f64>, &'static str) {
    if text(leg, "closing_source") == "manual" {
        return (None, "");
    }
    let bookmaker = text(leg, "bookmaker");
    if excluded_books.contains(&bookmaker) {
        return (None, REASON_BOOK_QUARANTINED);
    }
    let Some(group) = group else {
        return (None, REASON_EVENT_NOT_FOUND);
    };
    let Some(match_row) = group
        .matches
        .iter()
        .find(|item| item.bookmaker == bookmaker)
    else {
        return (None, REASON_BOOK_NOT_FOUND);
    };
    let label = text(leg, "outcome_label");
    let settlement = if text(leg, "settlement").is_empty() {
        DEFAULT_SETTLEMENT.to_owned()
    } else {
        text(leg, "settlement")
    };
    let types = market_types(&text(bet, "market_type"), &text(leg, "market_type"));
    if types.is_empty() {
        return (None, REASON_MARKET_NOT_OFFERED);
    }
    let (market, reason) = find_market(match_row, &types, &label, &settlement);
    let Some(market) = market else {
        return (None, reason);
    };
    let line = text(leg, "line");
    if !line.is_empty() && selection_line(&label) != line {
        return (None, REASON_LINE_MISMATCH);
    }
    market
        .odds
        .iter()
        .find(|odd| odd.label == label && odd.value > 1.0)
        .map(|odd| (Some(odd.value), ""))
        .unwrap_or((None, REASON_OUTCOME_NOT_OFFERED))
}

fn capture_bet_closing(
    bet: &Value,
    groups: &[MatchGroup],
    now: f64,
    mode: &str,
    cutoff_minutes: i64,
    excluded_books: &BTreeSet<String>,
) -> (Value, bool, Map<String, Value>) {
    let mut stats = Map::new();
    stats.insert("legs_total".into(), json!(0));
    stats.insert("legs_captured".into(), json!(0));
    stats.insert("legs_missing".into(), json!(0));
    let mut payload = bet.clone();
    let legs = payload
        .get("legs")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    stats.insert("legs_total".into(), json!(legs.len()));
    let status = if text(&payload, "status").is_empty() {
        "open"
    } else {
        payload
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("open")
    };
    if status != "open" {
        return (payload, false, stats);
    }
    let bet_mode = if text(&payload, "mode").is_empty() {
        "prematch"
    } else {
        payload
            .get("mode")
            .and_then(Value::as_str)
            .unwrap_or("prematch")
    };
    if bet_mode != mode {
        return (payload, false, stats);
    }
    let kickoff = parse_kickoff(bet.get("kickoff"));
    let deadline = kickoff.map(|value| value - (cutoff_minutes.max(0) as f64) * 60.0);
    let after_cutoff = deadline.is_some_and(|value| now > value);
    let group = if kickoff.is_some() && !after_cutoff {
        groups.iter().find(|group| event_matches(bet, group))
    } else {
        None
    };
    let mut changed = false;
    let mut captured = 0usize;
    let mut missing = 0usize;
    let mut new_legs = Vec::with_capacity(legs.len());
    for leg in legs {
        let original = leg.clone();
        let mut current = leg;
        let (price, reason) = if kickoff.is_none() {
            (None, REASON_NO_KICKOFF)
        } else if after_cutoff {
            (None, REASON_AFTER_CUTOFF)
        } else {
            capture_leg(bet, &current, group, excluded_books)
        };
        if let Some(price) = price {
            current["closing_odds"] = json!(price);
            current["closing_source"] = json!("scan");
            current["closing_captured_at"] = json!(format_naive_seconds(now));
            current["closing_scan_time"] = json!(format_naive_seconds(now));
            current["closing_reason"] = json!("");
            captured += 1;
            changed |= current != original;
        } else if current.get("closing_odds").is_none_or(Value::is_null) {
            missing += 1;
            if !reason.is_empty() {
                current["closing_reason"] = json!(reason);
                changed |= current != original;
            }
        }
        new_legs.push(current);
    }
    if !new_legs.is_empty() {
        payload["legs"] = Value::Array(new_legs);
    }
    stats.insert("legs_captured".into(), json!(captured));
    stats.insert("legs_missing".into(), json!(missing));
    (payload, changed, stats)
}

pub fn capture_closing(
    bets: &[Value],
    groups: &[MatchGroup],
    now: f64,
    mode: &str,
    cutoff_minutes: i64,
    excluded_books: &BTreeSet<String>,
) -> (BTreeMap<String, Value>, Value) {
    let mut updates = BTreeMap::new();
    let mut reasons: BTreeMap<String, usize> = BTreeMap::new();
    let mut bets_checked = 0usize;
    let mut bets_updated = 0usize;
    let mut legs_total = 0usize;
    let mut legs_captured = 0usize;
    let mut legs_missing = 0usize;
    for bet in bets {
        let status = if text(bet, "status").is_empty() {
            "open"
        } else {
            bet.get("status").and_then(Value::as_str).unwrap_or("open")
        };
        if status != "open" {
            continue;
        }
        let bet_mode = if text(bet, "mode").is_empty() {
            "prematch"
        } else {
            bet.get("mode")
                .and_then(Value::as_str)
                .unwrap_or("prematch")
        };
        if bet_mode != mode {
            continue;
        }
        bets_checked += 1;
        let (payload, changed, stats) =
            capture_bet_closing(bet, groups, now, mode, cutoff_minutes, excluded_books);
        legs_total += stats.get("legs_total").and_then(Value::as_u64).unwrap_or(0) as usize;
        legs_captured += stats
            .get("legs_captured")
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize;
        legs_missing += stats
            .get("legs_missing")
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize;
        if let Some(legs) = payload.get("legs").and_then(Value::as_array) {
            for leg in legs {
                let reason = text(leg, "closing_reason");
                if !reason.is_empty() && leg.get("closing_odds").is_none_or(Value::is_null) {
                    *reasons.entry(reason).or_default() += 1;
                }
            }
        }
        if changed {
            let bet_id = text(&payload, "id");
            if !bet_id.is_empty() {
                updates.insert(bet_id, payload);
                bets_updated += 1;
            }
        }
    }
    let stats = json!({
        "bets_checked": bets_checked,
        "bets_updated": bets_updated,
        "legs_total": legs_total,
        "legs_captured": legs_captured,
        "legs_missing": legs_missing,
        "reasons": reasons,
    });
    (updates, stats)
}
