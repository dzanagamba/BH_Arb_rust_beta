//! Sport identity and sport-specific name cleaning.
//!
//! Ported from `engine/sports.py`.  Unknown feed labels fail closed to the
//! empty sport key; they are never guessed from a team or competition name.
//! Settlement remains part of market identity.

use crate::name_identity::{collapse_whitespace, is_python_whitespace, nfkd_casefold};
use fancy_regex::Regex;
use std::collections::BTreeSet;
use std::sync::LazyLock;
use unicode_casefold::UnicodeCaseFold;
use unicode_normalization::char::is_combining_mark;

pub const FOOTBALL: &str = "football";
pub const BASKETBALL: &str = "basketball";
pub const TENNIS: &str = "tennis";
pub const ICE_HOCKEY: &str = "ice_hockey";

/// Book feed names mapped to canonical sport keys, in Python declaration
/// order.  A name absent from this table is not implemented.
pub const SPORT_ALIASES: &[(&str, &str)] = &[
    ("football", FOOTBALL),
    ("soccer", FOOTBALL),
    ("fudbal", FOOTBALL),
    ("nogomet", FOOTBALL),
    ("basketball", BASKETBALL),
    ("kosarka", BASKETBALL),
    ("košarka", BASKETBALL),
    ("tennis", TENNIS),
    ("tenis", TENNIS),
    ("ice_hockey", ICE_HOCKEY),
    ("ice hockey", ICE_HOCKEY),
    ("hockey", ICE_HOCKEY),
    ("hokej", ICE_HOCKEY),
];

/// Canonical market families and settlement for one implemented sport.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SportSpec {
    pub key: &'static str,
    pub label: &'static str,
    pub moneyline: &'static str,
    pub moneyline_labels: &'static [&'static str],
    pub handicap: &'static str,
    pub total: &'static str,
    pub moneyline_settlement: &'static str,
    pub handicap_settlement: &'static str,
    pub total_settlement: &'static str,
    pub markets: &'static [&'static str],
}

impl SportSpec {
    /// The explicit families, or the three canonical families when a custom
    /// spec leaves `markets` empty (the Python dataclass fallback).
    pub fn families(&self) -> Vec<&'static str> {
        if self.markets.is_empty() {
            vec![self.moneyline, self.handicap, self.total]
        } else {
            self.markets.to_vec()
        }
    }
}

pub const SPORT_SPECS: &[SportSpec] = &[
    SportSpec {
        key: BASKETBALL,
        label: "Basketball",
        moneyline: "moneyline",
        moneyline_labels: &["1", "2"],
        handicap: "handicap",
        total: "total",
        moneyline_settlement: "full_time_incl_ot",
        handicap_settlement: "regulation",
        total_settlement: "regulation",
        markets: &["moneyline", "handicap", "total"],
    },
    SportSpec {
        key: TENNIS,
        label: "Tennis",
        moneyline: "moneyline",
        moneyline_labels: &["1", "2"],
        handicap: "handicap",
        total: "total",
        moneyline_settlement: "full_match",
        handicap_settlement: "full_match",
        total_settlement: "full_match",
        markets: &["moneyline", "handicap", "total"],
    },
    SportSpec {
        key: ICE_HOCKEY,
        label: "Ice hockey",
        moneyline: "moneyline_3way",
        moneyline_labels: &["1", "X", "2"],
        handicap: "handicap",
        total: "total",
        moneyline_settlement: "regulation",
        handicap_settlement: "regulation",
        total_settlement: "regulation",
        markets: &["moneyline_3way", "handicap", "total"],
    },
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

/// Look up a non-football sport specification.  Football deliberately uses
/// the market registry and therefore has no `SportSpec` entry here.
pub fn spec_for(sport: &str) -> Option<&'static SportSpec> {
    SPORT_SPECS.iter().find(|spec| spec.key == sport)
}

