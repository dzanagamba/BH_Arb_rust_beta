//! Honest per-leg destinations from dated coverage evidence.
//!
//! A URL is never promoted merely because it can be constructed. Ticket and
//! fixture routes require their own confirmed proof; search/competition pages
//! require a confirmed page. Otherwise the leg falls visibly down the ladder.

use crate::arbitrage::{atomic_labels, cross_source_types};
use crate::capabilities::Capabilities;
use crate::config::Config;
use crate::models::{LegDestination, Market, Match, MatchGroup, Surebet, SurebetStake, TicketFill};
use crate::time::py_round;
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::LazyLock;

pub const DESTINATIONS_CONFIG_PATH: &str = "config/bookmaker_destinations.json";

static EMPTY_COVERAGE: LazyLock<Value> = LazyLock::new(|| Value::Object(Map::new()));

/// Read a coverage object. Missing or malformed evidence becomes an empty
/// mapping, which can only produce the visible search fallback.
pub fn load_coverage(path: impl AsRef<Path>) -> Value {
    match crate::config::read_json(path) {
        Ok(Value::Object(object)) => Value::Object(object),
        _ => Value::Object(Map::new()),
    }
}

/// Alias matching the Python module's name.
pub fn load_destination_coverage(path: impl AsRef<Path>) -> Value {
    load_coverage(path)
}

/// Build the best honest destination for one leg using [`Config`] coverage.
///
/// Exact signature:
/// `pub fn build_destination(match: &Match, stake: &SurebetStake,
/// market_type: &str, mode: &str, config: &Config) -> LegDestination`.
pub fn build_destination(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    mode: &str,
    config: &Config,
) -> LegDestination {
    build_destination_with_coverage(
        match_item,
        stake,
        market_type,
        mode,
        config
            .file(DESTINATIONS_CONFIG_PATH)
            .unwrap_or(&EMPTY_COVERAGE),
        &config.capabilities,
    )
}

/// Build a destination from an already loaded coverage object and capability
/// data. This is the seam used by pricing scans and offline tests. The route
/// ladder is chosen first, then the ticket-filler hand-off is attached when its
/// own market proof is confirmed.
pub fn build_destination_with_coverage(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    mode: &str,
    coverage: &Value,
    capabilities: &Capabilities,
) -> LegDestination {
    let mut destination = route_destination_with_coverage(
        match_item,
        stake,
        market_type,
        mode,
        coverage,
        capabilities,
    );
    destination.fill = build_fill(match_item, stake, market_type, mode, coverage, capabilities);
    destination
}

fn route_destination_with_coverage(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    mode: &str,
    coverage: &Value,
    capabilities: &Capabilities,
) -> LegDestination {
    let book = book_config(&match_item.bookmaker, coverage);
    let mode_config = mode_config(&match_item.bookmaker, mode, coverage);
    let book_name = {
        let configured = value_string(book.get("name"), "");
        if configured.is_empty() {
            match_item.bookmaker.clone()
        } else {
            configured
        }
    };
    let values = event_values(match_item, stake, market_type, capabilities);
    let selection = stake.outcome_label.clone();
    let line = selection_line(&selection);
    let market = market_label(market_type, &match_item.sport, capabilities);
    let mut reason = String::new();

    if let Some(route) = route_for(&mode_config, "ticket_filled") {
        if proof_ok(&route, "ticket_filled") {
            let url = render_template(value_string(route.get("url_template"), ""), &values);
            if !url.is_empty() {
                let stake_supported = route
                    .get("ticket")
                    .and_then(Value::as_object)
                    .is_some_and(|ticket| truthy(ticket.get("stake_prefilled")));
                let label = route_label(&route, &book_name, "");
                let label = if label.is_empty() {
                    if stake_supported {
                        format!("Open {book_name} ticket (pick, odds and stake prefilled)")
                    } else {
                        format!("Open {book_name} ticket (pick prefilled; set stake)")
                    }
                } else {
                    label
                };
                let proof = route.get("proof").and_then(Value::as_object);
                return LegDestination {
                    kind: "ticket_filled".to_owned(),
                    label,
                    url,
                    search_text: search_pair(&values),
                    identifier: values.get("event_id").cloned().unwrap_or_default(),
                    identifier_source: value_string(route.get("identifier_source"), ""),
                    selection,
                    line,
                    market,
                    proof_checked_at: proof_checked_at(proof),
                    proof_summary: proof_summary(proof),
                    fallback_reason: String::new(),
                    ticket_stake_supported: stake_supported,
                    ticket_script: String::new(),
                    ticket_script_label: String::new(),
                    fill: None,
                };
            }
            reason = "ticket parameters missing".to_owned();
        } else {
            reason = "ticket route has no confirmed populated-ticket proof".to_owned();
        }
    }

    if let Some(route) = route_for(&mode_config, "match_page") {
        if proof_ok(&route, "match_page") {
            let url = render_template(value_string(route.get("url_template"), ""), &values);
            if !url.is_empty() {
                let identifier_source = value_string(route.get("identifier_source"), "");
                let proof = route.get("proof").and_then(Value::as_object);
                let label = route_label(&route, &book_name, "");
                return LegDestination {
                    kind: "match_page".to_owned(),
                    label: if label.is_empty() {
                        format!("Open {book_name} match")
                    } else {
                        label
                    },
                    url,
                    search_text: search_pair(&values),
                    identifier: identifier(
                        match_item,
                        if identifier_source.is_empty() {
                            "event_id"
                        } else {
                            &identifier_source
                        },
                    ),
                    identifier_source,
                    selection,
                    line,
                    market,
                    proof_checked_at: proof_checked_at(proof),
                    proof_summary: proof_summary(proof),
                    fallback_reason: reason,
                    ticket_stake_supported: false,
                    ticket_script: String::new(),
                    ticket_script_label: String::new(),
                    fill: None,
                };
            }
            if reason.is_empty() {
                reason = "match identifier missing".to_owned();
            }
        } else if reason.is_empty() {
            reason = "match route has no confirmed fixture proof".to_owned();
        }
    }

    let search_route = route_for(&mode_config, "search");
    if let Some(route) = &search_route {
        let configured = value_string(route.get("search_text_template"), "");
        let template = if configured.is_empty() {
            "{home} {away}"
        } else {
            &configured
        };
        let text = search_text(match_item, template);
        let mut url = String::new();
        if page_ok(route) {
            let mut search_values = values.clone();
            search_values.insert("query".to_owned(), percent_encode(&text));
            url = render_template(value_string(route.get("url_template"), ""), &search_values);
        }
        if !url.is_empty() {
            let proof = route.get("proof").and_then(Value::as_object);
            let label = route_label(route, &book_name, &text);
            return LegDestination {
                kind: "search".to_owned(),
                label: if label.is_empty() {
                    format!("Search {book_name} for “{text}”")
                } else {
                    label
                },
                url,
                search_text: text,
                identifier: match_item.event_id.clone(),
                identifier_source: if match_item.event_id.is_empty() {
                    "teams"
                } else {
                    "event_id"
                }
                .to_owned(),
                selection,
                line,
                market,
                proof_checked_at: proof_checked_at(proof),
                proof_summary: proof_summary(proof),
                fallback_reason: reason,
                ticket_stake_supported: false,
                ticket_script: String::new(),
                ticket_script_label: String::new(),
                fill: None,
            };
        }
        if reason.is_empty() {
            reason = "search has no stable URL".to_owned();
        }
    }

    if let Some(route) = route_for(&mode_config, "competition") {
        let direct = value_string(route.get("url"), "");
        let url = if direct.is_empty() {
            value_string(route.get("url_template"), "")
        } else {
            direct
        };
        if !url.is_empty() && page_ok(&route) {
            let proof = route.get("proof").and_then(Value::as_object);
            let label = route_label(&route, &book_name, "");
            let (script, script_label) = prefill_script(
                match_item,
                stake,
                market_type,
                mode,
                &route,
                &book_name,
                capabilities,
            );
            return LegDestination {
                kind: "competition".to_owned(),
                label: if label.is_empty() {
                    format!("Open {book_name} competition")
                } else {
                    label
                },
                url,
                search_text: search_pair(&values),
                identifier: match_item.event_id.clone(),
                identifier_source: if match_item.event_id.is_empty() {
                    "teams"
                } else {
                    "event_id"
                }
                .to_owned(),
                selection,
                line,
                market,
                proof_checked_at: proof_checked_at(proof),
                proof_summary: proof_summary(proof),
                fallback_reason: if reason.is_empty() {
                    "no confirmed per-event route".to_owned()
                } else {
                    reason
                },
                ticket_stake_supported: false,
                ticket_script: script,
                ticket_script_label: script_label,
                fill: None,
            };
        }
        if reason.is_empty() {
            reason = "competition page has no confirmed proof".to_owned();
        }
    }

    let route = search_route.as_ref();
    let template = route
        .map(|route| {
            let configured = value_string(route.get("search_text_template"), "");
            if configured.is_empty() {
                "{home} {away}".to_owned()
            } else {
                configured
            }
        })
        .unwrap_or_else(|| "{home} {away}".to_owned());
    let text = search_text(match_item, &template);
    let proof = route.and_then(|route| route.get("proof").and_then(Value::as_object));
    LegDestination {
        kind: "search".to_owned(),
        label: format!("Search {book_name} for “{text}”"),
        url: String::new(),
        search_text: text,
        identifier: match_item.event_id.clone(),
        identifier_source: if match_item.event_id.is_empty() {
            "teams"
        } else {
            "event_id"
        }
        .to_owned(),
        selection: String::new(),
        line: String::new(),
        market: String::new(),
        proof_checked_at: proof_checked_at(proof),
        proof_summary: proof_summary(proof),
        fallback_reason: if reason.is_empty() {
            "no recorded route for this book and mode".to_owned()
        } else {
            reason
        },
        ticket_stake_supported: false,
        ticket_script: String::new(),
        ticket_script_label: String::new(),
        fill: None,
    }
}

