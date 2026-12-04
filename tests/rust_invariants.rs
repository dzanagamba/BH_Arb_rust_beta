use bh_arb_core::arbitrage::{ArbitrageEngine, PricingContext, PricingSettings};
use bh_arb_core::capabilities::Capabilities;
use bh_arb_core::certainty::CertaintyGate;
use bh_arb_core::config::Config;
use bh_arb_core::models::{Match, MatchGroup};
use bh_arb_core::time::parse_timestamp;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const NOW: &str = "2030-01-01T17:00:00";
const KICKOFF: &str = "2030-01-01T18:00:00";

fn config() -> Config {
    Config::load(env!("CARGO_MANIFEST_DIR")).unwrap()
}

fn capabilities() -> Capabilities {
    config().capabilities
}

fn listing(book: &str, home: &str, away: &str, sport: &str, markets: Value) -> Match {
    serde_json::from_value(json!({
        "bookmaker": book,
        "sport": sport,
        "home_team": home,
        "away_team": away,
        "league": "Test League",
        "kickoff": KICKOFF,
        "event_id": format!("{book}-{home}-{away}"),
        "deep_link_verified": true,
        "fetched_at": NOW,
        "markets": markets,
    }))
    .unwrap()
}

fn one_x2(book: &str, odds: [f64; 3], sport: &str) -> Match {
    listing(
        book,
        "Alpha",
        "Beta",
        sport,
        json!([{
            "market_type": "1x2",
            "odds": [
                {"label": "1", "value": odds[0]},
                {"label": "X", "value": odds[1]},
                {"label": "2", "value": odds[2]}
            ]
        }]),
    )
}

fn group(status: &str, matches: Vec<Match>) -> MatchGroup {
    MatchGroup {
        canonical_home: "alpha".to_owned(),
        canonical_away: "beta".to_owned(),
        sport: matches
            .first()
            .map(|item| item.sport.clone())
            .unwrap_or_else(|| "football".to_owned()),
        league: "test league".to_owned(),
        kickoff: Some(KICKOFF.to_owned()),
        matches,
        status: status.to_owned(),
        evidence: Vec::new(),
    }
}

fn price(groups: &[MatchGroup]) -> Vec<bh_arb_core::models::Surebet> {
    let config = config();
    let settings = PricingSettings {
        min_profit_percent: 0.2,
        investment: 100.0,
        allow_past_kickoffs: false,
        enabled_markets: Some(config.capabilities.markets.keys().cloned().collect()),
        mode: "prematch".to_owned(),
    };
    let measured_twins = BTreeMap::new();
    let context = PricingContext::new(
        &config.capabilities,
        &measured_twins,
        parse_timestamp(NOW).unwrap(),
    );
    ArbitrageEngine
        .find_surebets(groups, &settings, &context)
        .surebets
}

#[test]
fn only_verified_groups_reach_pricing() {
    let verified = group(
        "verified",
        vec![
            one_x2("mbet", [3.20, 1.20, 1.20], "football"),
            one_x2("wwin", [1.20, 3.20, 1.20], "football"),
            one_x2("sportplus", [1.20, 1.20, 3.20], "football"),
        ],
    );
    let mut suggested = verified.clone();
    suggested.status = "suggested".to_owned();
    let mut rejected = verified.clone();
    rejected.status = "rejected".to_owned();
    let surebets = price(&[suggested, rejected, verified]);
    assert_eq!(surebets.len(), 1);
    assert_eq!(surebets[0].home_team, "alpha");
}

#[test]
fn sport_identity_is_a_hard_gate() {
    let config = config();
    let gate = CertaintyGate::new(&config, Vec::new(), Vec::new(), None, 15.0);
    let football = one_x2("mbet", [2.0, 3.0, 4.0], "football");
    let basketball = one_x2("wwin", [2.0, 3.0, 4.0], "basketball");
    let result = gate.evaluate_pair(&football, &basketball);
    assert_eq!(result.status, "rejected");
    assert_eq!(result.reasons, vec!["sport_mismatch"]);
}

#[test]
fn fuzzy_similarity_without_an_alias_never_verifies() {
    let config = config();
    let gate = CertaintyGate::new(&config, Vec::new(), Vec::new(), None, 15.0);
    let left = listing("mbet", "Manchester United", "Beta", "football", json!([]));
    let right = listing("wwin", "Manchester Utd", "Beta", "football", json!([]));
    let result = gate.evaluate_pair(&left, &right);
    assert_ne!(result.status, "verified");
    assert!(result
        .reasons
        .iter()
        .any(|reason| reason == "team_unresolved"));
}

#[test]
fn settlement_is_part_of_market_identity() {
    let mut matches = Vec::new();
    for (book, settlement, odds) in [
        ("mbet", "regulation", [2.0, 2.0, 5.0]),
        ("wwin", "regulation", [2.0, 5.0, 2.0]),
        ("sportplus", "full_time_incl_ot", [5.0, 2.0, 2.0]),
    ] {
        let mut item = one_x2(book, odds, "ice_hockey");
        item.markets[0].market_type = "moneyline_3way".to_owned();
        item.markets[0].settlement = settlement.to_owned();
        matches.push(item);
    }
    assert!(price(&[group("verified", matches)]).is_empty());
}