/// Display a canonical sport key.  Unknown keys retain the Python fallback of
/// replacing underscores and title-casing the result rather than guessing a
/// supported sport.
pub fn display_name(sport: &str) -> String {
    if let Some(spec) = spec_for(sport) {
        return spec.label.to_owned();
    }
    python_title(&sport.replace('_', " "))
}

fn is_titlecase_char(ch: char) -> bool {
    let original = ch.to_string();
    let lower = ch.to_lowercase().to_string();
    let upper = ch.to_uppercase().to_string();
    lower != original && upper != original && lower != upper
}

fn is_cased(ch: char) -> bool {
    ch.is_lowercase() || ch.is_uppercase() || is_titlecase_char(ch)
}

fn title_mapping(ch: char) -> String {
    let code = ch as u32;
    match ch {
        'ß' => return "Ss".to_owned(),
        '\u{1c4}'..='\u{1c9}' | '\u{1ca}'..='\u{1cc}' | '\u{1f1}'..='\u{1f3}' => {
            let title_code = if ch.is_lowercase() {
                code - 1
            } else if ch.is_uppercase() {
                code + 1
            } else {
                code
            };
            return char::from_u32(title_code)
                .expect("the titlecase successor is valid")
                .to_string();
        }
        '\u{587}' => return "Եւ".to_owned(),
        '\u{10d0}'..='\u{10fa}' | '\u{10fd}'..='\u{10ff}' => return ch.to_string(),
        '\u{1f80}'..='\u{1faf}' => {
            return char::from_u32(if ch.is_lowercase() { code + 8 } else { code })
                .expect("the Greek titlecase successor is valid")
                .to_string();
        }
        '\u{1fb2}' => return "Ὰͅ".to_owned(),
        '\u{1fb3}' => return "ᾼ".to_owned(),
        '\u{1fb4}' => return "Άͅ".to_owned(),
        '\u{1fb7}' => return "ᾼ͂".to_owned(),
        '\u{1fbc}' => return "ᾼ".to_owned(),
        '\u{1fc2}' => return "Ὴͅ".to_owned(),
        '\u{1fc3}' => return "ῌ".to_owned(),
        '\u{1fc4}' => return "Ήͅ".to_owned(),
        '\u{1fc7}' => return "ῌ͂".to_owned(),
        '\u{1fcc}' => return "ῌ".to_owned(),
        '\u{1ff2}' => return "Ὼͅ".to_owned(),
        '\u{1ff3}' => return "ῼ".to_owned(),
        '\u{1ff4}' => return "Ώͅ".to_owned(),
        '\u{1ff7}' => return "ῼ͂".to_owned(),
        '\u{1ffc}' => return "ῼ".to_owned(),
        '\u{fb00}' => return "Ff".to_owned(),
        '\u{fb01}' => return "Fi".to_owned(),
        '\u{fb02}' => return "Fl".to_owned(),
        '\u{fb03}' => return "Ffi".to_owned(),
        '\u{fb04}' => return "Ffl".to_owned(),
        '\u{fb05}' | '\u{fb06}' => return "St".to_owned(),
        '\u{fb13}' => return "Մն".to_owned(),
        '\u{fb14}' => return "Մե".to_owned(),
        '\u{fb15}' => return "Մի".to_owned(),
        '\u{fb16}' => return "Վն".to_owned(),
        '\u{fb17}' => return "Մխ".to_owned(),
        _ => {}
    }
    ch.to_uppercase().collect()
}

fn is_case_ignorable(ch: char) -> bool {
    is_combining_mark(ch)
        || matches!(
            ch,
            '\'' | '’'
                | '\u{2bc}'
                | '\u{3a}'
                | '\u{b7}'
                | '\u{387}'
                | '\u{55a}'
                | '\u{200c}'
                | '\u{200d}'
        )
}

