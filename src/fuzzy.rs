use rapidfuzz::{distance::indel, fuzz};
use std::collections::BTreeSet;

fn scale(score: f64) -> f64 {
    score * 100.0
}

pub fn ratio(left: &str, right: &str) -> f64 {
    scale(fuzz::ratio(left.chars(), right.chars()))
}

fn tokens(value: &str) -> Vec<&str> {
    value.split_whitespace().collect()
}

/// The string `token_sort_ratio` compares: tokens sorted lexicographically and
/// joined by one space.  Preparing it once per candidate spelling lets the
/// fuzzy fallback skip re-tokenising and re-sorting the same name on every call.
pub fn token_sort_join(value: &str) -> String {
    let mut tokens = tokens(value);
    tokens.sort_unstable();
    tokens.join(" ")
}

pub fn token_sort_ratio(left: &str, right: &str) -> f64 {
    ratio(&token_sort_join(left), &token_sort_join(right))
}

fn norm_distance(distance: usize, length_sum: usize, cutoff: f64) -> f64 {
    let score = if length_sum == 0 {
        100.0
    } else {
        100.0 - 100.0 * distance as f64 / length_sum as f64
    };
    if score >= cutoff {
        score
    } else {
        0.0
    }
}

/// RapidFuzz's token-set ratio. The Rust rapidfuzz crate only exposes the
/// primitive ratio, so this is the same set/intersection/difference algorithm
/// as RapidFuzz 3.14.5's Python implementation.
pub fn token_set_ratio(left: &str, right: &str) -> f64 {
    token_set_ratio_with_cutoff(left, right, 0.0)
}

/// One spelling's token set, computed once and reused for every comparison it
/// takes part in.  The learner scores the same handful of club spellings
/// hundreds of thousands of times per scan, and tokenising both sides into
/// fresh `BTreeSet`s was most of each call.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TokenSet {
    /// Whitespace tokens, sorted and deduplicated: `BTreeSet` iteration order.
    tokens: Vec<String>,
}

impl TokenSet {
    pub fn new(text: &str) -> Self {
        let mut tokens: Vec<String> = text.split_whitespace().map(str::to_owned).collect();
        tokens.sort_unstable();
        tokens.dedup();
        Self { tokens }
    }

    /// Build from tokens the caller already sorted and deduplicated (for
    /// example an identity profile's sorted set).
    pub fn from_sorted(tokens: Vec<String>) -> Self {
        Self { tokens }
    }

    pub fn is_empty(&self) -> bool {
        self.tokens.is_empty()
    }
}

fn push_token(joined: &mut String, chars: &mut usize, token: &str) {
    if !joined.is_empty() {
        joined.push(' ');
        *chars += 1;
    }
    joined.push_str(token);
    *chars += token.chars().count();
}

/// [`token_set_ratio`] on two prepared token sets.
///
/// One sorted walk supplies the intersection and both differences, so the only
/// allocations are the two difference joins the edit distance needs.
pub fn token_set_ratio_of(left: &TokenSet, right: &TokenSet) -> f64 {
    if left.is_empty() || right.is_empty() {
        return 0.0;
    }
    let (mut i, mut j) = (0, 0);
    let mut sect_count = 0usize;
    let mut sect_chars = 0usize;
    let mut diff_ab_joined = String::new();
    let mut ab_len = 0usize;
    let mut diff_ba_joined = String::new();
    let mut ba_len = 0usize;
    while i < left.tokens.len() && j < right.tokens.len() {
        match left.tokens[i].cmp(&right.tokens[j]) {
            std::cmp::Ordering::Less => {
                push_token(&mut diff_ab_joined, &mut ab_len, &left.tokens[i]);
                i += 1;
            }
            std::cmp::Ordering::Greater => {
                push_token(&mut diff_ba_joined, &mut ba_len, &right.tokens[j]);
                j += 1;
            }
            std::cmp::Ordering::Equal => {
                sect_count += 1;
                sect_chars += left.tokens[i].chars().count();
                i += 1;
                j += 1;
            }
        }
    }
    for token in &left.tokens[i..] {
        push_token(&mut diff_ab_joined, &mut ab_len, token);
    }
    for token in &right.tokens[j..] {
        push_token(&mut diff_ba_joined, &mut ba_len, token);
    }
    if sect_count != 0 && (diff_ab_joined.is_empty() || diff_ba_joined.is_empty()) {
        return 100.0;
    }

    let sect_len = if sect_count == 0 {
        0
    } else {
        sect_chars + sect_count - 1
    };
    let sect_ab_len = sect_len + usize::from(sect_len != 0) + ab_len;
    let sect_ba_len = sect_len + usize::from(sect_len != 0) + ba_len;
    let length_sum = sect_ab_len + sect_ba_len;
    let distance = indel::distance(diff_ab_joined.chars(), diff_ba_joined.chars());
    let mut result = if distance <= length_sum {
        norm_distance(distance, length_sum, 0.0)
    } else {
        0.0
    };
    if sect_len != 0 {
        result = result.max(norm_distance(1 + ab_len, sect_len + sect_ab_len, 0.0));
        result = result.max(norm_distance(1 + ba_len, sect_len + sect_ba_len, 0.0));
    }
    result
}

