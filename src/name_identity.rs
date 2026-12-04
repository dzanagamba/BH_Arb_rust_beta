//! Team-name identity rules and the lossless raw-name key.
//!
//! Ported from `engine/name_identity.py` and `engine/name_keys.py`.  The
//! normalizer used for football is intentionally *not* used here: these keys
//! retain roster markers such as `academy`, `women`, `u21` and `ii` so the
//! matcher can veto a false merge before considering string similarity.

use crate::fuzzy;
use fancy_regex::Regex;
use std::collections::BTreeSet;
use std::sync::LazyLock;
use unicode_casefold::UnicodeCaseFold;
use unicode_normalization::{char::canonical_combining_class, UnicodeNormalization};

const ORG_TOKENS: &[&str] = &["club", "team", "the", "gaming", "esports", "esport", "and"];
const MARKER_TOKENS: &[&str] = &[
    "academy", "academia", "junior", "juniors", "youth", "women", "womens", "ladies", "reserve",
    "reserves", "ii", "b", "u17", "u19", "u20", "u21", "u23", "gc",
];
const COLOUR_TOKENS: &[&str] = &["blue", "white", "red", "black", "green", "yellow", "orange"];

static PUNCT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[./\\\-\&'’`,()]+").expect("the name-identity punctuation pattern is valid")
});

/// Python's `str.isspace` includes the four C0 information separators which
/// are not in Rust's Unicode `White_Space` property.
pub(crate) fn is_python_whitespace(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

pub(crate) fn collapse_whitespace(text: &str) -> String {
    text.split(is_python_whitespace)
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

/// Full Unicode casefold with the Unicode 14 additions missing from the
/// pinned `unicode-casefold` 0.2 table (which is Unicode 9).  BH_Arb's Python
/// oracle runs Unicode 14, so these mappings are part of the compatibility
/// contract rather than optional normalization.
pub(crate) fn casefold(text: &str) -> String {
    let mut result = String::with_capacity(text.len());
    for ch in text.chars() {
        let code = ch as u32;
        match ch {
            '\u{1c90}'..='\u{1cba}' | '\u{1cbd}'..='\u{1cbf}' => {
                result.push(char::from_u32(code - 0xbc0).expect("the Georgian fold is valid"));
            }
            '\u{2c2f}' => result.push('ⱟ'),
            '\u{a7b8}' => result.push_str("ꞹ"),
            '\u{a7ba}' => result.push_str("ꞻ"),
            '\u{a7bc}' => result.push_str("ꞽ"),
            '\u{a7be}' => result.push_str("ꞿ"),
            '\u{a7c0}' => result.push_str("ꟁ"),
            '\u{a7c2}' => result.push_str("ꟃ"),
            '\u{a7c4}' => result.push_str("ꞔ"),
            '\u{a7c5}' => result.push('ʂ'),
            '\u{a7c6}' => result.push('ᶎ'),
            '\u{a7c7}' => result.push_str("ꟈ"),
            '\u{a7c9}' => result.push_str("ꟊ"),
            '\u{a7d0}' => result.push_str("ꟑ"),
            '\u{a7d6}' => result.push_str("ꟗ"),
            '\u{a7d8}' => result.push_str("ꟙ"),
            '\u{a7f5}' => result.push_str("ꟶ"),
            '\u{10570}'..='\u{1057a}' | '\u{1057c}'..='\u{10595}' => {
                result.push(char::from_u32(code + 0x27).expect("the Vithkuqi fold is valid"));
            }
            '\u{16e40}'..='\u{16e5f}' => {
                result.push(char::from_u32(code + 0x20).expect("the Medefaidrin fold is valid"));
            }
            _ => result.extend(std::iter::once(ch).case_fold()),
        }
    }
    result
}

/// Full Unicode casefold followed by compatibility decomposition and removal
/// of combining marks, in the same order as Python's `_fold` helpers.
pub(crate) fn nfkd_casefold(text: &str) -> String {
    casefold(text)
        .chars()
        .nfkd()
        .filter(|ch| canonical_combining_class(*ch) == 0)
        .collect()
}

/// The shared non-football/identity fold.  Punctuation is a separator rather
/// than something silently deleted, so `O'Higgins` and `O Higgins` agree.
pub(crate) fn fold(text: &str) -> String {
    let decomposed = nfkd_casefold(text);
    let separated = PUNCT.replace_all(&decomposed, " ");
    collapse_whitespace(&separated)
}

fn contains_token(tokens: &[&str], token: &str) -> bool {
    tokens.contains(&token)
}

fn marker_set<'a>(tokens: impl IntoIterator<Item = &'a str>) -> BTreeSet<&'a str> {
    tokens
        .into_iter()
        .filter(|token| contains_token(MARKER_TOKENS, token))
        .collect()
}