/// The confirmed populated-slip proof for one market, or `None`.
///
/// Mirrors `engine.destinations._fill_market_proof`: an exact key wins over a
/// wildcard pattern such as `over_under_*`.
fn fill_market_proof(
    fill_config: &Map<String, Value>,
    market_type: &str,
) -> Option<Map<String, Value>> {
    let markets = fill_config.get("markets").and_then(Value::as_object)?;
    let exact = markets.get(market_type).and_then(Value::as_object);
    let proof = exact.or_else(|| {
        markets.iter().find_map(|(pattern, candidate)| {
            (pattern.contains('*') && pattern_matches(pattern, market_type))
                .then(|| candidate.as_object())
                .flatten()
        })
    })?;
    (proof.get("result").and_then(Value::as_str) == Some("confirmed")
        && proof.get("ticket_confirmed").and_then(Value::as_bool) == Some(true))
    .then(|| proof.clone())
}

fn pattern_matches(pattern: &str, text: &str) -> bool {
    let (p, t) = (pattern.as_bytes(), text.as_bytes());
    let (mut star, mut star_text) = (None::<usize>, 0usize);
    let (mut pi, mut ti) = (0usize, 0usize);
    while ti < t.len() {
        if pi < p.len() && (p[pi] == b'?' || p[pi] == t[ti]) {
            pi += 1;
            ti += 1;
        } else if pi < p.len() && p[pi] == b'*' {
            star = Some(pi);
            star_text = ti;
            pi += 1;
        } else if let Some(star_pi) = star {
            pi = star_pi + 1;
            star_text += 1;
            ti = star_text;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == b'*' {
        pi += 1;
    }
    pi == p.len()
}

/// The ticket-filler hand-off for one leg, or `None`.
///
/// Mirrors `engine.destinations.build_fill`: only a book, mode and market whose
/// `fill` proof saw this kind of pick land on the slip gets one. The leg is the
/// parser's own data; nothing is fetched and no bet is placed.
fn build_fill(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    mode: &str,
    coverage: &Value,
    capabilities: &Capabilities,
) -> Option<TicketFill> {
    let modes = book_config(&match_item.bookmaker, coverage)
        .get("modes")
        .and_then(Value::as_object)
        .cloned()?;
    let mode_config = modes.get(mode).and_then(Value::as_object)?;
    let fill_config = mode_config.get("fill").and_then(Value::as_object)?;
    let market = find_market(
        match_item,
        market_type,
        &stake.outcome_label,
        stake,
        capabilities,
    )?;
    let source_type = market.market_type.clone();
    let proof = fill_market_proof(fill_config, &source_type)?;
    let values = event_values(match_item, stake, market_type, capabilities);
    let url = format_template(&value_string(fill_config.get("url_template"), ""), &values)?;
    if url.is_empty() {
        return None;
    }
    let (home, away) = book_spelling(match_item);
    let mut context: BTreeMap<String, Value> = BTreeMap::new();
    for source in [&match_item.source_context, &market.source_context] {
        for (key, value) in source {
            context.insert(key.clone(), Value::String(value.clone()));
        }
    }
    let outcome_id = values.get("outcome_id").cloned().unwrap_or_default();
    let source_id = market.source_id.clone();
    let mut leg = Map::new();
    leg.insert("book".to_owned(), json!(match_item.bookmaker));
    leg.insert("mode".to_owned(), json!(mode));
    leg.insert("url".to_owned(), json!(url.clone()));
    leg.insert("event_id".to_owned(), json!(match_item.event_id));
    leg.insert("betradar_id".to_owned(), json!(match_item.betradar_id));
    leg.insert("home".to_owned(), json!(home));
    leg.insert("away".to_owned(), json!(away));
    leg.insert("market_type".to_owned(), json!(source_type));
    leg.insert("label".to_owned(), json!(stake.outcome_label));
    leg.insert("odds".to_owned(), json!(stake.odds));
    leg.insert(
        "outcome_id".to_owned(),
        if outcome_id.is_empty() {
            Value::Null
        } else {
            json!(outcome_id)
        },
    );
    leg.insert(
        "source_id".to_owned(),
        if source_id.is_empty() {
            Value::Null
        } else {
            json!(source_id)
        },
    );
    leg.insert(
        "source_context".to_owned(),
        Value::Object(context.into_iter().collect()),
    );
    leg.insert("live".to_owned(), json!(mode == "live"));
    Some(TicketFill {
        url,
        stake_supported: proof.get("stake_confirmed").and_then(Value::as_bool) == Some(true),
        leg,
        proof_checked_at: proof
            .get("checked_at")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned(),
        proof_summary: proof_summary(Some(&proof)),
    })
}

/// Attach a destination to every stake whose book is present in the group.
/// The group and its matches are immutable; no gate/link state is changed.
///
/// Exact signature:
/// `pub fn attach_destinations(surebet: &mut Surebet, group: &MatchGroup,
/// mode: &str, config: &Config) -> usize`.
pub fn attach_destinations(
    surebet: &mut Surebet,
    group: &MatchGroup,
    mode: &str,
    config: &Config,
) -> usize {
    attach_destinations_with_coverage(
        surebet,
        group,
        mode,
        config
            .file(DESTINATIONS_CONFIG_PATH)
            .unwrap_or(&EMPTY_COVERAGE),
        &config.capabilities,
    )
}

/// Coverage-object variant used by [`crate::arbitrage::ArbitrageEngine`].
pub fn attach_destinations_with_coverage(
    surebet: &mut Surebet,
    group: &MatchGroup,
    mode: &str,
    coverage: &Value,
    capabilities: &Capabilities,
) -> usize {
    let mut by_book: BTreeMap<&str, &Match> = BTreeMap::new();
    for item in &group.matches {
        by_book.insert(item.bookmaker.as_str(), item);
    }
    let mut attached = 0;
    for stake in &mut surebet.stakes {
        let Some(match_item) = by_book.get(stake.bookmaker.as_str()).copied() else {
            continue;
        };
        stake.market_type = surebet.market_type.clone();
        stake.selection = stake.outcome_label.clone();
        stake.line = selection_line(&stake.outcome_label);
        if let Some(market) = find_market(
            match_item,
            &surebet.market_type,
            &stake.outcome_label,
            stake,
            capabilities,
        ) {
            stake.settlement = if market.settlement.is_empty() {
                "full_time"
            } else {
                &market.settlement
            }
            .to_owned();
            stake.period = if market.period.is_empty() {
                "full_time"
            } else {
                &market.period
            }
            .to_owned();
            // B1: when the book last changed this exact price (display only).
            stake.price_changed_at = market
                .odds
                .iter()
                .find(|odd| odd.label == stake.outcome_label)
                .and_then(|odd| odd.price_changed_at.clone());
        }
        stake.destination = Some(build_destination_with_coverage(
            match_item,
            stake,
            &surebet.market_type,
            mode,
            coverage,
            capabilities,
        ));
        attached += 1;
    }
    attached
}

/// The line carried by a selection label, preserving the label's own sign and
/// spelling. Non-line selections return an empty string.
pub fn selection_line(label: &str) -> String {
    let text = label.trim();
    let low = text.to_lowercase();
    if low.starts_with("over ") {
        return text[5..].trim().to_owned();
    }
    if low.starts_with("under ") {
        return text[6..].trim().to_owned();
    }
    let parts: Vec<&str> = text.split_whitespace().collect();
    if parts.len() == 2 && (parts[0] == "1" || parts[0] == "2") && parts[1].parse::<f64>().is_ok() {
        return parts[1].to_owned();
    }
    String::new()
}

fn book_config(bookmaker: &str, coverage: &Value) -> Map<String, Value> {
    coverage
        .get("books")
        .and_then(Value::as_object)
        .and_then(|books| books.get(bookmaker))
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default()
}

fn mode_config(bookmaker: &str, mode: &str, coverage: &Value) -> Map<String, Value> {
    let book = book_config(bookmaker, coverage);
    let Some(modes) = book.get("modes").and_then(Value::as_object) else {
        return Map::new();
    };
    modes
        .get(mode)
        .and_then(Value::as_object)
        .or_else(|| modes.get("prematch").and_then(Value::as_object))
        .cloned()
        .unwrap_or_default()
}

fn route_for(mode: &Map<String, Value>, kind: &str) -> Option<Map<String, Value>> {
    mode.get("routes")
        .and_then(Value::as_array)?
        .iter()
        .filter_map(Value::as_object)
        .find(|route| route.get("kind").and_then(Value::as_str) == Some(kind))
        .cloned()
}

fn proof_ok(route: &Map<String, Value>, kind: &str) -> bool {
    route
        .get("proof")
        .and_then(Value::as_object)
        .is_some_and(|proof| {
            proof.get("result").and_then(Value::as_str) == Some("confirmed")
                && proof.get("fixture_confirmed").and_then(Value::as_bool) == Some(true)
                && (kind != "ticket_filled"
                    || proof.get("ticket_confirmed").and_then(Value::as_bool) == Some(true))
        })
}

fn page_ok(route: &Map<String, Value>) -> bool {
    route
        .get("proof")
        .and_then(Value::as_object)
        .is_some_and(|proof| {
            proof.get("result").and_then(Value::as_str) == Some("confirmed")
                && proof.get("page_confirmed").and_then(Value::as_bool) == Some(true)
        })
}

fn proof_checked_at(proof: Option<&Map<String, Value>>) -> String {
    proof
        .map(|proof| value_string(proof.get("checked_at"), ""))
        .unwrap_or_default()
}

fn proof_summary(proof: Option<&Map<String, Value>>) -> String {
    let Some(proof) = proof else {
        return String::new();
    };
    let checked = value_string(proof.get("checked_at"), "");
    let sample = value_string(proof.get("sample_fixture"), "");
    let event = value_string(proof.get("sample_event_id"), "");
    let mut bits = vec![if checked.is_empty() {
        "unchecked"
    } else {
        "spot-checked"
    }
    .to_owned()];
    if !checked.is_empty() {
        bits.push(checked);
    }
    if !sample.is_empty() {
        bits.push(sample);
    }
    if !event.is_empty() {
        bits.push(format!("event {event}"));
    }
    bits.join(" · ")
}

fn identifier(match_item: &Match, source: &str) -> String {
    match source {
        "event_id" => match_item.event_id.clone(),
        "betradar_id" => match_item.betradar_id.clone(),
        "match_code" => match_item.match_code.clone(),
        _ => String::new(),
    }
}

fn book_spelling(match_item: &Match) -> (String, String) {
    (
        if match_item.home_team_source.is_empty() {
            match_item.home_team.clone()
        } else {
            match_item.home_team_source.clone()
        },
        if match_item.away_team_source.is_empty() {
            match_item.away_team.clone()
        } else {
            match_item.away_team_source.clone()
        },
    )
}

fn search_pair(values: &BTreeMap<String, String>) -> String {
    format!("{} {}", value(values, "home"), value(values, "away"))
        .trim()
        .to_owned()
}

fn search_text(match_item: &Match, template: &str) -> String {
    let (home, away) = book_spelling(match_item);
    let values = BTreeMap::from([
        ("home".to_owned(), home.clone()),
        ("away".to_owned(), away.clone()),
        ("league".to_owned(), match_item.league.clone()),
        ("query".to_owned(), String::new()),
    ]);
    format_template(template, &values).unwrap_or_else(|| format!("{home} {away}").trim().to_owned())
}

fn route_label(route: &Map<String, Value>, book_name: &str, text: &str) -> String {
    let template = value_string(route.get("label"), "");
    if template.is_empty() {
        return String::new();
    }
    let values = BTreeMap::from([
        ("name".to_owned(), book_name.to_owned()),
        ("book".to_owned(), book_name.to_owned()),
        ("text".to_owned(), text.to_owned()),
        ("search".to_owned(), text.to_owned()),
    ]);
    format_template(&template, &values).unwrap_or(template)
}

fn find_market<'a>(
    match_item: &'a Match,
    market_type: &str,
    label: &str,
    stake: &SurebetStake,
    capabilities: &Capabilities,
) -> Option<&'a Market> {
    let sport = capabilities
        .normalize_sport(&match_item.sport)
        .unwrap_or(match_item.sport.as_str());
    let mut wanted = if capabilities
        .market(market_type)
        .is_some_and(|spec| spec.family == "cross_partition")
    {
        cross_source_types(market_type, sport, capabilities).unwrap_or_default()
    } else {
        vec![market_type.to_owned()]
    };
    // Cross-market selections prefer their own partition market, then the
    // underlying fixed market, matching Python's DC-before-1X2 lookup.
    if capabilities
        .market(market_type)
        .is_some_and(|spec| spec.family == "cross_partition")
    {
        wanted.sort_by_key(|candidate| {
            if capabilities
                .market(candidate)
                .is_some_and(|spec| spec.family == "cross_partition")
            {
                0
            } else {
                1
            }
        });
    }
    match_item.markets.iter().find(|market| {
        wanted.iter().any(|wanted| wanted == &market.market_type)
            && market.odds.iter().any(|odd| odd.label == label)
            && (stake.settlement.is_empty()
                || stake.settlement
                    == if market.settlement.is_empty() {
                        "full_time"
                    } else {
                        &market.settlement
                    })
            && (stake.period.is_empty()
                || stake.period
                    == if market.period.is_empty() {
                        "full_time"
                    } else {
                        &market.period
                    })
    })
}