pub fn token_set_ratio_with_cutoff(left: &str, right: &str, cutoff: f64) -> f64 {
    let left_tokens: BTreeSet<&str> = tokens(left).into_iter().collect();
    let right_tokens: BTreeSet<&str> = tokens(right).into_iter().collect();
    if left_tokens.is_empty() || right_tokens.is_empty() {
        return 0.0;
    }
    let intersect: BTreeSet<&str> = left_tokens.intersection(&right_tokens).copied().collect();
    let diff_ab: BTreeSet<&str> = left_tokens.difference(&right_tokens).copied().collect();
    let diff_ba: BTreeSet<&str> = right_tokens.difference(&left_tokens).copied().collect();
    if !intersect.is_empty() && (diff_ab.is_empty() || diff_ba.is_empty()) {
        return 100.0;
    }

    let diff_ab_joined = diff_ab.iter().copied().collect::<Vec<_>>().join(" ");
    let diff_ba_joined = diff_ba.iter().copied().collect::<Vec<_>>().join(" ");
    let sect_joined = intersect.iter().copied().collect::<Vec<_>>().join(" ");
    let ab_len = diff_ab_joined.chars().count();
    let ba_len = diff_ba_joined.chars().count();
    let sect_len = sect_joined.chars().count();
    let sect_ab_len = sect_len + usize::from(sect_len != 0) + ab_len;
    let sect_ba_len = sect_len + usize::from(sect_len != 0) + ba_len;
    let length_sum = sect_ab_len + sect_ba_len;
    let cutoff_distance = (length_sum as f64 * (1.0 - cutoff / 100.0)).ceil() as usize;
    let distance = indel::distance(diff_ab_joined.chars(), diff_ba_joined.chars());
    let mut result = if distance <= cutoff_distance {
        norm_distance(distance, length_sum, cutoff)
    } else {
        0.0
    };
    if sect_len != 0 {
        let sect_ab_distance = 1 + ab_len;
        let sect_ba_distance = 1 + ba_len;
        result = result.max(norm_distance(
            sect_ab_distance,
            sect_len + sect_ab_len,
            cutoff,
        ));
        result = result.max(norm_distance(
            sect_ba_distance,
            sect_len + sect_ba_len,
            cutoff,
        ));
    }
    result
}

/// One direction of RapidFuzz's short-needle partial ratio: the full shorter
/// string is compared with equal-length windows and with every prefix and
/// suffix of the longer string.
fn partial_ratio_direction(shorter: &[char], longer: &[char]) -> f64 {
    let shorter_text: String = shorter.iter().collect();
    let shorter_len = shorter.len();
    let longer_len = longer.len();
    let mut best = 0.0f64;
    for start in 0..=longer_len - shorter_len {
        let window: String = longer[start..start + shorter_len].iter().collect();
        best = best.max(ratio(&shorter_text, &window));
        if best == 100.0 {
            return best;
        }
    }
    for length in 1..shorter_len {
        let long_prefix: String = longer[..length].iter().collect();
        best = best.max(ratio(&shorter_text, &long_prefix));
        let long_suffix: String = longer[longer_len - length..].iter().collect();
        best = best.max(ratio(&shorter_text, &long_suffix));
        if best == 100.0 {
            return best;
        }
    }
    best
}