fn token_set(tokens: &[String]) -> BTreeSet<&str> {
    tokens.iter().map(String::as_str).collect()
}

fn char_len(text: &str) -> usize {
    text.chars().count()
}

fn initials_match(left: &[String], right: &[String]) -> bool {
    let left_norm = left.join(" ");
    let right_norm = right.join(" ");
    if left.len() == 1 && right.len() > 1 {
        let acronym: String = right
            .iter()
            .map(|token| token.chars().next().expect("a token is non-empty"))
            .collect();
        return char_len(&left[0]) >= 2 && left[0] == acronym && char_len(&right_norm) >= 5;
    }
    if right.len() == 1 && left.len() > 1 {
        let acronym: String = left
            .iter()
            .map(|token| token.chars().next().expect("a token is non-empty"))
            .collect();
        return char_len(&right[0]) >= 2 && right[0] == acronym && char_len(&left_norm) >= 5;
    }
    false
}

/// Fold a name into identity tokens, preserving order and removing only
/// organisation noise (`club`, `team`, `the`, `gaming`, `esports`, `and`).
///
/// Club designators such as `fc`, `cf` and `sc` deliberately remain: they can
/// be the only token distinguishing two clubs.
pub fn tokens(name: &str) -> Vec<String> {
    fold(name)
        .split_whitespace()
        .filter(|token| !contains_token(ORG_TOKENS, token))
        .map(str::to_owned)
        .collect()
}

/// Normalize a name for identity comparisons without applying aliases or
/// fuzzy matching.
pub fn normalize(name: &str) -> String {
    tokens(name).join(" ")
}

/// Return a 0..1 identity score with the production marker and colour vetoes.
///
/// An initialism can identify a full name.  A differing roster marker always
/// vetoes the pair, as does a one-sided marker or colour addition.  Otherwise
/// the score is the larger of token-set and plain rapidfuzz ratios.  Partial
/// ratio is intentionally not used because it makes short unrelated names
/// look deceptively similar.
pub fn similarity(left: &str, right: &str) -> f64 {
    let left_tokens = tokens(left);
    let right_tokens = tokens(right);
    similarity_from_tokens(&left_tokens, &right_tokens)
}

/// [`similarity`] on already-folded tokens, for callers that memoise the fold.
pub fn similarity_from_tokens(left_tokens: &[String], right_tokens: &[String]) -> f64 {
    if left_tokens.is_empty() || right_tokens.is_empty() {
        return 0.0;
    }

    let left_refs: Vec<&str> = left_tokens.iter().map(String::as_str).collect();
    let right_refs: Vec<&str> = right_tokens.iter().map(String::as_str).collect();
    if marker_set(left_refs.iter().copied()) != marker_set(right_refs.iter().copied()) {
        return 0.0;
    }

    let left_set = token_set(left_tokens);
    let right_set = token_set(right_tokens);
    let extra_left: BTreeSet<&str> = left_set.difference(&right_set).copied().collect();
    let extra_right: BTreeSet<&str> = right_set.difference(&left_set).copied().collect();
    if (!extra_left.is_empty() && extra_right.is_empty())
        || (!extra_right.is_empty() && extra_left.is_empty())
    {
        let extra = if extra_left.is_empty() {
            &extra_right
        } else {
            &extra_left
        };
        if extra.iter().any(|token| {
            contains_token(MARKER_TOKENS, token) || contains_token(COLOUR_TOKENS, token)
        }) {
            return 0.0;
        }
    }

    if initials_match(left_tokens, right_tokens) {
        return 1.0;
    }

    let left_norm = left_tokens.join(" ");
    let right_norm = right_tokens.join(" ");
    fuzzy::token_set_ratio(&left_norm, &right_norm).max(fuzzy::ratio(&left_norm, &right_norm))
        / 100.0
}

fn marker_mask(tokens: &[String]) -> u64 {
    let mut mask = 0u64;
    for token in tokens {
        if let Some(index) = MARKER_TOKENS.iter().position(|marker| marker == token) {
            mask |= 1u64 << index;
        }
    }
    mask
}

fn is_veto_token(token: &str) -> bool {
    contains_token(MARKER_TOKENS, token) || contains_token(COLOUR_TOKENS, token)
}

/// Everything `similarity_from_tokens` derives from one spelling, computed
/// once and reused for every pair it takes part in.
///
/// The grouping scorer asks the same club against many opponents.  Building
/// the token list, the marker mask, the sorted set, the token-set scorer and
/// the acronym once per interned name leaves the pair call as a merge walk and
/// one fuzzy ratio, with no per-call allocation.
#[derive(Debug, Clone)]
pub struct IdentityProfile {
    tokens: Vec<String>,
    joined: String,
    joined_chars: usize,
    marker_mask: u64,
    /// Tokens sorted and deduplicated: `BTreeSet<&str>` iteration order.
    sorted: Vec<String>,
    token_set: fuzzy::TokenSet,
    acronym: String,
}

