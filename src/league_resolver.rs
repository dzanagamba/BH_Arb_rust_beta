//! Resolve ambiguous league labels from accepted team-set fingerprints.

use crate::config::Config;
use crate::evidence::MappingLedger;
use crate::normalizer::TeamNormalizer;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

const GENERIC_LEAGUES: &[&str] = &[
    "football",
    "fudbal",
    "soccer",
    "unknown_league",
    "",
    "2.liga",
    "2. liga",
    "3.liga",
    "3. liga",
    "kup",
    "klubovi",
    "1.liga",
    "1. liga",
    "superliga",
    "super liga",
    "prijateljske",
    "prijateljske utakmice",
    "prijateljske klubske",
    "world club friendly",
    "club friendly",
    "klubovi prijateljski",
    "elitne prijateljske",
    "friendlies",
    "premier liga",
    "premijer liga",
    "premier league",
    "bundesliga",
    "prva liga",
    "vtora liga",
];

pub struct LeagueResolver<'a> {
    ledger: Option<&'a MappingLedger>,
    normalizer: TeamNormalizer,
    team_cache: BTreeMap<String, BTreeSet<String>>,
}

impl<'a> LeagueResolver<'a> {
    pub fn new(ledger: &'a MappingLedger) -> Self {
        let config = bundled_config();
        Self::with_config(ledger, &config)
    }

    pub fn with_config(ledger: &'a MappingLedger, config: &Config) -> Self {
        Self {
            ledger: Some(ledger),
            normalizer: TeamNormalizer::new(config),
            team_cache: BTreeMap::new(),
        }
    }

    pub fn empty() -> Self {
        let config = bundled_config();
        Self {
            ledger: None,
            normalizer: TeamNormalizer::new(&config),
            team_cache: BTreeMap::new(),
        }
    }

    pub fn with_normalizer(mut self, normalizer: TeamNormalizer) -> Self {
        self.normalizer = normalizer;
        self.team_cache.clear();
        self
    }

    pub fn teams_for(&mut self, league: &str) -> BTreeSet<String> {
        self.teams_for_at(league, crate::evidence::now_epoch())
    }

    pub fn teams_for_at(&mut self, league: &str, now: f64) -> BTreeSet<String> {
        if self.ledger.is_none() || league.is_empty() {
            return BTreeSet::new();
        }
        if let Some(cached) = self.team_cache.get(league) {
            return cached.clone();
        }
        let mut teams = BTreeSet::new();
        let claim = self
            .ledger
            .and_then(|ledger| ledger.get("league_fingerprint", league))
            .filter(|claim| claim.is_authoritative_at(now));
        if let Some(claim) = claim {
            for item in &claim.evidence {
                if let Some(raw) = item.detail.get("teams").and_then(Value::as_array) {
                    for team in raw {
                        teams.insert(self.normalizer.normalize_team(&python_str(team)));
                    }
                }
            }
            // Python caches only a claim it actually read.  A missing or stale
            // claim must be reconsidered if the ledger later changes.
            self.team_cache.insert(league.to_owned(), teams.clone());
        }
        teams
    }

    pub fn same_competition(
        &mut self,
        left_league: &str,
        right_league: &str,
        home: &str,
        away: &str,
    ) -> bool {
        self.same_competition_at(
            left_league,
            right_league,
            home,
            away,
            crate::evidence::now_epoch(),
        )
    }

    pub fn same_competition_at(
        &mut self,
        left_league: &str,
        right_league: &str,
        home: &str,
        away: &str,
        now: f64,
    ) -> bool {
        let left = self.teams_for_at(left_league, now);
        let right = self.teams_for_at(right_league, now);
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
            // Equal sets prove a competition pairing only when one label is
            // generic.  Two arbitrary equal sets still need a name claim.
            return is_generic(left_league) != is_generic(right_league);
        }
        let (smaller, larger) = if left.len() < right.len() {
            (&left, &right)
        } else {
            (&right, &left)
        };
        smaller != larger && smaller.is_subset(larger)
    }
}

fn bundled_config() -> Config {
    Config::load(env!("CARGO_MANIFEST_DIR")).unwrap_or_else(|error| Config {
        root: env!("CARGO_MANIFEST_DIR").into(),
        capabilities: serde_json::from_str(include_str!("../config/engine_capabilities.json"))
            .expect("bundled capabilities"),
        files: BTreeMap::new(),
        errors: vec![error],
        deeplink_override: None,
    })
}

fn is_generic(league: &str) -> bool {
    GENERIC_LEAGUES.contains(&league)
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
    use crate::evidence::Evidence;

    fn fingerprint(ledger: &mut MappingLedger, league: &str, teams: &[&str], now: f64) {
        let mut detail = serde_json::Map::new();
        detail.insert(
            "teams".into(),
            Value::Array(
                teams
                    .iter()
                    .map(|team| Value::String((*team).into()))
                    .collect(),
            ),
        );
        let evidence = Evidence::new("league_fingerprint").with_detail(detail);
        ledger
            .accept_at("league_fingerprint", league, &[evidence], "teams", now)
            .unwrap();
    }

    #[test]
    fn a_specific_subset_resolves_only_its_fixture() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        fingerprint(
            &mut ledger,
            "serija a",
            &["alpha", "beta", "gamma", "delta", "epsilon", "zeta"],
            now,
        );
        fingerprint(
            &mut ledger,
            "serie_a",
            &["alpha", "beta", "gamma", "delta"],
            now,
        );
        fingerprint(&mut ledger, "brazil_serie_a", &["epsilon", "zeta"], now);
        let mut resolver = LeagueResolver::new(&ledger);
        let left_teams = resolver.teams_for_at("serija a", now);
        let right_teams = resolver.teams_for_at("serie_a", now);
        let fixture = BTreeSet::from([
            resolver.normalizer.normalize_team("Alpha"),
            resolver.normalizer.normalize_team("Beta"),
        ]);
        assert!(
            resolver.same_competition_at("serija a", "serie_a", "Alpha", "Beta", now),
            "left={left_teams:?} right={right_teams:?} fixture={fixture:?}"
        );
        assert!(!resolver.same_competition_at("serija a", "brazil_serie_a", "Alpha", "Beta", now));
        assert!(resolver.same_competition_at("serija a", "brazil_serie_a", "Epsilon", "Zeta", now));
    }

    #[test]
    fn equal_sets_require_one_generic_name() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        fingerprint(&mut ledger, "bundesliga", &["mainz", "bayern"], now);
        fingerprint(
            &mut ledger,
            "deutschland, bundesliga",
            &["mainz", "bayern"],
            now,
        );
        fingerprint(&mut ledger, "other", &["mainz", "bayern"], now);
        let mut resolver = LeagueResolver::new(&ledger);
        assert!(resolver.same_competition_at(
            "bundesliga",
            "deutschland, bundesliga",
            "Mainz",
            "Bayern",
            now
        ));
        assert!(!resolver.same_competition_at(
            "deutschland, bundesliga",
            "other",
            "Mainz",
            "Bayern",
            now
        ));
        assert!(!resolver.same_competition_at(
            "bundesliga",
            "deutschland, bundesliga",
            "Alpha",
            "Beta",
            now
        ));
    }

    #[test]
    fn stale_fingerprints_do_not_resolve() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        fingerprint(&mut ledger, "a", &["alpha", "beta"], now);
        ledger.get_mut("league_fingerprint", "a").unwrap().last_seen = "2020-01-01T00:00:00".into();
        let mut resolver = LeagueResolver::new(&ledger);
        assert!(!resolver.same_competition_at("a", "a", "alpha", "beta", now));
    }
}