fn following_cased(chars: &std::iter::Peekable<std::str::Chars<'_>>) -> bool {
    let mut lookahead = chars.clone();
    while let Some(&ch) = lookahead.peek() {
        if is_case_ignorable(ch) {
            lookahead.next();
        } else {
            return is_cased(ch);
        }
    }
    false
}

fn python_title(text: &str) -> String {
    let mut result = String::new();
    let mut previous_cased = false;
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        let cased = is_cased(ch);
        if cased && !previous_cased {
            result.push_str(&title_mapping(ch));
        } else if ch == 'Σ' && previous_cased && !following_cased(&chars) {
            result.push('ς');
        } else if cased {
            result.extend(ch.to_lowercase());
        } else {
            result.push(ch);
        }
        previous_cased = cased;
    }
    result
}

/// Settlement for a sport/market pair.  Unknown sports and unrelated market
/// families fail safe to `full_time`, exactly as the Python helper does.
pub fn settlement_for(sport: &str, market_type: &str) -> &'static str {
    let Some(spec) = spec_for(sport) else {
        return "full_time";
    };
    if market_type == spec.moneyline {
        spec.moneyline_settlement
    } else if market_type == spec.handicap {
        spec.handicap_settlement
    } else if market_type == spec.total {
        spec.total_settlement
    } else {
        "full_time"
    }
}

static PUNCT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[./\\\-\&'’`,()\[\]]+").expect("the sport punctuation pattern is valid")
});
static SPORT_WORD: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)^\s*(?:basketball|ko[sš]arka|tennis|tenis|ice\s*hockey|hockey|hokej)\s*[-:–]?\s*",
    )
    .expect("the sport-word pattern is valid")
});
static COUNTRY_PREFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^\s*(?:[A-Z]{2,3})\s*[-/]\s*").expect("the country-prefix pattern is valid")
});
static SEED: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\s*(?:\((?:\d+|[A-Z]{2,3})\)|\[(?:\d+|[A-Z]{2,3})\])\s*")
        .expect("the tennis seed pattern is valid")
});
static LEADING_COUNTRY: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^\(?[A-Z]{2,3}\)?\s+").expect("the tennis country pattern is valid")
});
static CLUB_PREFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)^\s*(?:ŽKK|ZKK|KK|BC|BK|KS|KKS)\s+").expect("the club-prefix pattern is valid")
});
static GENDER_SUFFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\s+(?:Wom|Women|W|Ž)\s*$").expect("the gender-suffix pattern is valid")
});
static SPORT_WORD_SUFFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\s+(?:Basketball|Basket|Basketbol)\s*$")
        .expect("the sport-word-suffix pattern is valid")
});
static CLUB_WORD_SUFFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\s+(?:Club|Klub)\s*$").expect("the club-word-suffix pattern is valid")
});

fn trim_python(text: &str) -> &str {
    text.trim_matches(is_python_whitespace)
}

fn clean_punctuation(text: &str) -> String {
    let replaced = PUNCT.replace_all(text, " ");
    collapse_whitespace(&replaced)
}

/// Python's non-football `_fold`: casefold/NFKD and whitespace only.  Unlike
/// identity folding, punctuation is retained until the caller chooses to
/// remove it, which matters for league tokens and division numbers.
fn fold_sports(text: &str) -> String {
    collapse_whitespace(&nfkd_casefold(text))
}

