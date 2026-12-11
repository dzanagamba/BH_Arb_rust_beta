//! Sport identity for the football-only scanner.
//!
//! Ported from `engine/sports.py`. Football is the only sport priced
//! (basketball and tennis were removed 2026-12-11). Unknown feed labels
//! fail closed to the empty sport key; they are never guessed from a team
//! or competition name. Settlement remains part of market identity.

use crate::name_identity::collapse_whitespace;
use unicode_casefold::UnicodeCaseFold;

pub const FOOTBALL: &str = "football";

/// Book feed names mapped to canonical sport keys, in Python declaration
/// order.  A name absent from this table is not football.
pub const SPORT_ALIASES: &[(&str, &str)] = &[
    ("football", FOOTBALL),
    ("soccer", FOOTBALL),
    ("fudbal", FOOTBALL),
    ("nogomet", FOOTBALL),
];

/// Map a feed's sport label to its canonical key, or `""` when unknown.
///
/// This is full Unicode casefold, underscore-to-space folding and Python-like
/// whitespace collapse, matching both the Python helper and the capabilities
/// alias lookup.
pub fn normalize_sport(value: &str) -> String {
    let folded: String = value.chars().case_fold().collect();
    let text = collapse_whitespace(&folded.replace('_', " "));
    SPORT_ALIASES
        .iter()
        .find_map(|(alias, canonical)| (*alias == text).then_some((*canonical).to_owned()))
        .unwrap_or_default()
}

/// The settlement every football market prices under.
pub fn settlement_for(_sport: &str, _market_type: &str) -> &'static str {
    "full_time"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sport_aliases_fold_case_underscores_and_whitespace() {
        assert_eq!(normalize_sport("FOOTBALL"), FOOTBALL);
        assert_eq!(normalize_sport("  Fudbal\t"), FOOTBALL);
        assert_eq!(normalize_sport("nogomet"), FOOTBALL);
        assert_eq!(normalize_sport("soccer"), FOOTBALL);
    }

    #[test]
    fn unknown_sport_fails_safe() {
        assert_eq!(normalize_sport("rugby"), "");
        assert_eq!(normalize_sport("basketball"), "");
        assert_eq!(normalize_sport("tennis"), "");
        assert_eq!(normalize_sport(""), "");
        assert_eq!(settlement_for("rugby", "1x2"), "full_time");
        assert_eq!(settlement_for("", "total"), "full_time");
    }
}
