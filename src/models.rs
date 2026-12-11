use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::BTreeMap;

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct OddsValue {
    pub label: String,
    pub value: f64,
    #[serde(default)]
    pub source_updated_at: Option<String>,
    /// When the book says it last changed this price; display only, no guard
    /// reads it (B1). Copied verbatim to the leg that priced it.
    #[serde(default)]
    pub price_changed_at: Option<String>,
    #[serde(default)]
    pub stale_price: bool,
    #[serde(default)]
    pub stale_reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Market {
    pub market_type: String,
    pub odds: Vec<OddsValue>,
    #[serde(default)]
    pub source_id: String,
    #[serde(default)]
    pub source_context: BTreeMap<String, String>,
    #[serde(default)]
    pub outcome_ids: BTreeMap<String, String>,
    #[serde(default = "default_settlement")]
    pub settlement: String,
    #[serde(default = "default_period")]
    pub period: String,
    #[serde(default)]
    pub source_updated_at: Option<String>,
    #[serde(default)]
    pub stale_price: bool,
    #[serde(default)]
    pub stale_reason: String,
}

fn default_settlement() -> String {
    "full_time".to_owned()
}

fn default_period() -> String {
    "full_time".to_owned()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Match {
    pub bookmaker: String,
    #[serde(default = "default_sport")]
    pub sport: String,
    pub home_team: String,
    pub away_team: String,
    #[serde(default)]
    pub home_team_normalized: String,
    #[serde(default)]
    pub away_team_normalized: String,
    #[serde(default)]
    pub home_team_source: String,
    #[serde(default)]
    pub away_team_source: String,
    #[serde(default)]
    pub league: String,
    #[serde(default)]
    pub league_normalized: String,
    #[serde(default)]
    pub country: String,
    #[serde(default)]
    pub country_normalized: String,
    #[serde(default)]
    pub kickoff: Option<String>,
    #[serde(default)]
    pub markets: Vec<Market>,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub match_code: String,
    #[serde(default)]
    pub event_id: String,
    #[serde(default)]
    pub betradar_id: String,
    #[serde(default)]
    pub leg: String,
    #[serde(default)]
    pub source_context: BTreeMap<String, String>,
    #[serde(default)]
    pub deep_link_verified: bool,
    #[serde(default)]
    pub category_tags: Vec<String>,
    #[serde(default)]
    pub is_swapped: bool,
    #[serde(default)]
    pub is_live: bool,
    #[serde(default)]
    pub fetched_at: Option<String>,
    #[serde(default)]
    pub source_updated_at: Option<String>,
}

fn default_sport() -> String {
    "football".to_owned()
}

impl Match {
    /// This listing without its markets.
    ///
    /// Identity work (mapping learning, canonicalization) looks only at the
    /// listing header, and a listing's markets are most of its bytes: cloning
    /// them and then clearing the vector dominates that pass.  Keep this in
    /// step with the struct; `without_markets_matches_clone_minus_markets`
    /// fails if a field is missed.
    pub fn without_markets(&self) -> Match {
        Match {
            bookmaker: self.bookmaker.clone(),
            sport: self.sport.clone(),
            home_team: self.home_team.clone(),
            away_team: self.away_team.clone(),
            home_team_normalized: self.home_team_normalized.clone(),
            away_team_normalized: self.away_team_normalized.clone(),
            home_team_source: self.home_team_source.clone(),
            away_team_source: self.away_team_source.clone(),
            league: self.league.clone(),
            league_normalized: self.league_normalized.clone(),
            country: self.country.clone(),
            country_normalized: self.country_normalized.clone(),
            kickoff: self.kickoff.clone(),
            markets: Vec::new(),
            url: self.url.clone(),
            match_code: self.match_code.clone(),
            event_id: self.event_id.clone(),
            betradar_id: self.betradar_id.clone(),
            leg: self.leg.clone(),
            source_context: self.source_context.clone(),
            deep_link_verified: self.deep_link_verified,
            category_tags: self.category_tags.clone(),
            is_swapped: self.is_swapped,
            is_live: self.is_live,
            fetched_at: self.fetched_at.clone(),
            source_updated_at: self.source_updated_at.clone(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct MatchEvidence {
    pub rule: String,
    pub source: String,
    #[serde(default)]
    pub confidence: f64,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub league_pair: Vec<String>,
    #[serde(default)]
    pub kickoff_delta_minutes: Option<f64>,
    #[serde(default)]
    pub allowlist_entries: Vec<String>,
    #[serde(default)]
    pub evidence_keys: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct MatchGroup {
    pub canonical_home: String,
    pub canonical_away: String,
    #[serde(default = "default_sport")]
    pub sport: String,
    #[serde(default)]
    pub league: String,
    #[serde(default)]
    pub kickoff: Option<String>,
    #[serde(default)]
    pub matches: Vec<Match>,
    #[serde(default = "default_suggested")]
    pub status: String,
    #[serde(default)]
    pub evidence: Vec<MatchEvidence>,
}

fn default_suggested() -> String {
    "suggested".to_owned()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TicketFill {
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub stake_supported: bool,
    #[serde(default)]
    pub leg: Map<String, Value>,
    #[serde(default)]
    pub proof_checked_at: String,
    #[serde(default)]
    pub proof_summary: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct LegDestination {
    pub kind: String,
    pub label: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub search_text: String,
    #[serde(default)]
    pub identifier: String,
    #[serde(default)]
    pub identifier_source: String,
    #[serde(default)]
    pub selection: String,
    #[serde(default)]
    pub line: String,
    #[serde(default)]
    pub market: String,
    #[serde(default)]
    pub proof_checked_at: String,
    #[serde(default)]
    pub proof_summary: String,
    #[serde(default)]
    pub fallback_reason: String,
    #[serde(default)]
    pub ticket_stake_supported: bool,
    #[serde(default)]
    pub ticket_script: String,
    #[serde(default)]
    pub ticket_script_label: String,
    #[serde(default)]
    pub fill: Option<TicketFill>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SurebetStake {
    pub bookmaker: String,
    pub outcome_label: String,
    pub odds: f64,
    pub stake: f64,
    pub potential_return: f64,
    #[serde(default)]
    pub market_type: String,
    #[serde(default)]
    pub selection: String,
    #[serde(default)]
    pub line: String,
    #[serde(default)]
    pub settlement: String,
    #[serde(default)]
    pub period: String,
    #[serde(default)]
    pub fetched_at: Option<String>,
    #[serde(default)]
    pub source_updated_at: Option<String>,
    #[serde(default)]
    pub price_changed_at: Option<String>,
    #[serde(default)]
    pub destination: Option<LegDestination>,
    #[serde(default)]
    pub event_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct RoundingSummary {
    pub stake_total: f64,
    pub exact_return: f64,
    pub exact_profit: f64,
    pub exact_profit_percent: f64,
    pub worst_case_return: f64,
    #[serde(default)]
    pub settlement_shortfall: f64,
    pub realized_profit: f64,
    pub realized_profit_percent: f64,
    pub rounding_loss: f64,
    #[serde(default = "default_exact")]
    pub rounding: String,
}

fn default_exact() -> String {
    "exact".to_owned()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Surebet {
    pub id: String,
    #[serde(default = "default_sport")]
    pub sport: String,
    pub home_team: String,
    pub away_team: String,
    #[serde(default)]
    pub league: String,
    #[serde(default)]
    pub kickoff: Option<String>,
    pub market_type: String,
    pub profit_percent: f64,
    pub total_margin: f64,
    #[serde(default)]
    pub raw_margin: f64,
    #[serde(default)]
    pub realized: Option<RoundingSummary>,
    pub stakes: Vec<SurebetStake>,
    #[serde(default)]
    pub listings: BTreeMap<String, Map<String, Value>>,
    #[serde(default)]
    pub evidence: Vec<String>,
    #[serde(default)]
    pub event_key: String,
    #[serde(default)]
    pub odds_fetched_at: Option<String>,
    #[serde(default)]
    pub odds_source_updated_at: Option<String>,
    pub found_at: String,
    #[serde(default)]
    pub first_seen_at: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PairSide {
    pub bookmaker: String,
    #[serde(default)]
    pub event_ref: String,
    pub home_team: String,
    pub away_team: String,
    #[serde(default)]
    pub league: String,
    #[serde(default)]
    pub league_normalized: String,
    #[serde(default)]
    pub link_verified: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TeamPositionPair {
    pub position: String,
    pub team_a: String,
    pub team_b: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct RemediationProposal {
    pub kind: String,
    pub entry: String,
    pub left: String,
    pub right: String,
    #[serde(default)]
    pub confidence: f64,
    #[serde(default = "default_absent")]
    pub ledger_status: String,
    #[serde(default)]
    pub ledger_confidence: f64,
    #[serde(default)]
    pub ledger_evidence: Vec<String>,
    #[serde(default = "default_true")]
    pub proposal_only: bool,
    #[serde(default)]
    pub applied: bool,
}

fn default_absent() -> String {
    "absent".to_owned()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CandidateRemediation {
    #[serde(default = "default_none")]
    pub action: String,
    #[serde(default)]
    pub closeable: bool,
    #[serde(default)]
    pub gate_reasons: Vec<String>,
    #[serde(default)]
    pub proposals: Vec<RemediationProposal>,
    #[serde(default = "default_proposal")]
    pub label: String,
    #[serde(default)]
    pub notes: Vec<String>,
}

fn default_none() -> String {
    "none".to_owned()
}

fn default_proposal() -> String {
    "proposal".to_owned()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CandidateReview {
    pub id: String,
    pub home_team: String,
    pub away_team: String,
    pub league: String,
    #[serde(default)]
    pub kickoff: Option<String>,
    #[serde(default)]
    pub bookmakers: Vec<String>,
    #[serde(default)]
    pub side_a: Option<PairSide>,
    #[serde(default)]
    pub side_b: Option<PairSide>,
    #[serde(default)]
    pub team_positions: Vec<TeamPositionPair>,
    #[serde(default)]
    pub alias_actionable: bool,
    #[serde(default)]
    pub link_blocked: bool,
    #[serde(default)]
    pub rule_rejections: Vec<String>,
    #[serde(default)]
    pub remediation: Option<CandidateRemediation>,
    #[serde(default = "default_pending")]
    pub status: String,
    pub created_at: String,
    #[serde(default)]
    pub resolved_at: Option<String>,
    #[serde(default)]
    pub resolved_by: String,
}

fn default_pending() -> String {
    "pending".to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn without_markets_matches_clone_minus_markets() {
        // Every field carries a non-default value, so a field this method
        // forgets fails the comparison instead of silently defaulting.
        let row: Match = serde_json::from_value(json!({
            "bookmaker": "mbet",
            "sport": "other_sport",
            "home_team": "Home",
            "away_team": "Away",
            "home_team_normalized": "home",
            "away_team_normalized": "away",
            "home_team_source": "Home Src",
            "away_team_source": "Away Src",
            "league": "League",
            "league_normalized": "league",
            "country": "BA",
            "country_normalized": "ba",
            "kickoff": "2026-11-28T18:00:00",
            "markets": [{
                "market_type": "1x2",
                "odds": [{"label": "1", "value": 2.0}]
            }],
            "url": "https://example.test/event",
            "match_code": "code-1",
            "event_id": "event-1",
            "betradar_id": "br-1",
            "leg": "leg-1",
            "source_context": {"feed": "primary"},
            "deep_link_verified": true,
            "category_tags": ["Reserve"],
            "is_swapped": true,
            "is_live": true,
            "fetched_at": "2026-11-28T17:59:00",
            "source_updated_at": "2026-11-28T17:58:00"
        }))
        .unwrap();
        let mut expected = row.clone();
        expected.markets.clear();
        assert_eq!(row.without_markets(), expected);
        assert_eq!(row.without_markets().markets.len(), 0);
    }
}