fn ticket_items(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    capabilities: &Capabilities,
) -> String {
    let Some(market) = find_market(
        match_item,
        market_type,
        &stake.outcome_label,
        stake,
        capabilities,
    ) else {
        return String::new();
    };
    let required = [
        "sport_id",
        "region_id",
        "competition_id",
        "event_id",
        "bet_id",
    ];
    if required.iter().any(|key| {
        market
            .source_context
            .get(*key)
            .is_none_or(|value| value.is_empty())
    }) {
        return String::new();
    }
    let Some(outcome_id) = market
        .outcome_ids
        .get(&stake.outcome_label)
        .filter(|value| !value.is_empty())
    else {
        return String::new();
    };
    let mut values: Vec<Value> = required
        .iter()
        .map(|key| json_number_or_string(&market.source_context[*key]))
        .collect();
    values.push(json_number_or_string(outcome_id));
    json!([values]).to_string()
}

fn json_number_or_string(raw: &str) -> Value {
    if !raw.is_empty() && raw.bytes().all(|byte| byte.is_ascii_digit()) {
        if let Ok(number) = raw.parse::<u64>() {
            return Value::Number(number.into());
        }
    }
    Value::String(raw.to_owned())
}

fn outcome_id(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    capabilities: &Capabilities,
) -> String {
    find_market(
        match_item,
        market_type,
        &stake.outcome_label,
        stake,
        capabilities,
    )
    .and_then(|market| market.outcome_ids.get(&stake.outcome_label))
    .cloned()
    .unwrap_or_default()
}