/// RapidFuzz 3.14.5 partial ratio for the short team-name strings BH_Arb
/// compares. Equal-length inputs are checked in both directions, matching the
/// second pass in RapidFuzz's `_partial_ratio_impl`.
pub fn partial_ratio(left: &str, right: &str) -> f64 {
    let left_chars: Vec<char> = left.chars().collect();
    let right_chars: Vec<char> = right.chars().collect();
    if left_chars.is_empty() && right_chars.is_empty() {
        return 100.0;
    }
    if left_chars.is_empty() || right_chars.is_empty() {
        return 0.0;
    }
    let (shorter, longer) = if left_chars.len() <= right_chars.len() {
        (&left_chars, &right_chars)
    } else {
        (&right_chars, &left_chars)
    };
    let mut best = partial_ratio_direction(shorter, longer);
    if best != 100.0 && left_chars.len() == right_chars.len() {
        best = best.max(partial_ratio_direction(longer, shorter));
    }
    best
}

/// Mirrors rapidfuzz.process.extractOne(..., scorer=token_sort_ratio):
/// candidates retain insertion order and the first maximum wins.
pub fn extract_one_token_sort<'a, I>(
    query: &str,
    candidates: I,
    cutoff: f64,
) -> Option<(&'a str, f64)>
where
    I: IntoIterator<Item = &'a str>,
{
    let mut best: Option<(&str, f64)> = None;
    for candidate in candidates {
        let score = token_sort_ratio(query, candidate);
        if score < cutoff {
            continue;
        }
        if best.is_none_or(|(_, previous)| score > previous) {
            best = Some((candidate, score));
        }
    }
    best
}

/// [`extract_one_token_sort`] with both the query and every candidate already
/// in `token_sort_join` form.  `candidates` is `(name, joined)` in the
/// caller's insertion order; the first maximum still wins, so ties resolve
/// exactly as the unprepared call does.
pub fn extract_one_token_sort_prepared<'a>(
    query_join: &str,
    candidates: &'a [(String, String)],
    cutoff: f64,
) -> Option<(&'a str, f64)> {
    let mut best: Option<(&str, f64)> = None;
    for (name, joined) in candidates {
        let score = ratio(query_join, joined);
        if score < cutoff {
            continue;
        }
        if best.is_none_or(|(_, previous)| score > previous) {
            best = Some((name.as_str(), score));
        }
    }
    best
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prepared_token_sets_agree_with_the_plain_call() {
        // `token_set_ratio_of` is what the learner uses after caching each
        // spelling's token set; it must return exactly what the one-shot
        // function does, including the empty and identical-set cases.
        for (left, right) in [
            ("manchester united", "man utd"),
            ("arsenal", "fc arsenal"),
            ("real madrid", "realmadrid"),
            ("fuzzy was a bear", "fuzzy fuzzy was a bear"),
            ("", "arsenal"),
            ("", ""),
            ("a b", "a b"),
            ("Sarajevo", "Sarajevo U21"),
            ("beta united", "beta utd"),
            ("no shared tokens here", "completely different words"),
        ] {
            assert_eq!(
                token_set_ratio_of(&TokenSet::new(left), &TokenSet::new(right)),
                token_set_ratio(left, right),
                "{left:?} / {right:?}"
            );
        }
    }

    #[test]
    fn rapidfuzz_examples() {
        assert_eq!(
            ratio("this is a test", "this is a test!"),
            96.55172413793103
        );
        assert_eq!(
            token_sort_ratio("fuzzy wuzzy was a bear", "wuzzy fuzzy was a bear"),
            100.0
        );
        assert_eq!(
            token_sort_ratio("fuzzy was a bear", "fuzzy fuzzy was a bear"),
            84.21052631578947
        );
        assert_eq!(
            token_set_ratio("fuzzy was a bear", "fuzzy fuzzy was a bear"),
            100.0
        );
        assert!(
            (token_set_ratio(
                "fuzzy was a bear but not a dog",
                "fuzzy was a bear but not a cat"
            ) - 92.3076923076923)
                .abs()
                < 1e-12
        );
        assert_eq!(partial_ratio("this is a test", "this is a test!"), 100.0);
        assert_eq!(
            token_set_ratio("manchester united u19", "man utd u19"),
            68.75
        );
        assert_eq!(
            partial_ratio("manchester united u19", "man utd u19"),
            72.72727272727273
        );
        assert!(
            (partial_ratio("quarantined fc", "quarantined united") - 92.3076923076923).abs()
                < 1e-12
        );
        assert!((partial_ratio("slimane", "soliman") - 92.3076923076923).abs() < 1e-12);
    }
}