#[test]
fn one_leg_per_bookmaker_and_price_source_holds() {
    // MDShop and Admiralbet are one NSoft source.  Three apparent books are
    // only two independent legs, so this 1X2 board must not price.
    let matches = vec![
        one_x2("mdshop", [3.20, 1.20, 1.20], "football"),
        one_x2("admiralbet", [1.20, 3.20, 1.20], "football"),
        one_x2("mbet", [1.20, 1.20, 3.20], "football"),
    ];
    assert!(price(&[group("verified", matches)]).is_empty());

    let same_book = vec![
        one_x2("mbet", [3.20, 1.20, 1.20], "football"),
        one_x2("wwin", [1.20, 3.20, 1.20], "football"),
        one_x2("sportplus", [1.20, 1.20, 3.20], "football"),
    ];
    let surebets = price(&[group("verified", same_book)]);
    assert_eq!(surebets.len(), 1);
    let books: std::collections::BTreeSet<_> = surebets[0]
        .stakes
        .iter()
        .map(|stake| stake.bookmaker.clone())
        .collect();
    assert_eq!(books.len(), surebets[0].stakes.len());
}

#[test]
fn missing_link_declarations_fail_closed() {
    let mut config = config();
    config.deeplink_override = Some(json!({}));
    let gate = CertaintyGate::new(&config, Vec::new(), Vec::new(), None, 15.0);
    let mut left = one_x2("mbet", [2.0, 3.0, 4.0], "football");
    let mut right = one_x2("wwin", [2.0, 3.0, 4.0], "football");
    left.deep_link_verified = false;
    right.deep_link_verified = false;
    let result = gate.evaluate_pair(&left, &right);
    assert_ne!(result.status, "verified");
    assert!(result
        .reasons
        .iter()
        .any(|reason| reason == "no_event_link" || reason == "link_unverified"));
}

#[test]
fn a_new_bet_type_is_a_capability_entry_not_an_engine_change() {
    let mut config = config();
    let mut capabilities: Capabilities =
        serde_json::from_str(include_str!("../config/engine_capabilities.json")).unwrap();
    capabilities.markets.insert(
        "parity_total".to_owned(),
        serde_json::from_value(json!({
            "family": "total",
            "labels": ["Over 7", "Under 7"],
            "settlement": "full_time",
            "period": "full_time"
        }))
        .unwrap(),
    );
    config.capabilities = capabilities;
    let mut priced_matches = Vec::new();
    for (book, odds) in [
        ("mbet", [2.10, 1.95]),
        ("wwin", [1.95, 2.10]),
        ("sportplus", [2.05, 2.00]),
    ] {
        let mut item = listing(
            book,
            "Alpha",
            "Beta",
            "football",
            json!([{
                "market_type": "parity_total",
                "odds": [
                    {"label": "Over 7", "value": odds[0]},
                    {"label": "Under 7", "value": odds[1]}
                ]
            }]),
        );
        item.markets[0].period = "full_time".to_owned();
        priced_matches.push(item);
    }
    let groups = vec![group("verified", priced_matches)];
    let settings = PricingSettings {
        min_profit_percent: 0.2,
        investment: 100.0,
        allow_past_kickoffs: false,
        enabled_markets: Some(BTreeSet::from(["parity_total".to_owned()])),
        mode: "prematch".to_owned(),
    };
    let measured_twins = BTreeMap::new();
    let context = PricingContext::new(
        &config.capabilities,
        &measured_twins,
        parse_timestamp(NOW).unwrap(),
    );
    let result = ArbitrageEngine.find_surebets(&groups, &settings, &context);
    assert_eq!(result.surebets.len(), 1);
    assert_eq!(result.surebets[0].market_type, "parity_total");
}

#[test]
fn certainty_and_guard_thresholds_were_not_lowered() {
    let thresholds = capabilities().thresholds;
    assert_eq!(thresholds.verified_kickoff_minutes, 15.0);
    assert_eq!(thresholds.team_match_min_percent, 70.0);
    assert_eq!(thresholds.group_min_confidence_percent, 80.0);
    assert_eq!(thresholds.max_surebet_profit_percent, 20.0);
    assert_eq!(thresholds.max_two_source_profit_percent, 10.0);
    assert_eq!(thresholds.odds_ttl_seconds, 600);
    assert_eq!(thresholds.live_odds_ttl_seconds, 60);
    assert_eq!(thresholds.stale_unchanged_scans, 3);
    assert_eq!(thresholds.dust_profit_percent, 0.2);
    assert_eq!(thresholds.price_guard_threshold, 0.10);
    assert_eq!(thresholds.deep_link_verification_ttl_seconds, 86_400);
}