fn event_values(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    capabilities: &Capabilities,
) -> BTreeMap<String, String> {
    let (home, away) = book_spelling(match_item);
    let region = match_item
        .source_context
        .get("region_name")
        .cloned()
        .unwrap_or_default();
    let competition = match_item
        .source_context
        .get("competition_name")
        .cloned()
        .unwrap_or_default();
    let event_name = match_item
        .source_context
        .get("event_name")
        .filter(|value| !value.is_empty())
        .cloned()
        .unwrap_or_else(|| format!("{home} - {away}"));
    let sport_id = match_item
        .source_context
        .get("sport_id")
        .cloned()
        .unwrap_or_default();
    let region_id = match_item
        .source_context
        .get("region_id")
        .cloned()
        .unwrap_or_default();
    let competition_id = match_item
        .source_context
        .get("competition_id")
        .cloned()
        .unwrap_or_default();
    let competition_key =
        if sport_id.is_empty() || region_id.is_empty() || competition_id.is_empty() {
            String::new()
        } else {
            format!("{sport_id}-{region_id}-{competition_id}")
        };
    BTreeMap::from([
        ("event_id".to_owned(), match_item.event_id.clone()),
        ("betradar_id".to_owned(), match_item.betradar_id.clone()),
        ("match_code".to_owned(), match_item.match_code.clone()),
        // EVLBet's own ``match=`` parameter: the Betradar id once the book has
        // linked one, else the negated book event id (2026-11-28 probe).
        (
            "betradar_or_negative_event_id".to_owned(),
            if match_item.betradar_id.is_empty() {
                if match_item.event_id.is_empty() {
                    String::new()
                } else {
                    format!("-{}", match_item.event_id)
                }
            } else {
                match_item.betradar_id.clone()
            },
        ),
        (
            "outcome_id".to_owned(),
            outcome_id(match_item, stake, market_type, capabilities),
        ),
        ("sport_id".to_owned(), sport_id),
        ("region_id".to_owned(), region_id),
        ("competition_id".to_owned(), competition_id),
        (
            "region".to_owned(),
            percent_encode(&region.replace(' ', "_")),
        ),
        (
            "competition".to_owned(),
            percent_encode(&competition.replace(' ', "_")),
        ),
        ("competition_key".to_owned(), competition_key),
        (
            "event_name".to_owned(),
            percent_encode(&event_name.replace(' ', "_")),
        ),
        (
            "ticket_items".to_owned(),
            percent_encode(&ticket_items(match_item, stake, market_type, capabilities)),
        ),
        ("home".to_owned(), home),
        ("away".to_owned(), away),
        ("query".to_owned(), String::new()),
        ("name".to_owned(), String::new()),
    ])
}