/// A conservative display/canonical spelling for a non-football side.
///
/// Only noise common to the implemented books is removed: tennis seed/country
/// brackets, basketball club designators and trailing women's/sport words.
/// Tokens that could distinguish two teams are retained; identity is still a
/// certainty-gate decision.
pub fn clean_team(sport: &str, name: &str) -> String {
    let mut text = collapse_whitespace(name);
    if sport == TENNIS {
        text = SEED.replace_all(&text, " ").into_owned();
        text = LEADING_COUNTRY.replace_all(&text, "").into_owned();
    } else if sport == BASKETBALL {
        let stripped = CLUB_PREFIX.replace_all(&text, "").into_owned();
        let stripped = trim_python(&stripped);
        if !stripped.is_empty() {
            text = stripped.to_owned();
        }
        let stripped = CLUB_WORD_SUFFIX.replace_all(&text, "").into_owned();
        let stripped = trim_python(&stripped);
        if !stripped.is_empty() {
            text = stripped.to_owned();
        }
        let stripped = SPORT_WORD_SUFFIX.replace_all(&text, "").into_owned();
        let stripped = trim_python(&stripped);
        if !stripped.is_empty() {
            text = stripped.to_owned();
        }
        let stripped = GENDER_SUFFIX.replace_all(&text, "").into_owned();
        let stripped = trim_python(&stripped);
        if !stripped.is_empty() {
            text = stripped.to_owned();
        }
    }
    let cleaned = clean_punctuation(&text);
    if cleaned.is_empty() {
        text
    } else {
        cleaned
    }
}

/// A stable competition id for a non-football listing.
///
/// The leading sport word and country code are removed before the full
/// casefold/NFKD/punctuation fold.  Token containment in the gate handles the
/// remaining country qualifications.
pub fn clean_league(_sport: &str, league: &str) -> String {
    let text = SPORT_WORD.replace_all(trim_python(league), "");
    let text = COUNTRY_PREFIX.replace_all(&text, "");
    clean_punctuation(&fold_sports(&text))
}

const LEAGUE_GENERIC: &[&str] = &[
    "league",
    "liga",
    "lig",
    "division",
    "div",
    "cup",
    "kup",
    "tournament",
    "open",
    "atp",
    "wta",
    "group",
    "grupa",
    "conference",
    "pool",
    "m",
];

/// Meaningful, folded competition tokens.  Generic words prove no identity.
pub fn league_tokens(league: &str) -> BTreeSet<String> {
    fold_sports(league)
        .replace('-', " ")
        .split(is_python_whitespace)
        .filter(|token| !token.is_empty() && !LEAGUE_GENERIC.contains(token))
        .map(str::to_owned)
        .collect()
}

fn python_digits(token: &str) -> bool {
    !token.is_empty()
        && token
            .chars()
            .all(|ch| ch.is_numeric() && !ch.is_alphabetic())
}

fn number_tokens(league: &str) -> BTreeSet<String> {
    fold_sports(league)
        .split(is_python_whitespace)
        .filter(|token| python_digits(token))
        .map(str::to_owned)
        .collect()
}

/// Whether one competition's meaningful tokens contain the other's, within a
/// sport.  Empty token sets prove nothing, and every division number must
/// agree, so `ABA Liga` never contains `ABA Liga 2`.
pub fn league_tokens_compatible(left: &str, right: &str) -> bool {
    let left_tokens = league_tokens(left);
    let right_tokens = league_tokens(right);
    if left_tokens.is_empty() || right_tokens.is_empty() {
        return false;
    }
    if number_tokens(left) != number_tokens(right) {
        return false;
    }
    left_tokens.is_subset(&right_tokens) || right_tokens.is_subset(&left_tokens)
}

/// Surname(s) plus initial identity for tennis players across books.
///
/// `left` and `right` are retained in the public signature for parity with
/// Python; the already-folded token slices are the identity evidence.  Every
/// token longer than one Unicode scalar is treated as a surname token.  Two
/// different initials veto the pair, and a lone surname without an initial on
/// either side is never enough.
fn split_tennis_tokens(tokens: &[String]) -> (BTreeSet<&str>, BTreeSet<&str>) {
    let surnames = tokens
        .iter()
        .map(String::as_str)
        .filter(|token| token.chars().count() > 1)
        .collect();
    let initials = tokens
        .iter()
        .map(String::as_str)
        .filter(|token| token.chars().count() == 1)
        .collect();
    (surnames, initials)
}