impl IdentityProfile {
    pub fn new(name: &str) -> Self {
        Self::from_tokens(tokens(name))
    }

    pub fn from_tokens(tokens: Vec<String>) -> Self {
        let joined = tokens.join(" ");
        let joined_chars = joined.chars().count();
        let smart = marker_mask(&tokens);
        let mut sorted = tokens.clone();
        sorted.sort_unstable();
        sorted.dedup();
        let token_set = fuzzy::TokenSet::from_sorted(sorted.clone());
        let acronym = if tokens.len() > 1 {
            tokens
                .iter()
                .map(|token| token.chars().next().expect("a token is non-empty"))
                .collect()
        } else {
            String::new()
        };
        Self {
            tokens,
            joined,
            joined_chars,
            marker_mask: smart,
            sorted,
            token_set,
            acronym,
        }
    }
}

/// What one side's token-set difference from the other looks like.
#[derive(Debug, Default, Clone, Copy)]
struct ExtraTokens {
    present: bool,
    veto: bool,
}

/// `left.sorted - right.sorted` in one merge walk (both sides are sorted and
/// deduplicated), recording whether any difference is a marker or colour.
fn extra_tokens(left: &[String], right: &[String]) -> ExtraTokens {
    let mut extra = ExtraTokens::default();
    let (mut i, mut j) = (0, 0);
    while i < left.len() && j < right.len() {
        match left[i].cmp(&right[j]) {
            std::cmp::Ordering::Less => {
                extra.present = true;
                extra.veto |= is_veto_token(&left[i]);
                i += 1;
            }
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                i += 1;
                j += 1;
            }
        }
    }
    for token in &left[i..] {
        extra.present = true;
        extra.veto |= is_veto_token(token);
    }
    extra
}

fn initials_match_profiles(left: &IdentityProfile, right: &IdentityProfile) -> bool {
    if left.tokens.len() == 1 && right.tokens.len() > 1 {
        return char_len(&left.tokens[0]) >= 2
            && left.tokens[0] == right.acronym
            && right.joined_chars >= 5;
    }
    if right.tokens.len() == 1 && left.tokens.len() > 1 {
        return char_len(&right.tokens[0]) >= 2
            && right.tokens[0] == left.acronym
            && left.joined_chars >= 5;
    }
    false
}

/// [`similarity`] on two prepared profiles.  Same rules and same values as
/// [`similarity_from_tokens`]; only the repeated derivation is gone.
pub fn similarity_profiles(left: &IdentityProfile, right: &IdentityProfile) -> f64 {
    if left.tokens.is_empty() || right.tokens.is_empty() {
        return 0.0;
    }
    if left.marker_mask != right.marker_mask {
        return 0.0;
    }
    let left_extra = extra_tokens(&left.sorted, &right.sorted);
    let right_extra = extra_tokens(&right.sorted, &left.sorted);
    if left_extra.present != right_extra.present {
        let extra = if left_extra.present {
            left_extra
        } else {
            right_extra
        };
        if extra.veto {
            return 0.0;
        }
    }
    if initials_match_profiles(left, right) {
        return 1.0;
    }
    fuzzy::token_set_ratio_of(&left.token_set, &right.token_set)
        .max(fuzzy::ratio(&left.joined, &right.joined))
        / 100.0
}