fn prefill_script(
    match_item: &Match,
    stake: &SurebetStake,
    market_type: &str,
    mode: &str,
    route: &Map<String, Value>,
    book_name: &str,
    capabilities: &Capabilities,
) -> (String, String) {
    let available = route
        .get("manual_ticket_prefill")
        .and_then(Value::as_object)
        .is_some_and(|manual| truthy(manual.get("available")));
    if !available || mode != "prematch" || !stake.stake.is_finite() {
        return (String::new(), String::new());
    }
    let Some(market) = find_market(
        match_item,
        market_type,
        &stake.outcome_label,
        stake,
        capabilities,
    ) else {
        return (String::new(), String::new());
    };
    let Some(match_id) = prefill_context(market, "match_id").filter(|value| !value.is_empty())
    else {
        return (String::new(), String::new());
    };
    let Some(market_code) =
        prefill_context(market, "market_code").filter(|value| !value.is_empty())
    else {
        return (String::new(), String::new());
    };
    let aliases: Value = prefill_context(market, "odd_aliases")
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_else(|| Value::Object(Map::new()));
    let alias = aliases
        .get(&stake.outcome_label)
        .filter(|value| truthy(Some(value)))
        .map(|value| value_string(Some(value), ""))
        .unwrap_or_default();
    if alias.is_empty() {
        return (String::new(), String::new());
    }
    let script = r#"(async()=>{
  const res=await fetch('/api/v1/prematch/offer');
  let text=(await res.text()).trim();
  text=text.replace(/^<string[^>]*>/,'').replace(/<\/string>\s*$/,'').trim();
  let data=JSON.parse(text);
  let layers=0;
  while(typeof data==='string' && layers<3){data=JSON.parse(data);layers++;}
  if(!data || !Array.isArray(data.matches)){console.log('__OFFER_SHAPE__',data);alert('__BOOK__: offer shape not recognised');return;}
  const match=data.matches.find(m=>String(m.id)===__MATCH_ID__);
  if(!match){alert('__BOOK__: match not found');return;}
  const market=match.markets.find(m=>String(m.code)===__MARKET_CODE__);
  if(!market){alert('__BOOK__: market not found');return;}
  const odd=market.odds.find(o=>String(o.alias)===__ALIAS__);
  if(!odd){alert('__BOOK__: selection not found');return;}
  const ticket={pairs:[{sportId:match.sportId,matchId:match.id,matchDate:match.matchDate,market,odd,isFix:false,canBet:true}],info:{numberOfPairs:1,totalOdd:odd.value,possiblePayout:0,stakeTax:0,taxedStake:0,possibleWin:0,bonus:0,bonusPercentage:0,winTax:0,taxedWin:0,stake:__STAKE__,systemCombinations:[],selectedCombination:[],fixedPairsNumber:0,systemPairsNumber:0,minCombinations:{numberOfMinimumCombinations:1,pairName:''}},type:0};
  localStorage.setItem('cn-prematch.ticket',JSON.stringify(ticket));
  location.reload();
})()"#;
    let script = script
        .replace(
            "__OFFER_SHAPE__",
            &js_single_quoted_content(&format!("{book_name} offer shape")),
        )
        .replace("__BOOK__", &js_single_quoted_content(book_name))
        .replace("__MATCH_ID__", &python_json_string(&match_id))
        .replace("__MARKET_CODE__", &python_json_string(&market_code))
        .replace("__ALIAS__", &python_json_string(&alias))
        .replace("__STAKE__", &python_json_number(py_round(stake.stake, 2)));
    (
        script,
        format!("Copy {book_name} prefill script (manual, not a link)"),
    )
}

/// Python's json.dumps(float) keeps a decimal point on integral values.
fn python_json_number(value: f64) -> String {
    if value.is_finite() && value.fract() == 0.0 {
        format!("{value:.1}")
    } else {
        value.to_string()
    }
}

/// `json.dumps(str)` from Python: ensure_ascii escapes every non-ASCII code
/// point, including surrogate pairs for characters above the BMP.
fn python_json_string(value: &str) -> String {
    let mut quoted = String::from("\"");
    for character in value.chars() {
        match character {
            '"' => quoted.push_str("\\\""),
            '\\' => quoted.push_str("\\\\"),
            '\u{8}' => quoted.push_str("\\b"),
            '\u{c}' => quoted.push_str("\\f"),
            '\n' => quoted.push_str("\\n"),
            '\r' => quoted.push_str("\\r"),
            '\t' => quoted.push_str("\\t"),
            character if character.is_ascii() && !character.is_control() => quoted.push(character),
            character => {
                let code = u32::from(character);
                if code <= 0xFFFF {
                    quoted.push_str(&format!("\\u{code:04x}"));
                } else {
                    let shifted = code - 0x1_0000;
                    let high = 0xD800 + (shifted >> 10);
                    let low = 0xDC00 + (shifted & 0x3FF);
                    quoted.push_str(&format!("\\u{high:04x}\\u{low:04x}"));
                }
            }
        }
    }
    quoted.push('"');
    quoted
}

fn js_single_quoted_content(value: &str) -> String {
    let mut quoted = String::new();
    for character in value.chars() {
        match character {
            '\\' => quoted.push_str("\\\\"),
            '\'' => quoted.push_str("\\'"),
            '\n' => quoted.push_str("\\n"),
            '\r' => quoted.push_str("\\r"),
            '\u{2028}' => quoted.push_str("\\u2028"),
            '\u{2029}' => quoted.push_str("\\u2029"),
            _ => quoted.push(character),
        }
    }
    quoted
}

fn prefill_context(market: &Market, suffix: &str) -> Option<String> {
    let mut matches = market
        .source_context
        .iter()
        .filter(|(key, _)| key.ends_with(&format!("_{suffix}")) && !key.is_empty())
        .map(|(_, value)| value.clone());
    let first = matches.next()?;
    if matches.next().is_some() {
        return None;
    }
    Some(first)
}

fn market_label(market_type: &str, sport: &str, capabilities: &Capabilities) -> String {
    let Some(spec) = capabilities.market(market_type) else {
        return market_type.to_owned();
    };
    let period_prefix = match spec.period.as_str() {
        "first_half" => "1H ",
        "second_half" => "2H ",
        _ => "",
    };
    match spec.family.as_str() {
        "total" => {
            if let Some(line) = &spec.line {
                // Python's display vocabulary has friendly labels for these
                // three conventional football totals; other admitted lines
                // deliberately keep their declarative market id.
                if matches!(line.as_str(), "1.5" | "2.5" | "3.5") {
                    format!("{period_prefix}O/U {line}")
                } else {
                    market_type.to_owned()
                }
            } else if period_prefix.is_empty() {
                market_type.to_owned()
            } else {
                format!("{period_prefix}O/U")
            }
        }
        "handicap" => {
            if spec.settlement == "full_time" {
                "Asian handicap".to_owned()
            } else {
                market_type.to_owned()
            }
        }
        "cross_partition" => format!("{} + DC", atomic_labels(sport, capabilities).concat()),
        "fixed" => {
            if spec.labels == ["1", "X", "2"] {
                format!("{period_prefix}1X2")
            } else if spec.labels == ["GG", "NG"] {
                "BTTS".to_owned()
            } else {
                market_type.to_owned()
            }
        }
        _ => market_type.to_owned(),
    }
}