pub fn tennis_name_match(
    _left: &str,
    _right: &str,
    left_tokens: &[String],
    right_tokens: &[String],
) -> bool {
    let (left_surnames, left_initials) = split_tennis_tokens(left_tokens);
    let (right_surnames, right_initials) = split_tennis_tokens(right_tokens);
    if left_surnames.is_empty() || right_surnames.is_empty() {
        return false;
    }
    if !(left_surnames.is_subset(&right_surnames) || right_surnames.is_subset(&left_surnames)) {
        return false;
    }
    let shared: BTreeSet<&str> = left_surnames
        .intersection(&right_surnames)
        .copied()
        .collect();
    if shared.is_empty() {
        return false;
    }

    if !left_initials.is_empty() && !right_initials.is_empty() {
        return left_initials == right_initials;
    }

    let initials = if left_initials.is_empty() {
        &right_initials
    } else {
        &left_initials
    };
    if initials.is_empty() {
        return shared.len() >= 2;
    }

    let full_side = if left_initials.is_empty() {
        left_tokens
    } else {
        right_tokens
    };
    let first_tokens: Vec<&str> = full_side
        .iter()
        .map(String::as_str)
        .filter(|token| token.chars().count() > 1 && !shared.contains(token))
        .collect();
    if first_tokens.is_empty() {
        return shared.len() >= 2;
    }
    initials
        .iter()
        .all(|initial| first_tokens.iter().any(|token| token.starts_with(initial)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::name_identity;

    fn same(left: &str, right: &str) -> bool {
        tennis_name_match(
            left,
            right,
            &name_identity::tokens(left),
            &name_identity::tokens(right),
        )
    }

    #[test]
    fn sport_aliases_fold_case_underscores_and_whitespace() {
        assert_eq!(normalize_sport("FOOTBALL"), FOOTBALL);
        assert_eq!(normalize_sport("  Ice__Hockey\t"), ICE_HOCKEY);
        assert_eq!(normalize_sport("KošArka"), BASKETBALL);
        assert_eq!(normalize_sport("tenis"), TENNIS);
        assert_eq!(normalize_sport("rugby"), "");
        assert_eq!(normalize_sport(""), "");
    }

    #[test]
    fn unknown_sport_fails_safe() {
        assert!(spec_for("rugby").is_none());
        assert_eq!(settlement_for("rugby", "moneyline"), "full_time");
        assert_eq!(settlement_for("", "total"), "full_time");
        assert_eq!(display_name("unknown_sport"), "Unknown Sport");
        assert_eq!(display_name("ǳabc"), "ǲabc");
        assert_eq!(display_name("ᾀ_b"), "ᾈ B");
        assert_eq!(display_name("ΣΟΣ_baz"), "Σος Baz");
        assert_eq!(display_name("straße_name"), "Straße Name");
        assert_eq!(display_name(""), "");
    }

    #[test]
    fn settlement_is_part_of_market_identity() {
        assert_eq!(settlement_for(BASKETBALL, "moneyline"), "full_time_incl_ot");
        assert_eq!(settlement_for(BASKETBALL, "handicap"), "regulation");
        assert_eq!(settlement_for(BASKETBALL, "total"), "regulation");
        for family in ["moneyline", "handicap", "total"] {
            assert_eq!(settlement_for(TENNIS, family), "full_match");
        }
        for family in ["moneyline_3way", "handicap", "total"] {
            assert_eq!(settlement_for(ICE_HOCKEY, family), "regulation");
        }
        assert_eq!(settlement_for(ICE_HOCKEY, "moneyline"), "full_time");
        assert_eq!(settlement_for(FOOTBALL, "moneyline"), "full_time");
        assert_eq!(settlement_for(TENNIS, "1x2"), "full_time");
        assert_eq!(
            spec_for(BASKETBALL).unwrap().families(),
            vec!["moneyline", "handicap", "total"]
        );
        assert_eq!(
            spec_for(ICE_HOCKEY).unwrap().moneyline_labels,
            ["1", "X", "2"]
        );
    }

    #[test]
    fn nonfootball_team_cleaning_removes_noise_not_identity() {
        for (sport, input, expected) in [
            ("basketball", "ŽKK Crvena Zvezda W", "Crvena Zvezda"),
            ("basketball", "KK Spartak Subotica", "Spartak Subotica"),
            ("basketball", "TFT Basketball Club", "TFT"),
            ("basketball", "Rotterdam City Basketball", "Rotterdam City"),
            ("basketball", "Alba Berlin Wom", "Alba Berlin"),
            ("basketball", "W Connection", "W Connection"),
            ("tennis", "Zverev, Alexander", "Zverev Alexander"),
            ("tennis", "(SRB) Zverev A.", "Zverev A"),
            ("tennis", "[4] Alexander Zverev", "Alexander Zverev"),
            ("tennis", "(GER) [12] Alexander Zverev", "Alexander Zverev"),
        ] {
            assert_eq!(clean_team(sport, input), expected, "{input}");
        }
    }

    #[test]
    fn tennis_seed_and_country_patterns_remain_case_sensitive() {
        assert_eq!(clean_team(TENNIS, "(srb) Zverev A."), "srb Zverev A");
        assert_eq!(clean_team(TENNIS, "[abc] Zverev A."), "abc Zverev A");
        assert_eq!(clean_team(TENNIS, "5"), "5");
    }

    #[test]
    fn league_cleaning_and_tokens_keep_real_identity() {
        assert_eq!(clean_league(BASKETBALL, "SAD - NBA"), "nba");
        assert_eq!(clean_league(BASKETBALL, "USA NBA"), "usa nba");
        assert_eq!(clean_league(BASKETBALL, "Basketball: NBA"), "nba");
        assert_eq!(clean_league(TENNIS, "ATP - PARIZ (M)"), "pariz m");
        assert_eq!(clean_league(TENNIS, "Straße LIGA"), "strasse liga");
        assert!(league_tokens_compatible("nba", "sad nba"));
        assert!(!league_tokens_compatible("nba", "wnba"));
        assert!(!league_tokens_compatible("aba liga", "aba liga 2"));
        assert!(!league_tokens_compatible(
            "Eurokup (M) - Grupa A",
            "Eurokup (M) - Grupa B"
        ));
        assert!(!league_tokens_compatible("NBA", ""));
        assert!(!league_tokens_compatible("Cup", "League"));
        assert_eq!(
            league_tokens("ATP - PARIZ (M)"),
            BTreeSet::from(["(m)".to_owned(), "pariz".to_owned()])
        );
        assert_eq!(
            league_tokens("Ice Hockey / NHL"),
            BTreeSet::from([
                "/".to_owned(),
                "hockey".to_owned(),
                "ice".to_owned(),
                "nhl".to_owned()
            ])
        );
        assert!(!league_tokens_compatible("ABA-2", "ABA 2"));
    }

    #[test]
    fn tennis_surnames_initials_compounds_and_doubles() {
        for (left, right) in [
            ("Zverev A.", "Alexander Zverev"),
            ("De Minaur A.", "Alex De Minaur"),
            ("Auger Aliassime F.", "Felix Auger-Aliassime"),
            ("Romero Gormaz L.", "Leyre Romero Gormaz"),
            ("Rajeshwaran Revathi M.", "Maaya Rajeshwaran Revathi"),
            ("Haverlag I / Udvardy P", "Haverlag Udvardy"),
        ] {
            assert!(same(left, right), "{left} / {right}");
        }
        assert!(!same("Zverev M.", "Zverev A."));
        assert!(!same("Zverev A.", "Zverev"));
        assert!(!same("Haverlag I", "Udvardy P"));
        assert!(!same("A", "B"));
    }
}