/// Make the shared, lossless raw team-name key.
///
/// This folds compatibility forms, Unicode case, a few letters NFKD does not
/// decompose, punctuation and spacing.  It never performs alias or fuzzy
/// matching: distinct raw spellings still require an explicit alias or ledger
/// claim unless this key makes them equal.
pub fn raw_team_key(name: &str) -> String {
    let folded: String = casefold(name)
        .chars()
        .map(|ch| match ch {
            'đ' => "dj".to_owned(),
            'ø' => "o".to_owned(),
            'æ' => "ae".to_owned(),
            'ß' => "ss".to_owned(),
            'ł' => "l".to_owned(),
            _ => ch.to_string(),
        })
        .collect();
    let decomposed: String = folded
        .chars()
        .nfkd()
        .filter(|ch| canonical_combining_class(*ch) == 0)
        .collect();
    let separated = PUNCT.replace_all(&decomposed, " ");
    collapse_whitespace(&separated)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn org_noise_is_removed() {
        assert_eq!(normalize("PaiN Gaming"), "pain");
        assert!(similarity("PaiN", "PaiN Gaming") >= 0.95);
        assert_eq!(normalize("The Club and Team Esports"), "");
    }

    #[test]
    fn an_initialism_matches_the_full_name() {
        assert_eq!(similarity("LAL", "Los Angeles Lakers"), 1.0);
        assert_eq!(similarity("BC", "Boston Celtics"), 1.0);
        assert_ne!(similarity("BC", "Boston Club"), 1.0);
    }

    #[test]
    fn differing_roster_markers_are_vetoes() {
        for (left, right) in [
            ("Evil Geniuses", "Evil Geniuses GC"),
            ("Sarajevo", "Sarajevo U21"),
            ("Sarajevo", "Sarajevo Women"),
            ("Ajax", "Ajax II"),
            ("Porto U19", "Porto U21"),
        ] {
            assert_eq!(similarity(left, right), 0.0, "{left} / {right}");
        }
    }

    #[test]
    fn a_one_sided_colour_addition_is_a_veto() {
        assert_eq!(similarity("Red Star", "Red Star Blue"), 0.0);
        // Additions on both sides are not the one-sided colour veto.
        assert!(similarity("Red Star", "Star Blue") > 0.0);
    }

    #[test]
    fn a_plain_spelling_variation_still_scores() {
        assert!(similarity("Manchester United", "Man United") >= 0.7);
        assert!(similarity("Arsenal", "Chelsea") < 0.5);
    }

    #[test]
    fn casefold_and_nfkd_are_full_unicode_operations() {
        assert_eq!(normalize("Straße"), "strasse");
        assert_eq!(normalize("ΣΟΣ"), "σοσ");
        assert_eq!(normalize("Ｃｌｕｂ ﬀ"), "ff");
        // A mark with canonical combining class zero is not removed by
        // Python's unicodedata.combining filter.
        assert_eq!(normalize("कः"), "कः");
        assert_eq!(similarity("Straße", "STRASSE"), 1.0);
    }

    #[test]
    fn raw_key_folds_only_superficial_spelling() {
        assert_eq!(raw_team_key("Bodø/Glimt"), raw_team_key("Bodo Glimt"));
        assert_eq!(
            raw_team_key("Wingate&Finchley"),
            raw_team_key("Wingate & Finchley")
        );
        assert_eq!(raw_team_key("Saint-Étienne"), raw_team_key("Saint Etienne"));
        assert_eq!(raw_team_key("Łódź Ærø"), "lodz aero");
        assert_eq!(raw_team_key("Straße"), "strasse");
        assert_ne!(raw_team_key("Man Utd"), raw_team_key("Manchester United"));
        assert_eq!(raw_team_key("Team [B]"), "team [b]");
    }

    #[test]
    fn token_similarity_seam_agrees_with_the_plain_call() {
        // `similarity_from_tokens` is what the grouping pass uses after caching
        // the fold; it must return exactly what the one-shot function does.
        for (left, right) in [
            ("Manchester United", "Man United"),
            ("Arsenal", "Chelsea"),
            ("Sarajevo", "Sarajevo U21"),
            ("Red Star", "Red Star Blue"),
            ("LAL", "Los Angeles Lakers"),
            ("Široki Brijeg", "Siroki Brijeg"),
            ("", "Arsenal"),
        ] {
            assert_eq!(
                similarity_from_tokens(&tokens(left), &tokens(right)),
                similarity(left, right),
                "{left} / {right}"
            );
        }
    }

    #[test]
    fn prepared_profiles_agree_with_the_token_seam() {
        // `similarity_profiles` is what the grouping pass uses after caching
        // each name's identity facts; it must return exactly what the token
        // seam does, including markers, colours, initialisms and empties.
        let pairs = [
            ("Manchester United", "Man United"),
            ("Arsenal", "Chelsea"),
            ("Sarajevo", "Sarajevo U21"),
            ("Sarajevo", "Sarajevo Women"),
            ("Ajax", "Ajax II"),
            ("Porto U19", "Porto U21"),
            ("Red Star", "Red Star Blue"),
            ("Red Star", "Star Blue"),
            ("LAL", "Los Angeles Lakers"),
            ("BC", "Boston Celtics"),
            ("BC", "Boston Club"),
            ("PaiN", "PaiN Gaming"),
            ("The Club and Team Esports", ""),
            ("Široki Brijeg", "Siroki Brijeg"),
            ("Real Madrid", "RealMadrid"),
            ("β united", "beta united"),
            ("", "Arsenal"),
            ("", ""),
        ];
        for (left, right) in pairs {
            assert_eq!(
                similarity_profiles(&IdentityProfile::new(left), &IdentityProfile::new(right)),
                similarity_from_tokens(&tokens(left), &tokens(right)),
                "{left:?} / {right:?}"
            );
            assert_eq!(
                similarity_profiles(&IdentityProfile::new(right), &IdentityProfile::new(left)),
                similarity_from_tokens(&tokens(right), &tokens(left)),
                "{right:?} / {left:?}"
            );
        }
    }

    #[test]
    fn empty_names_have_no_identity() {
        assert_eq!(similarity("", "Arsenal"), 0.0);
        assert_eq!(similarity("The and", "Club"), 0.0);
    }
}