fn render_template(template: String, values: &BTreeMap<String, String>) -> String {
    format_template(&template, values).unwrap_or_default()
}

fn format_template(template: &str, values: &BTreeMap<String, String>) -> Option<String> {
    if template.is_empty() {
        return Some(String::new());
    }
    let mut output = String::new();
    let mut chars = template.chars().peekable();
    while let Some(character) = chars.next() {
        match character {
            '{' => {
                if chars.peek() == Some(&'{') {
                    chars.next();
                    output.push('{');
                    continue;
                }
                let mut field = String::new();
                let mut closed = false;
                for next in chars.by_ref() {
                    if next == '}' {
                        closed = true;
                        break;
                    }
                    if next == '{' {
                        return None;
                    }
                    field.push(next);
                }
                if !closed || field.is_empty() {
                    return None;
                }
                let mut pieces = field.splitn(2, '!');
                let name = pieces.next().unwrap_or_default();
                let conversion = pieces.next();
                if conversion.is_some_and(|value| value != "s") || name.contains(':') {
                    return None;
                }
                let value = values.get(name).filter(|value| !value.is_empty())?;
                output.push_str(value);
            }
            '}' => {
                if chars.peek() == Some(&'}') {
                    chars.next();
                    output.push('}');
                } else {
                    return None;
                }
            }
            _ => output.push(character),
        }
    }
    Some(output)
}

fn percent_encode(value: &str) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut encoded = String::with_capacity(value.len());
    for byte in value.as_bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            encoded.push(*byte as char);
        } else {
            encoded.push('%');
            encoded.push(HEX[(byte >> 4) as usize] as char);
            encoded.push(HEX[(byte & 0x0f) as usize] as char);
        }
    }
    encoded
}

fn value<'a>(values: &'a BTreeMap<String, String>, key: &str) -> &'a str {
    values.get(key).map(String::as_str).unwrap_or_default()
}

fn value_string(value: Option<&Value>, default: &str) -> String {
    match value {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Number(number)) => number.to_string(),
        Some(Value::Bool(value)) => {
            if *value {
                "True".to_owned()
            } else {
                "False".to_owned()
            }
        }
        _ => default.to_owned(),
    }
}

fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(value)) => *value,
        Some(Value::Number(number)) => number.as_f64().is_some_and(|number| number != 0.0),
        Some(Value::String(text)) => !text.is_empty(),
        Some(Value::Array(values)) => !values.is_empty(),
        Some(Value::Object(values)) => !values.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::MatchGroup;

    fn config() -> Config {
        Config::load(env!("CARGO_MANIFEST_DIR")).expect("offline config loads")
    }

    fn stake(label: &str, bookmaker: &str) -> SurebetStake {
        serde_json::from_value(json!({
            "bookmaker": bookmaker,
            "outcome_label": label,
            "odds": 3.42,
            "stake": 10.0,
            "potential_return": 34.2
        }))
        .unwrap()
    }

    fn nsoft_match(with_bet_id: bool) -> Match {
        let mut context = serde_json::json!({
            "sport_id": "1",
            "region_id": "104",
            "competition_id": "764",
            "region_name": "Međunarodne klupske",
            "competition_name": "Liga šampiona",
            "event_name": "Shakhtar Donetsk - Sporting",
            "event_id": "6971587"
        });
        if with_bet_id {
            context["bet_id"] = json!("633141222");
        }
        serde_json::from_value(json!({
            "bookmaker": "mdshop",
            "home_team": "Shakhtar Donetsk",
            "away_team": "Sporting",
            "league": "Liga šampiona",
            "event_id": "6971587",
            "match_code": "6971587",
            "source_context": context,
            "markets": [{
                "market_type": "1x2",
                "source_id": "135",
                "source_context": context,
                "outcome_ids": {"1":"1990033033","X":"1990033034","2":"1990033035"},
                "odds": [{"label":"1","value":3.42},{"label":"X","value":3.69},{"label":"2","value":2.10}]
            }]
        }))
        .unwrap()
    }

    fn maxbet_match(with_outcome: bool) -> Match {
        let mut outcome_ids = serde_json::Map::new();
        if with_outcome {
            outcome_ids.insert("1".to_owned(), json!("147294305"));
        }
        serde_json::from_value(json!({
            "bookmaker": "maxbet",
            "home_team": "CD Universitario",
            "away_team": "Herrera FC",
            "league": "Panama 1",
            "event_id": "1027619",
            "markets": [{
                "market_type": "1x2",
                "outcome_ids": outcome_ids,
                "odds": [{"label":"1","value":1.55},{"label":"X","value":3.90},{"label":"2","value":4.80}]
            }]
        }))
        .unwrap()
    }

    fn sportplus_match(with_ids: bool) -> Match {
        let context = if with_ids {
            serde_json::json!({
                "sportplus_match_id": "3314715",
                "sportplus_market_code": "6450000202",
                "sportplus_odd_aliases": "{\"1\":\"1\"}"
            })
        } else {
            serde_json::json!({})
        };
        serde_json::from_value(json!({
            "bookmaker": "sportplus",
            "home_team": "Shakhtar",
            "away_team": "Sporting L.",
            "event_id": "3314715",
            "markets": [{
                "market_type": "1x2",
                "source_context": context,
                "odds": [{"label":"1","value":1.6},{"label":"X","value":4.1},{"label":"2","value":5.0}]
            }]
        }))
        .unwrap()
    }

    #[test]
    fn ticket_fill_is_attached_only_for_a_confirmed_market_proof() {
        let config = config();
        let match_item: Match = serde_json::from_value(json!({
            "bookmaker": "mozzartbet",
            "home_team": "Maccabi Neve",
            "away_team": "Hapoel Migdal",
            "league": "Israel",
            "event_id": "10150577",
            "markets": [{
                "market_type": "1x2",
                "odds": [{"label":"1","value":2.85},{"label":"X","value":3.2},{"label":"2","value":2.6}]
            }]
        }))
        .unwrap();
        let destination = build_destination(
            &match_item,
            &stake("1", "mozzartbet"),
            "1x2",
            "prematch",
            &config,
        );
        let fill = destination.fill.expect("1x2 fill proof is confirmed");
        assert_eq!(
            fill.url,
            "https://www.mozzartbet.ba/sr/kladjenje/sport/1/match/10150577"
        );
        assert!(fill.stake_supported);
        assert_eq!(
            fill.leg.get("book").and_then(Value::as_str),
            Some("mozzartbet")
        );
        assert_eq!(
            fill.leg.get("market_type").and_then(Value::as_str),
            Some("1x2")
        );
        assert_eq!(fill.leg.get("label").and_then(Value::as_str), Some("1"));
        // First-half totals have no fill proof, so the hand-off stays absent.
        let mut half = match_item.clone();
        half.markets[0].market_type = "first_half_ou".to_owned();
        half.markets[0].odds = serde_json::from_value(json!([
            {"label":"Over 1.5","value":2.0},
            {"label":"Under 1.5","value":1.9}
        ]))
        .unwrap();
        assert!(build_destination(
            &half,
            &stake("Over 1.5", "mozzartbet"),
            "first_half_ou",
            "prematch",
            &config,
        )
        .fill
        .is_none());
    }

    #[test]
    fn second_half_market_label_matches_python() {
        let capabilities = config().capabilities;
        assert_eq!(
            market_label("second_half_ou", "football", &capabilities),
            "2H O/U"
        );
        assert_eq!(
            market_label("first_half_ou", "football", &capabilities),
            "1H O/U"
        );
    }

    #[test]
    fn selection_line_preserves_the_book_label() {
        assert_eq!(selection_line("Over 2.5"), "2.5");
        assert_eq!(selection_line("Under 1.5"), "1.5");
        assert_eq!(selection_line("1 -0.5"), "-0.5");
        assert_eq!(selection_line("2 +1"), "+1");
        assert_eq!(selection_line("X"), "");
    }

    #[test]
    fn nsoft_ticket_uses_only_payload_ids_and_dc_can_use_1x2() {
        let config = config();
        let destination = build_destination(
            &nsoft_match(true),
            &stake("1", "mdshop"),
            "1x2",
            "prematch",
            &config,
        );
        assert_eq!(destination.kind, "ticket_filled");
        assert!(destination
            .url
            .contains("ticketItems=%5B%5B1%2C104%2C764%2C6971587%2C633141222%2C1990033033%5D%5D"));
        assert_eq!(destination.identifier_source, "nsoft_ticket_items");
        assert_eq!(destination.selection, "1");
        assert_eq!(destination.market, "1X2");

        let cross = build_destination(
            &nsoft_match(true),
            &stake("1", "mdshop"),
            "double_chance",
            "prematch",
            &config,
        );
        assert_eq!(cross.kind, "ticket_filled");
        assert_eq!(cross.market, "1X2 + DC");
        assert!(cross.url.contains("ticketItems"));
    }

    #[test]
    fn missing_ticket_ids_fall_to_the_confirmed_match_page() {
        let config = config();
        let destination = build_destination(
            &nsoft_match(false),
            &stake("1", "mdshop"),
            "1x2",
            "prematch",
            &config,
        );
        assert_eq!(destination.kind, "match_page");
        assert!(!destination.url.contains("ticketItems"));
        assert!(destination.url.contains("event=6971587"));
        assert!(destination.url.contains("competitionId=1-104-764"));
        assert_eq!(destination.fallback_reason, "ticket parameters missing");
    }

    #[test]
    fn maxbet_ticket_uses_the_outcome_row_id_not_the_type_id() {
        let config = config();
        let destination = build_destination(
            &maxbet_match(true),
            &stake("1", "maxbet"),
            "1x2",
            "prematch",
            &config,
        );
        assert_eq!(destination.kind, "ticket_filled");
        assert_eq!(
            destination.url,
            "https://www.maxbet.ba/ba/sportsbook/match/1027619?outcome=147294305"
        );
        assert_eq!(destination.identifier, "1027619");
        assert!(!destination.ticket_stake_supported);

        let fallback = build_destination(
            &maxbet_match(false),
            &stake("1", "maxbet"),
            "1x2",
            "prematch",
            &config,
        );
        assert_eq!(fallback.kind, "match_page");
        assert_eq!(
            fallback.url,
            "https://www.maxbet.ba/ba/sportsbook/match/1027619"
        );
        assert_eq!(fallback.fallback_reason, "ticket parameters missing");
    }

    #[test]
    fn failed_live_match_route_never_links_a_prematch_id() {
        let config = config();
        let match_item: Match = serde_json::from_value(json!({
            "bookmaker":"mozzartbet","home_team":"Italy U19","away_team":"Romania U19","event_id":"10108850"
        })).unwrap();
        let destination = build_destination(
            &match_item,
            &stake("1", "mozzartbet"),
            "1x2",
            "live",
            &config,
        );
        assert_eq!(destination.kind, "competition");
        assert!(!destination.url.contains("10108850"));
        assert!(destination.fallback_reason.contains("fixture proof"));
    }

    #[test]
    fn ticket_fixture_and_page_proofs_are_independently_required() {
        let config = config();
        let mut coverage = config.file(DESTINATIONS_CONFIG_PATH).unwrap().clone();
        for route in coverage["books"]["mdshop"]["modes"]["prematch"]["routes"]
            .as_array_mut()
            .unwrap()
        {
            if route["kind"] == "ticket_filled" {
                route["proof"]["ticket_confirmed"] = json!(false);
            }
        }
        let destination = build_destination_with_coverage(
            &nsoft_match(true),
            &stake("1", "mdshop"),
            "1x2",
            "prematch",
            &coverage,
            &config.capabilities,
        );
        assert_eq!(destination.kind, "match_page");
        assert!(!destination.url.contains("ticketItems"));
        assert!(destination
            .fallback_reason
            .contains("populated-ticket proof"));

        let mut coverage = config.file(DESTINATIONS_CONFIG_PATH).unwrap().clone();
        for route in coverage["books"]["mozzartbet"]["modes"]["prematch"]["routes"]
            .as_array_mut()
            .unwrap()
        {
            if route["kind"] == "match_page" {
                route["proof"]["fixture_confirmed"] = json!(false);
                route["proof"]["result"] = json!("failed");
            }
        }
        let match_item: Match = serde_json::from_value(json!({"bookmaker":"mozzartbet","home_team":"Shakhtar","away_team":"Sporting","event_id":"10088115"})).unwrap();
        let destination = build_destination_with_coverage(
            &match_item,
            &stake("1", "mozzartbet"),
            "1x2",
            "prematch",
            &coverage,
            &config.capabilities,
        );
        assert_eq!(destination.kind, "competition");
        assert!(!destination.url.contains("10088115"));
        assert!(!destination.label.to_lowercase().contains("match"));
    }

    #[test]
    fn missing_identifier_and_missing_all_proof_produce_visible_search() {
        let config = config();
        let match_item: Match = serde_json::from_value(
            json!({"bookmaker":"mozzartbet","home_team":"Shakhtar","away_team":"Sporting"}),
        )
        .unwrap();
        let destination = build_destination(
            &match_item,
            &stake("1", "mozzartbet"),
            "1x2",
            "prematch",
            &config,
        );
        assert_eq!(destination.kind, "competition");
        assert!(!destination.url.contains("match/"));
        assert_eq!(destination.identifier_source, "teams");

        let empty = json!({});
        let destination = build_destination_with_coverage(
            &match_item,
            &stake("1", "mozzartbet"),
            "1x2",
            "prematch",
            &empty,
            &config.capabilities,
        );
        assert_eq!(destination.kind, "search");
        assert!(destination.url.is_empty());
        assert_eq!(destination.search_text, "Shakhtar Sporting");
        assert_eq!(
            destination.fallback_reason,
            "no recorded route for this book and mode"
        );
    }

    #[test]
    fn search_urls_require_page_proof_and_encode_the_book_spelling() {
        let config = config();
        let coverage = json!({"books":{"custom":{"name":"Custom","modes":{"prematch":{"routes":[
            {"kind":"search","search_text_template":"{home} {away}","url_template":"https://example.test/?q={query}","label":"Find {text}","proof":{"result":"confirmed","page_confirmed":true,"checked_at":"2026-11-03"}},
            {"kind":"competition","url":"https://example.test/league","proof":{"result":"failed","page_confirmed":false}}
        ]}}}}});
        let match_item: Match = serde_json::from_value(json!({"bookmaker":"custom","home_team":"Češka","away_team":"Nizozemska","home_team_source":"Češka","away_team_source":"Nizozemska"})).unwrap();
        let destination = build_destination_with_coverage(
            &match_item,
            &stake("1", "custom"),
            "1x2",
            "prematch",
            &coverage,
            &config.capabilities,
        );
        assert_eq!(destination.kind, "search");
        assert_eq!(
            destination.url,
            "https://example.test/?q=%C4%8Ce%C5%A1ka%20Nizozemska"
        );
        assert_eq!(destination.label, "Find Češka Nizozemska");
        assert_eq!(destination.proof_checked_at, "2026-11-03");
    }

    #[test]
    fn python_json_strings_escape_non_ascii_for_the_manual_ticket_script() {
        assert_eq!(python_json_string("Više"), "\"Vi\\u0161e\"");
        assert_eq!(python_json_string("a\"b\\c\n"), "\"a\\\"b\\\\c\\n\"");
        assert_eq!(python_json_number(10.0), "10.0");
        assert_eq!(python_json_number(37.43), "37.43");
    }

    #[test]
    fn sportplus_prefill_is_manual_prematch_only_and_uses_payload_ids() {
        let config = config();
        let destination = build_destination(
            &sportplus_match(true),
            &stake("1", "sportplus"),
            "1x2",
            "prematch",
            &config,
        );
        assert_eq!(destination.kind, "competition");
        assert_eq!(destination.url, "https://www.sportplus.ba/prematch/betting");
        assert!(destination
            .ticket_script
            .contains("localStorage.setItem('cn-prematch.ticket'"));
        assert!(destination.ticket_script.contains("\"3314715\""));
        assert!(destination.ticket_script.contains("\"6450000202\""));
        assert!(destination.ticket_script.contains("stake:10.0"));
        assert!(destination
            .ticket_script_label
            .contains("manual, not a link"));

        let live = build_destination(
            &sportplus_match(true),
            &stake("1", "sportplus"),
            "1x2",
            "live",
            &config,
        );
        assert_eq!(live.kind, "competition");
        assert!(live.ticket_script.is_empty());
        let missing = build_destination(
            &sportplus_match(false),
            &stake("1", "sportplus"),
            "1x2",
            "prematch",
            &config,
        );
        assert!(missing.ticket_script.is_empty());
    }

    #[test]
    fn mode_falls_back_to_prematch_only_when_the_mode_entry_is_absent() {
        let config = config();
        let coverage = json!({"books":{"custom":{"name":"Custom","modes":{"prematch":{"routes":[
            {"kind":"match_page","url_template":"https://example.test/{event_id}","proof":{"result":"confirmed","fixture_confirmed":true}}
        ]}}}}});
        let match_item: Match = serde_json::from_value(
            json!({"bookmaker":"custom","home_team":"Home","away_team":"Away","event_id":"42"}),
        )
        .unwrap();
        let destination = build_destination_with_coverage(
            &match_item,
            &stake("1", "custom"),
            "1x2",
            "live",
            &coverage,
            &config.capabilities,
        );
        assert_eq!(destination.kind, "match_page");
        assert_eq!(destination.url, "https://example.test/42");
    }

    #[test]
    fn attach_destinations_sets_exact_leg_identity_without_gate_side_effects() {
        let config = config();
        let mut match_item = nsoft_match(true);
        match_item.markets[0].settlement = "full_time".to_owned();
        match_item.markets[0].period = "full_time".to_owned();
        let group: MatchGroup = serde_json::from_value(json!({
            "canonical_home":"Shakhtar Donetsk","canonical_away":"Sporting","status":"verified","matches":[match_item]
        })).unwrap();
        let mut surebet: Surebet = serde_json::from_value(json!({
            "id":"abc12345","home_team":"Shakhtar Donetsk","away_team":"Sporting","market_type":"1x2",
            "profit_percent":1.0,"total_margin":0.99,"found_at":"2026-11-03T13:00:00",
            "stakes":[{"bookmaker":"mdshop","outcome_label":"1","odds":3.42,"stake":10.0,"potential_return":34.2}]
        })).unwrap();
        assert_eq!(
            attach_destinations(&mut surebet, &group, "prematch", &config),
            1
        );
        assert_eq!(
            surebet.stakes[0].destination.as_ref().unwrap().kind,
            "ticket_filled"
        );
        assert_eq!(surebet.stakes[0].settlement, "full_time");
        assert_eq!(surebet.stakes[0].period, "full_time");
        assert_eq!(group.status, "verified");
        assert!(!group.matches[0].deep_link_verified);
    }

    #[test]
    fn every_declared_book_gets_an_honest_nonempty_destination() {
        let config = config();
        for bookmaker in config.capabilities.books.keys() {
            let match_item: Match = serde_json::from_value(json!({
                "bookmaker":bookmaker,"home_team":"Home","away_team":"Away","event_id":"12345","match_code":"12345"
            })).unwrap();
            let destination = build_destination(
                &match_item,
                &stake("1", bookmaker),
                "1x2",
                "prematch",
                &config,
            );
            assert!(matches!(
                destination.kind.as_str(),
                "ticket_filled" | "match_page" | "search" | "competition"
            ));
            assert!(!destination.label.is_empty(), "{bookmaker}");
        }
    }

    #[test]
    fn malformed_templates_and_ambiguous_prefill_context_fail_closed() {
        assert_eq!(
            format_template(
                "{{home}} {home}",
                &BTreeMap::from([("home".to_owned(), "A".to_owned())])
            ),
            Some("{home} A".to_owned())
        );
        assert_eq!(format_template("{missing}", &BTreeMap::new()), None);
        assert_eq!(
            format_template(
                "{home",
                &BTreeMap::from([("home".to_owned(), "A".to_owned())])
            ),
            None
        );
        assert_eq!(percent_encode("a b/č"), "a%20b%2F%C4%8D");
    }
}
