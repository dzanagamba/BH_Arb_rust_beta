//! Team, league and country normalization.
//!
//! Ported from `engine/normalizer.py`, with the fixture canonicalization used
//! by the matcher before football names reach the certainty gate.  Mapping
//! order, exact cleaning stages and the token-sort fuzzy fallback are kept in
//! the same order as Python; league names deliberately have no fuzzy fallback.

use crate::config::Config;
use crate::fuzzy;
use crate::name_identity::{collapse_whitespace, is_python_whitespace, raw_team_key};
use fancy_regex::{Captures, Regex};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeSet, HashMap};
use std::sync::{LazyLock, Mutex};
use unicode_normalization::{char::canonical_combining_class, UnicodeNormalization};

const TEAM_MAPPINGS_FILE: &str = "config/team_mappings.json";
const LEAGUE_MAPPINGS_FILE: &str = "config/league_mappings.json";

/// Books whose bare trailing `B` is a city initial, not a reserve marker.
pub const BARE_B_INITIAL_BOOKS: &[&str] = &["premier_kladionica"];

/// Canonical senior competitions where an age-marked side is the reserve side.
/// The caller decides this from the normalized league id.
pub const RESERVE_AGE_COMPETITIONS: &[&str] = &["auto_belgija_challenger_pro_league"];

/// Generic football competition names from `engine/league_names.py`.  These
/// can contribute teams to a fingerprint but cannot be a hard league gate.
pub const GENERIC_LEAGUES: &[&str] = &[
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

// The cleaner lowercases first, so only the lowercase half of Python's table
// can be reached.  Replacement order is retained from the Python literal.
const LATIN_DIACRITICS: &[(&str, &str)] = &[
    ("č", "c"),
    ("ć", "c"),
    ("đ", "dj"),
    ("š", "s"),
    ("ž", "z"),
    ("ä", "a"),
    ("ö", "o"),
    ("ü", "u"),
    ("ß", "ss"),
    ("ñ", "n"),
    ("á", "a"),
    ("é", "e"),
    ("í", "i"),
    ("ó", "o"),
    ("ú", "u"),
    ("à", "a"),
    ("è", "e"),
    ("ì", "i"),
    ("ò", "o"),
    ("ù", "u"),
    ("â", "a"),
    ("ê", "e"),
    ("î", "i"),
    ("ô", "o"),
    ("û", "u"),
    ("ë", "e"),
    ("ï", "i"),
    ("ø", "o"),
    ("å", "a"),
    ("æ", "ae"),
    ("ğ", "g"),
    ("ı", "i"),
];

const CYRILLIC_TO_LATIN: &[(&str, &str)] = &[
    ("а", "a"),
    ("б", "b"),
    ("в", "v"),
    ("г", "g"),
    ("д", "d"),
    ("ђ", "dj"),
    ("е", "e"),
    ("ж", "z"),
    ("з", "z"),
    ("и", "i"),
    ("ј", "j"),
    ("к", "k"),
    ("л", "l"),
    ("љ", "lj"),
    ("м", "m"),
    ("н", "n"),
    ("њ", "nj"),
    ("о", "o"),
    ("п", "p"),
    ("р", "r"),
    ("с", "s"),
    ("т", "t"),
    ("ћ", "c"),
    ("у", "u"),
    ("ф", "f"),
    ("х", "h"),
    ("ц", "c"),
    ("ч", "c"),
    ("џ", "dz"),
    ("ш", "s"),
];

const PHONETIC_OVERRIDES: &[(&str, &str)] = &[
    ("mancester junajted", "manchester united"),
    ("mancester siti", "manchester city"),
    ("celzi", "chelsea"),
    ("njukasl", "newcastle"),
    ("liverpul", "liverpool"),
    ("bajern minhen", "bayern munchen"),
    ("barselona", "barcelona"),
    ("atletiko madrid", "atletico madrid"),
    ("pari sen zermen", "paris saint germain"),
    ("juventus torino", "juventus"),
    ("lacio", "lazio"),
    ("dortmund", "borussia dortmund"),
    ("lajpcig", "rb leipzig"),
    ("arsenal london", "arsenal"),
    ("crvena zvezda", "red star belgrade"),
    ("zvezda", "red star belgrade"),
];

const CLUB_DESIGNATORS: &[&str] = &[
    "fk",
    "fc",
    "nk",
    "hšk",
    "hsk",
    "sc",
    "sk",
    "bk",
    "if",
    "gnk",
    "rnk",
    "hnk",
    "ofk",
    "tsc",
    "rfk",
    "ask",
    "bsc",
    "afc",
    "ssc",
    "acf",
    "us",
    "as",
    "og",
    "cd",
    "cf",
    "ca",
    "rc",
    "rcd",
    "ud",
    "sd",
    "sp",
    "ss",
    "cs",
    "deportivo",
    "atletico",
    "aif",
    "sv",
    "rb",
    "vfb",
    "tsg",
    "ssv",
    "ksv",
    "asv",
    "ev",
    "osk",
    "wac",
    "skn",
    "scr",
    "aks",
    "ac",
    "cfc",
    "bfc",
    "rfc",
    "vfl",
    "fsv",
    "ssg",
    "usc",
    "tss",
];

static QUOTES: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"[""„"'`]"#).expect("the quote-removal pattern is valid"));
static DOTTED_ABBREVIATION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\b([a-z]\.)+").expect("the dotted-abbreviation pattern is valid")
});
static DOT_BETWEEN_LETTERS: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)(?<=[a-z])\.(?=[a-z])").expect("the inner-dot pattern is valid")
});
static TRAILING_ABBREVIATION_DOT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)(?<=[a-z])\.(?=\s|$)").expect("the trailing-dot pattern is valid")
});
static NEUTRAL_VENUE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\s*[\(\[]n[\)\]]\s*").expect("the neutral-venue pattern is valid")
});

static AGE_GROUP_PATTERN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(U-?\d{2}|Under[\s-]?\d{2}|Omladinci|Kadeti|Juniori|Pioniri)\b")
        .expect("the age-group pattern is valid")
});
static RESERVE_PATTERN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(Rezerve|Reserves?|II\b|B\s*tim|2nd|Drugi?\s*tim)\b")
        .expect("the reserve pattern is valid")
});
static WOMEN_PATTERN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(Žene|Ženski|Ž|Women|Wom|Ladies|WTA)\b|(?:\bITF\s+W\d{1,3}\b)|(?:\bW\b)(?!\s*[A-Za-z])")
        .expect("the women pattern is valid")
});
static ESPORTS_PATTERN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(SRL|Simulated Reality|Esoccer|Cyber|E-?sports?|Virtual)\b")
        .expect("the esports pattern is valid")
});
static AGE_NUMBER_PATTERN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?i)U-?(\d{2})").expect("the age-number pattern is valid"));

static SCORE_NOTE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\s*\(\s*\d+\s*[:\-]\s*\d+\s*\)|\s*\[[^\]]*?\d+\s*:\s*\d+[^\]]*\]")
        .expect("the score-note pattern is valid")
});
static AGE_TAG: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^U\d{2}$").expect("the age-tag pattern is valid"));
static PREFIX_MARKER: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)^(?P<tag>ML|NŽ|NZ|RE|R|U?\d{2})/(?P<name>\S.*)$")
        .expect("the prefix-marker pattern is valid")
});
static QUALIFIER_NOTE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\s*\((?:[A-Za-z]{1,4}\.?)\)$").expect("the qualifier-note pattern is valid")
});
static YOUTH_LETTER: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\s+[JY]$").expect("the youth-letter pattern is valid"));
static JONG_PREFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)^Jong\s+(?P<name>\S.*)$").expect("the Jong-prefix pattern is valid")
});
static BARE_B: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\s+B$").expect("the bare-B pattern is valid"));
static WOMEN_LEAGUE_BARE_W: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\s+W$").expect("the women's-league bare-W pattern is valid"));

struct SuffixMarker {
    pattern: Regex,
    kind: &'static str,
}

static SUFFIX_MARKERS: LazyLock<Vec<SuffixMarker>> = LazyLock::new(|| {
    [
        (r"/(?P<age>\d{2})$", "age"),
        (r"(?i)/(?:Ž|Z)$", "women"),
        (r"(?i)/Rez\.?$", "reserve"),
        (r"(?i)\s*\((?:W|Ž|Women|Žene)\)$", "women"),
        (r"(?i)\s*\((?:Am\.?|A|Res\.?|Rez\.?)\)$", "reserve"),
        (r"\s*\[B\]$", "reserve"),
        (r"(?i)\s*\((?:U|M|Sub)-?(?P<age>\d{2})\)$", "age"),
        (r"(?i)\s*\[(?:U|M|Sub)?-?(?P<age>\d{2})\]$", "age"),
        (r"(?i)(?:\s+|(?<=\.))(?:U|M|Sub)-?(?P<age>\d{2})$", "age"),
        (r"(?i)\s+Youth$", "youth"),
        (r"(?i)\s+(?:Women|Žene)$", "women"),
        (r"(?i)\s+Wom\.?$", "women"),
        (r"\s+(?:II|2)$", "reserve"),
        (r"(?<=\.)II$", "reserve"),
    ]
    .into_iter()
    .map(|(pattern, kind)| SuffixMarker {
        pattern: Regex::new(pattern)
            .unwrap_or_else(|error| panic!("invalid suffix pattern {pattern}: {error}")),
        kind,
    })
    .collect()
});

static LEAGUE_WOMEN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)\b(?:Women|Womens|Žene|Ženska|Ženski|Feminin\w*|Femenin\w*|NWSL|WSL)\b|\((?:Ž|W)\)|(?<!\w)Ž(?!\w)|(?<![\w.&'])W(?![\w.'])"#)
        .expect("the women's-league pattern is valid")
});
static LEAGUE_RESERVE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(?:Rezerv\w*|Reserv\w*)\b").expect("the reserve-league pattern is valid")
});
static LEAGUE_AGE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(?:U|M|Sub)-?(?P<a>\d{2})\b|\bdo\s+(?P<b>\d{2})\b|\bunder\s*(?P<c>\d{2})\b")
        .expect("the league-age pattern is valid")
});
static LEAGUE_YOUTH_19: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(?:mladi|mladih|youth|omladin\w*|junior\w*)\b")
        .expect("the U19 league pattern is valid")
});
static LEAGUE_YOUTH_21: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(?:development|razvojn\w*)\b").expect("the U21 league pattern is valid")
});
static LEAGUE_YOUTH_23: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?i)\brevelac\w*\b").expect("the U23 league pattern is valid"));

const RESERVE_NICKNAMES: &[(&str, &str)] = &[
    ("club nxt", "Club Brugge"),
    ("anderlecht futures", "Anderlecht"),
    ("celta fortuna", "Celta"),
    ("valladolid promesas", "Valladolid"),
    ("young violets wien", "Austria Wien"),
];

fn trim_python(text: &str) -> &str {
    text.trim_matches(is_python_whitespace)
}

fn rstrip_marker(text: &str) -> String {
    text.trim_end_matches([' ', '/']).to_owned()
}

fn clean(name: &str) -> String {
    let lowered = trim_python(name).to_lowercase();
    let collapsed = collapse_whitespace(&lowered);
    QUOTES.replace_all(&collapsed, "").into_owned()
}

fn cyrillic_to_latin(name: &str) -> String {
    name.chars()
        .map(|ch| {
            CYRILLIC_TO_LATIN
                .iter()
                .find_map(|(from, to)| {
                    (ch == from.chars().next().unwrap()).then_some((*to).to_owned())
                })
                .unwrap_or_else(|| ch.to_string())
        })
        .collect()
}

fn remove_diacritics(name: &str) -> String {
    let mut replaced = name.to_owned();
    for (from, to) in LATIN_DIACRITICS {
        replaced = replaced.replace(from, to);
    }
    replaced
        .chars()
        .nfkd()
        .filter(|ch| canonical_combining_class(*ch) == 0)
        .collect()
}

fn apply_phonetic_overrides(name: &str) -> String {
    PHONETIC_OVERRIDES
        .iter()
        .find_map(|(from, to)| (*from == name).then_some((*to).to_owned()))
        .unwrap_or_else(|| name.to_owned())
}

fn strip_club_designators(name: &str) -> String {
    let mut name = name.to_owned();
    for prefix in ["club deportivo", "club sportivo", "club atletico"] {
        if let Some(rest) = name
            .strip_prefix(prefix)
            .and_then(|rest| rest.strip_prefix(' '))
        {
            name = trim_python(rest).to_owned();
            break;
        }
    }

    name = DOTTED_ABBREVIATION
        .replace_all(&name, |captures: &Captures<'_, str>| {
            let hit = captures.get(0).expect("a regex match has group zero");
            format!("{} ", hit.as_str().replace('.', ""))
        })
        .into_owned();
    name = DOT_BETWEEN_LETTERS.replace_all(&name, " ").into_owned();
    name = TRAILING_ABBREVIATION_DOT
        .replace_all(&name, " ")
        .into_owned();
    name = collapse_whitespace(&name);

    let mut words: Vec<&str> = name.split(is_python_whitespace).collect();
    if words.is_empty() {
        return name;
    }
    while words.len() > 1 && CLUB_DESIGNATORS.contains(&words[0]) {
        words.remove(0);
    }
    while words.len() > 1 && CLUB_DESIGNATORS.contains(&words[words.len() - 1]) {
        words.pop();
    }
    if words.is_empty() {
        name
    } else {
        words.join(" ")
    }
}

fn strip_neutral_venue(name: &str) -> String {
    let replaced = NEUTRAL_VENUE.replace_all(name, " ").into_owned();
    trim_python(&replaced).to_owned()
}

fn league_clean(name: &str) -> String {
    let name = remove_diacritics(&cyrillic_to_latin(&clean(name)));
    strip_neutral_venue(&name)
}

fn full_clean(name: &str) -> String {
    let name = clean(name);
    let name = cyrillic_to_latin(&name);
    let name = remove_diacritics(&name);
    let name = apply_phonetic_overrides(&name);
    let name = strip_club_designators(&name);
    strip_neutral_venue(&name)
}

/// A listing's teams in canonical spelling and the categories they carry.
#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct CanonicalFixture {
    pub home: String,
    pub away: String,
    /// Sorted unique tags such as `U19`, `Reserve`, `Women` and `Esports`.
    pub tags: Vec<String>,
}

#[derive(Debug, Clone, Default)]
struct TeamParse {
    base: String,
    age: String,
    reserve: bool,
    women: bool,
}

fn parse_team(name: &str, women_league: bool, bare_b_reserve: bool) -> TeamParse {
    let mut text = collapse_whitespace(name);
    text = SCORE_NOTE.replace_all(&text, "").into_owned();
    text = trim_python(&text).to_owned();
    let mut parse = TeamParse {
        base: text.clone(),
        ..TeamParse::default()
    };

    if let Some(jong) = JONG_PREFIX
        .captures(&text)
        .expect("the Jong-prefix pattern is valid")
    {
        text = jong
            .name("name")
            .expect("the Jong name is captured")
            .as_str()
            .to_owned();
        text = trim_python(&text).to_owned();
        parse.reserve = true;
    }

    if let Some(prefix) = PREFIX_MARKER
        .captures(&text)
        .expect("the prefix-marker pattern is valid")
    {
        let tag = prefix
            .name("tag")
            .expect("the prefix tag is captured")
            .as_str()
            .to_uppercase();
        text = prefix
            .name("name")
            .expect("the prefixed name is captured")
            .as_str()
            .to_owned();
        text = trim_python(&text).to_owned();
        if tag == "ML" {
            parse.age = "Youth".to_owned();
        } else if tag == "NŽ" || tag == "NZ" {
            parse.women = true;
        } else if tag == "R" || tag == "RE" {
            parse.reserve = true;
        } else {
            let digits: String = tag
                .chars()
                .rev()
                .take(2)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect();
            parse.age = format!("U{digits}");
        }
    }

    let mut changed = true;
    while changed && !text.is_empty() {
        changed = false;
        for marker in SUFFIX_MARKERS.iter() {
            let Some(hit) = marker
                .pattern
                .find(&text)
                .expect("the suffix-marker pattern is valid")
            else {
                continue;
            };
            if hit.start() == 0 {
                continue;
            }
            match marker.kind {
                "age" => {
                    let captures = marker
                        .pattern
                        .captures(&text)
                        .expect("the suffix-marker pattern is valid")
                        .expect("a suffix match has captures");
                    let age = captures.name("age").expect("the age is captured").as_str();
                    if !AGE_TAG
                        .is_match(&parse.age)
                        .expect("the age-tag pattern is valid")
                    {
                        parse.age = format!("U{age}");
                    }
                }
                "youth" => {
                    if parse.age.is_empty() {
                        parse.age = "Youth".to_owned();
                    }
                }
                "women" => parse.women = true,
                _ => parse.reserve = true,
            }
            text = rstrip_marker(&text[..hit.start()]);
            changed = true;
            break;
        }
        if !changed {
            if let Some(qualifier) = QUALIFIER_NOTE
                .find(&text)
                .expect("the qualifier-note pattern is valid")
            {
                if qualifier.start() > 0 {
                    text = trim_python(&text[..qualifier.start()]).to_owned();
                    changed = true;
                }
            }
        }
        if !changed && women_league {
            if let Some(hit) = WOMEN_LEAGUE_BARE_W
                .find(&text)
                .expect("the women's-league bare-W pattern is valid")
            {
                text = trim_python(&text[..hit.start()]).to_owned();
                parse.women = true;
                changed = true;
            }
        }
        if !changed && bare_b_reserve {
            if let Some(bare_b) = BARE_B.find(&text).expect("the bare-B pattern is valid") {
                if bare_b.start() > 0 {
                    text = trim_python(&text[..bare_b.start()]).to_owned();
                    parse.reserve = true;
                    changed = true;
                }
            }
        }
    }

    if let Some((_, nickname)) = RESERVE_NICKNAMES
        .iter()
        .find(|(key, _)| *key == raw_team_key(&text))
    {
        text = (*nickname).to_owned();
        parse.reserve = true;
    }
    if !text.is_empty() {
        parse.base = text;
    }
    parse
}

fn league_age(league: &str) -> String {
    if let Some(hit) = LEAGUE_AGE
        .captures(league)
        .expect("the league-age pattern is valid")
    {
        let age = ["a", "b", "c"]
            .iter()
            .find_map(|name| hit.name(name).map(|group| group.as_str()))
            .expect("one league-age alternative is captured");
        return format!("U{age}");
    }
    if LEAGUE_YOUTH_19
        .is_match(league)
        .expect("the U19 league pattern is valid")
    {
        "U19".to_owned()
    } else if LEAGUE_YOUTH_21
        .is_match(league)
        .expect("the U21 league pattern is valid")
    {
        "U21".to_owned()
    } else if LEAGUE_YOUTH_23
        .is_match(league)
        .expect("the U23 league pattern is valid")
    {
        "U23".to_owned()
    } else {
        String::new()
    }
}

fn has_age_tag(age: &str) -> bool {
    AGE_TAG.is_match(age).expect("the age-tag pattern is valid")
}

/// Rewrite one football listing into canonical team spellings and categories.
///
/// Team markers apply to their own team; categories stated by the competition
/// apply to both.  The result is idempotent.  An unknown book keeps a bare
/// trailing `B`; `reserve_by_age` is decided by the caller from the canonical
/// league id and is ignored when the league itself states a youth age.
pub fn canonicalize_fixture(
    home: &str,
    away: &str,
    league: &str,
    bookmaker: &str,
    reserve_by_age: bool,
) -> CanonicalFixture {
    let women_league = LEAGUE_WOMEN
        .is_match(league)
        .expect("the women's-league pattern is valid");
    let league_reserve = LEAGUE_RESERVE
        .is_match(league)
        .expect("the reserve-league pattern is valid");
    let league_age = league_age(league);
    let bare_b_reserve = !bookmaker.is_empty() && !BARE_B_INITIAL_BOOKS.contains(&bookmaker);

    let mut teams = [
        parse_team(home, women_league, bare_b_reserve),
        parse_team(away, women_league, bare_b_reserve),
    ];
    if reserve_by_age && league_age.is_empty() {
        for team in &mut teams {
            if !team.age.is_empty() {
                team.age.clear();
                team.reserve = true;
            }
        }
    }
    if !league_age.is_empty()
        && teams.iter().all(|team| {
            YOUTH_LETTER
                .is_match(&team.base)
                .expect("the youth-letter pattern is valid")
        })
    {
        for team in &mut teams {
            team.base = YOUTH_LETTER.replace_all(&team.base, "").into_owned();
            if team.age.is_empty() {
                team.age = "Youth".to_owned();
            }
        }
    }

    let mut tags = BTreeSet::new();
    let mut names = Vec::with_capacity(2);
    for team in &mut teams {
        if !league_age.is_empty() && !has_age_tag(&team.age) {
            team.age = league_age.clone();
        }
        team.reserve |= league_reserve;
        team.women |= women_league;
        let mut parts = vec![team.base.as_str()];
        if !team.age.is_empty() {
            parts.push(&team.age);
            tags.insert(team.age.clone());
        }
        if team.reserve {
            parts.push("II");
            tags.insert("Reserve".to_owned());
        }
        if team.women {
            parts.push("(W)");
            tags.insert("Women".to_owned());
        }
        names.push(parts.join(" "));
    }

    if ESPORTS_PATTERN
        .is_match(&format!("{home} {away} {league}"))
        .expect("the esports pattern is valid")
    {
        tags.insert("Esports".to_owned());
    }
    CanonicalFixture {
        home: names[0].clone(),
        away: names[1].clone(),
        tags: tags.into_iter().collect(),
    }
}

/// One team's canonical spelling when no competition is known (allowlists).
pub fn canonical_team_name(name: &str, bare_b_reserve: bool) -> String {
    let team = parse_team(name, false, bare_b_reserve);
    let mut parts = vec![team.base];
    if !team.age.is_empty() {
        parts.push(team.age);
    }
    if team.reserve {
        parts.push("II".to_owned());
    }
    if team.women {
        parts.push("(W)".to_owned());
    }
    parts.join(" ")
}

fn load_reverse_map(
    config: &Config,
    relative: &str,
    cleaner: fn(&str) -> String,
) -> IndexMap<String, String> {
    let mut reverse = IndexMap::new();
    let Some(file) = config.file(relative) else {
        return reverse;
    };
    let Some(mappings) = file.as_object() else {
        return reverse;
    };
    // serde_json's preserve_order feature keeps JSON declaration order.  An
    // IndexMap insert also mirrors Python dict assignment: a duplicate key is
    // updated in place without moving its fuzzy-candidate position.
    for (canonical, variations) in mappings {
        if canonical.starts_with('_') {
            continue;
        }
        let Some(variations) = variations.as_array() else {
            continue;
        };
        for variation in variations.iter().filter_map(serde_json::Value::as_str) {
            reverse.insert(cleaner(variation), canonical.clone());
        }
    }
    reverse
}

/// Multi-stage team/league normalizer for the Bosnian betting market.
///
/// The mapping indices are immutable for the life of the normalizer, so the
/// two per-scan memos only cache their own pure results: the same raw name in
/// gets the same canonical/cleaned name out. They exist because the whitelist
/// fuzzy fallback scans every team variation and `league_clean` is regex-heavy,
/// and one scan normalizes the same club or competition once per book.
#[derive(Debug)]
pub struct TeamNormalizer {
    team_reverse_map: IndexMap<String, String>,
    league_reverse_map: IndexMap<String, String>,
    country_reverse_map: IndexMap<String, String>,
    /// The fuzzy fallback's candidates in mapping insertion order, each with
    /// its `token_sort_join` form precomputed.  The same ~186 spellings are
    /// scored against every unmatched club, so folding them once per scan
    /// removes the repeated tokenise/sort/join from `normalize_team`.
    team_fuzzy_candidates: Vec<(String, String)>,
    team_memo: Mutex<HashMap<String, String>>,
    league_memo: Mutex<HashMap<String, String>>,
}

impl Clone for TeamNormalizer {
    fn clone(&self) -> Self {
        Self {
            team_reverse_map: self.team_reverse_map.clone(),
            league_reverse_map: self.league_reverse_map.clone(),
            country_reverse_map: self.country_reverse_map.clone(),
            team_fuzzy_candidates: self.team_fuzzy_candidates.clone(),
            team_memo: Mutex::new(Self::memo_snapshot(&self.team_memo)),
            league_memo: Mutex::new(Self::memo_snapshot(&self.league_memo)),
        }
    }
}

impl TeamNormalizer {
    fn memo_snapshot(memo: &Mutex<HashMap<String, String>>) -> HashMap<String, String> {
        memo.lock()
            .unwrap_or_else(|error| error.into_inner())
            .clone()
    }

    /// Build reverse indices from the mapping files already loaded by `Config`.
    /// Missing or malformed mapping files leave an empty index and therefore
    /// fail safe to cleaned names; this constructor never guesses a mapping.
    pub fn new(config: &Config) -> Self {
        let team_reverse_map = load_reverse_map(config, TEAM_MAPPINGS_FILE, full_clean);
        let league_reverse_map = load_reverse_map(config, LEAGUE_MAPPINGS_FILE, league_clean);
        let team_fuzzy_candidates = team_reverse_map
            .keys()
            .map(|name| (name.clone(), fuzzy::token_sort_join(name)))
            .collect();
        Self {
            team_reverse_map,
            league_reverse_map,
            // Python exposes this index but currently loads no country file.
            country_reverse_map: IndexMap::new(),
            team_fuzzy_candidates,
            team_memo: Mutex::new(HashMap::new()),
            league_memo: Mutex::new(HashMap::new()),
        }
    }

    /// Normalize a team to its canonical id, or the fully cleaned name.
    ///
    /// Exact lookup runs first (both post-strip and with the prefix retained),
    /// followed by token-sort fuzzy matching at the unchanged score cutoff 85.
    /// Equal fuzzy scores retain mapping insertion order.
    pub fn normalize_team(&self, name: &str) -> String {
        if name.is_empty() {
            return String::new();
        }
        if let Some(cached) = self
            .team_memo
            .lock()
            .unwrap_or_else(|error| error.into_inner())
            .get(name)
        {
            return cached.clone();
        }
        let value = self.compute_team(name);
        self.team_memo
            .lock()
            .unwrap_or_else(|error| error.into_inner())
            .insert(name.to_owned(), value.clone());
        value
    }

    fn compute_team(&self, name: &str) -> String {
        let cleaned = full_clean(name);
        if let Some(canonical) = self.team_reverse_map.get(&cleaned) {
            return canonical.clone();
        }
        let cleaned_with_prefix = remove_diacritics(&cyrillic_to_latin(&clean(name)));
        if let Some(canonical) = self.team_reverse_map.get(&cleaned_with_prefix) {
            return canonical.clone();
        }
        let query_join = fuzzy::token_sort_join(&cleaned);
        if let Some((matched, _)) =
            fuzzy::extract_one_token_sort_prepared(&query_join, &self.team_fuzzy_candidates, 85.0)
        {
            return self
                .team_reverse_map
                .get(matched)
                .cloned()
                .unwrap_or_else(|| matched.to_owned());
        }
        cleaned
    }

    /// Ambiguous raw league strings which must stay generic even when present
    /// in the mapping file.  Country-qualified variants still map exactly.
    pub const GENERIC_LEAGUE_RAW: &[&str] = &[
        "premier liga",
        "premijer liga",
        "premier league",
        "super liga",
        "superliga",
        "1. liga",
        "1.liga",
        "2. liga",
        "2.liga",
        "3. liga",
        "3.liga",
        "kup",
        "klubovi",
        "fudbal",
        "football",
        "soccer",
        "bundesliga",
        "prva liga",
    ];

    /// Normalize a competition to its canonical id.  There is deliberately no
    /// fuzzy fallback: a near-miss competition name is not identity proof.
    pub fn normalize_league(&self, league_name: &str) -> String {
        if league_name.is_empty() {
            return String::new();
        }
        if let Some(cached) = self
            .league_memo
            .lock()
            .unwrap_or_else(|error| error.into_inner())
            .get(league_name)
        {
            return cached.clone();
        }
        let value = self.compute_league(league_name);
        self.league_memo
            .lock()
            .unwrap_or_else(|error| error.into_inner())
            .insert(league_name.to_owned(), value.clone());
        value
    }

    fn compute_league(&self, league_name: &str) -> String {
        let cleaned = league_clean(league_name);
        if Self::GENERIC_LEAGUE_RAW.contains(&cleaned.as_str()) {
            return cleaned;
        }
        self.league_reverse_map
            .get(&cleaned)
            .cloned()
            .unwrap_or(cleaned)
    }

    /// Normalize a country name.  The current Python configuration has no
    /// country reverse index, so unknown countries use the full team cleaner.
    pub fn normalize_country(&self, country_name: &str) -> String {
        if country_name.is_empty() {
            return String::new();
        }
        let cleaned = full_clean(country_name);
        self.country_reverse_map
            .get(&cleaned)
            .cloned()
            .unwrap_or(cleaned)
    }

    /// Detect category markers in Python's stable output order: esports, age,
    /// reserve, women.  The bare `W` guard avoids `W Connection`.
    pub fn detect_special_category(&self, text: &str) -> Vec<String> {
        // Python's Unicode `re` treats the C0 information separators as
        // whitespace; Rust's regex engine does not.  Detection only observes
        // this text, so normalizing those four code points is lossless here.
        let regex_text: String = text
            .chars()
            .map(|ch| {
                if matches!(ch, '\u{1c}'..='\u{1f}') {
                    ' '
                } else {
                    ch
                }
            })
            .collect();
        let text = regex_text.as_str();
        let mut tags = Vec::new();
        if ESPORTS_PATTERN
            .is_match(text)
            .expect("the esports pattern is valid")
        {
            tags.push("Esports".to_owned());
        }
        if AGE_GROUP_PATTERN
            .is_match(text)
            .expect("the age-group pattern is valid")
        {
            if let Some(age) = AGE_NUMBER_PATTERN
                .captures(text)
                .expect("the age-number pattern is valid")
            {
                tags.push(format!(
                    "U{}",
                    age.get(1).expect("the age is captured").as_str()
                ));
            } else {
                tags.push("Youth".to_owned());
            }
        }
        if RESERVE_PATTERN
            .is_match(text)
            .expect("the reserve pattern is valid")
        {
            tags.push("Reserve".to_owned());
        }
        if WOMEN_PATTERN
            .is_match(text)
            .expect("the women pattern is valid")
        {
            tags.push("Women".to_owned());
        }
        tags
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::capabilities::Capabilities;
    use serde_json::{json, Value};
    use std::collections::BTreeMap;
    use std::path::PathBuf;

    fn config() -> Config {
        Config::load(env!("CARGO_MANIFEST_DIR")).expect("the repository configuration loads")
    }

    fn custom_config(team_mappings: Value, league_mappings: Value) -> Config {
        let capabilities: Capabilities =
            serde_json::from_str(include_str!("../config/engine_capabilities.json"))
                .expect("the capabilities fixture is valid");
        let mut files = BTreeMap::new();
        files.insert(TEAM_MAPPINGS_FILE.to_owned(), team_mappings);
        files.insert(LEAGUE_MAPPINGS_FILE.to_owned(), league_mappings);
        Config {
            root: PathBuf::new(),
            capabilities,
            files,
            errors: Vec::new(),
            deeplink_override: None,
        }
    }

    #[test]
    fn diacritics_cyrillic_and_phonetic_overrides_match_python() {
        let normalizer = TeamNormalizer::new(&config());
        for (input, expected) in [
            ("Željezničar", "fk_zeljeznicar"),
            ("Široki Brijeg", "nk_siroki_brijeg"),
            ("Velež Mostar", "fk_velez"),
            ("Црвена Звезда", "red_star_belgrade"),
            ("Чрвена Звезда", "red_star_belgrade"),
            ("Ђорђе", "djordje"),
            ("Čelzi", "chelsea"),
            ("Bajern Minhen", "bayern_munich"),
            ("Lajpcig", "rb_leipzig"),
            ("Mančester Junajted", "manchester_united"),
            ("Fenerbahçe", "fenerbahce"),
            ("Beşiktaş", "besiktas"),
        ] {
            assert_eq!(normalizer.normalize_team(input), expected, "{input}");
        }
    }

    #[test]
    fn prefix_stripping_and_unknown_team_fallback_match_python() {
        let normalizer = TeamNormalizer::new(&config());
        assert_eq!(normalizer.normalize_team("FK Sarajevo"), "fk_sarajevo");
        assert_eq!(normalizer.normalize_team("FC Barcelona"), "barcelona");
        assert_eq!(normalizer.normalize_team("F.K. Sarajevo"), "fk_sarajevo");
        assert_eq!(normalizer.normalize_team("R.B. Salzburg"), "salzburg");
        assert_eq!(normalizer.normalize_team("Univ.Craiova"), "univ craiova");
        assert_eq!(
            normalizer.normalize_team("Some Random Club FC"),
            "some random club"
        );
        assert_eq!(
            normalizer.normalize_team("  „Quoted\"  Team  "),
            "quoted team"
        );
        assert_eq!(normalizer.normalize_team("“Quoted” Team"), "“quoted” team");
        assert_eq!(normalizer.normalize_team(""), "");
    }

    #[test]
    fn league_mapping_is_exact_and_never_fuzzy() {
        let normalizer = TeamNormalizer::new(&config());
        for (input, expected) in [
            ("BiH - Premier Liga", "premier_liga_bih"),
            ("Premijer Liga BiH", "premier_liga_bih"),
            ("Liga Portugal", "primeira_liga"),
            ("Engleska - Premier liga", "premier_league"),
            ("2. Bundesliga", "bundesliga_2"),
            ("Vtora Liga", "bugarian_second_league"),
            ("Premier League", "premier league"),
            ("Bundesliga", "bundesliga"),
            ("Xyz Liga Prvaka Q", "xyz liga prvaka q"),
        ] {
            assert_eq!(normalizer.normalize_league(input), expected, "{input}");
        }
        assert_ne!(
            normalizer.normalize_league("AFC Champions League"),
            normalizer.normalize_league("UEFA Champions League")
        );
    }

    #[test]
    fn country_and_special_categories_follow_python_order() {
        let normalizer = TeamNormalizer::new(&config());
        assert_eq!(
            normalizer.normalize_country("Bosna i Hercegovina"),
            "bosna i hercegovina"
        );
        assert_eq!(
            normalizer.detect_special_category("Virtual U19 Reserve Women"),
            vec!["Esports", "U19", "Reserve", "Women"]
        );
        for text in [
            "Evrokup Ž",
            "Košarka EuroCup Women",
            "Alba Berlin Wom",
            "ITF W50 Heraklion GRE",
            "WTA 125 Cali",
        ] {
            assert!(
                normalizer
                    .detect_special_category(text)
                    .contains(&"Women".to_owned()),
                "{text}"
            );
        }
        assert!(!normalizer
            .detect_special_category("W Connection")
            .contains(&"Women".to_owned()));
        assert!(!normalizer
            .detect_special_category("W\u{1c}Connection")
            .contains(&"Women".to_owned()));
        assert_eq!(
            normalizer.detect_special_category("Under 21"),
            vec!["Youth"]
        );
        assert_eq!(
            normalizer.detect_special_category("Omladinci U-17"),
            vec!["U17"]
        );
    }

    #[test]
    fn mapping_collisions_update_in_place_and_fuzzy_ties_keep_insertion_order() {
        let mappings = json!({
            "first": ["gamma beta alpha"],
            "second": ["beta gamma alpha"]
        });
        let normalizer = TeamNormalizer::new(&custom_config(mappings, json!({})));
        assert_eq!(normalizer.normalize_team("alpha beta gamma"), "first");

        let mappings = json!({
            "first": ["shared name"],
            "second": ["shared name"]
        });
        let normalizer = TeamNormalizer::new(&custom_config(mappings, json!({})));
        assert_eq!(normalizer.normalize_team("shared name"), "second");
    }

    #[test]
    fn missing_mappings_fail_safe_and_comments_are_ignored() {
        let normalizer = TeamNormalizer::new(&custom_config(
            json!({"_comment": ["not a team"], "known": ["FC Known"]}),
            json!({"_comment": ["not a league"]}),
        ));
        assert_eq!(normalizer.normalize_team("FC Known"), "known");
        assert_eq!(normalizer.normalize_team("Unknown"), "unknown");
        assert_eq!(
            normalizer.normalize_league("Unknown League"),
            "unknown league"
        );
        assert_eq!(normalizer.normalize_country("FC Country"), "country");
    }

    #[test]
    fn league_reverse_index_has_no_cleaned_name_collisions() {
        let loaded = config();
        let normalizer = TeamNormalizer::new(&loaded);
        let mappings = loaded.file(LEAGUE_MAPPINGS_FILE).unwrap();
        let mut owners: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for (canonical, variations) in mappings.as_object().unwrap() {
            if canonical.starts_with('_') {
                continue;
            }
            for variation in variations
                .as_array()
                .unwrap()
                .iter()
                .filter_map(Value::as_str)
            {
                owners
                    .entry(league_clean(variation))
                    .or_default()
                    .insert(canonical.clone());
            }
        }
        let duplicates: Vec<_> = owners
            .into_iter()
            .filter(|(_, canonical_ids)| canonical_ids.len() > 1)
            .collect();
        assert!(duplicates.is_empty(), "{duplicates:?}");
        // Keep the normalizer alive so this test also exercises the same index.
        assert!(!normalizer.league_reverse_map.is_empty());
    }

    #[test]
    fn every_books_spelling_of_one_fixture_canonicalizes_alike() {
        let groups: &[(&[(&str, &str, &str, &str)], &[&str])] = &[
            (
                &[
                    ("Porto Y", "PSV J", "LIGA  ŠAMPIONA  MLADI", ""),
                    ("Porto U19", "PSV U19", "Liga šampiona mladi", ""),
                    ("ML/Porto", "PSV", "UEFA - LIGA MLADIH", ""),
                    (
                        "Porto/19",
                        "PSV/19",
                        "Medunarodne - Mladi - UEFA Omladinska liga",
                        "",
                    ),
                ],
                &["U19"],
            ),
            (
                &[
                    (
                        "Millwall M21",
                        "Sheffield Utd M21",
                        "ENGLESKA - LIGA KUP M21",
                        "",
                    ),
                    (
                        "Millwall U21",
                        "Sheffield Utd U21",
                        "ENGLAND Premier League Cup U21",
                        "",
                    ),
                    (
                        "U21/Millwall",
                        "Sheffield Utd",
                        "ENGLESKA - PREMIER LIGA KUP U21 - GRUPA F",
                        "",
                    ),
                    (
                        "21/Millwall",
                        "Sheffield Utd",
                        "ENGLESKI PREMIER LIGA KUP U21 - GRUPA F",
                        "",
                    ),
                    (
                        "Millwall/21",
                        "Sheffield Utd/21",
                        "Engleska (Am.) - Premier Liga Kup",
                        "",
                    ),
                ],
                &["U21"],
            ),
            (
                &[
                    ("Wigan M21", "Bolton M21", "ENGLESKA RAZVOJNA LIGA", ""),
                    (
                        "ML/Wigan",
                        "Bolton",
                        "ENGLESKA - PROFESSIONAL DEVELOPMENT",
                        "",
                    ),
                    ("21/Wigan", "Bolton", "ENGLESKA PROF. DEVELOPMENT", ""),
                ],
                &["U21"],
            ),
            (
                &[
                    ("Sturm Graz 2", "Ried", "Austrija 2", ""),
                    ("Sturm Graz (Am)", "Ried", "AUSTRIA 2", ""),
                    ("Sturm Graz (A)", "Ried", "Austrija - 2. Liga", ""),
                    ("Sturm Graz II", "Ried", "Austrija - 2. Liga", ""),
                ],
                &["Reserve"],
            ),
            (
                &[
                    ("Sarmiento 2", "Tigre 2", "Argentina Rezerve", ""),
                    ("R/Sarmiento", "Tigre", "ARGENTINA - 1.LIGA - REZERVE", ""),
                    (
                        "RE/Sarmiento",
                        "Tigre",
                        "ARGENTINSKA 1.LIGA REZERVE - GRUPA B",
                        "",
                    ),
                    ("Sarmiento/Rez.", "Tigre/Rez.", "Argentina - Rezerve", ""),
                ],
                &["Reserve"],
            ),
            (
                &[
                    ("Koge W", "Brondby W", "DANSKA 1 W", ""),
                    ("Koge W", "Brondby W", "Danska 1 Ž", ""),
                    ("NŽ/Koge", "Brondby", "DANSKA 1.LIGA (Ž)", ""),
                    ("Koge/Ž", "Brondby/Ž", "Danska - Elitedivisionen (Ž)", ""),
                    ("Koge (W)", "Brondby (W)", "Denmark 1 Women", ""),
                ],
                &["Women"],
            ),
            (
                &[
                    ("Anstey Nomads", "Macclesfield", "ENGLESKA - FA KUP", ""),
                    (
                        "Anstey Nomads",
                        "Macclesfield (1:1)",
                        "ENGLESKA - FA KUP - KVALIFIKACIJE",
                        "",
                    ),
                    (
                        "Anstey Nomads",
                        "Macclesfield [1.ut.1:1]",
                        "ENGLESKI FA KUP",
                        "",
                    ),
                ],
                &[],
            ),
            (
                &[
                    ("Feirense", "Benfica B", "Portugalija 2", "mdshop"),
                    (
                        "Feirense",
                        "Benfica [B]",
                        "PORTUGALSKA 2.LIGA",
                        "premier_kladionica",
                    ),
                    ("Feirense", "Benfica II", "PORTUGAL 2", "mbet"),
                ],
                &["Reserve"],
            ),
            (
                &[
                    ("Volendam", "Ajax II", "HOLANDIJA 2", "mozzartbet"),
                    ("Volendam", "Ajax 2", "Holandija 2", "mdshop"),
                    ("Volendam", "Jong Ajax", "NIZOZEMSKA - 2.LIGA", "sportplus"),
                    (
                        "Volendam",
                        "Jong Ajax",
                        "Holandija - Eerste Divisie",
                        "wwin",
                    ),
                ],
                &["Reserve"],
            ),
            (
                &[
                    (
                        "CD Estepona",
                        "Sevilla [B]",
                        "ŠPANJOLSKA 4.LIGA GRUPA 4",
                        "premier_kladionica",
                    ),
                    (
                        "CD Estepona",
                        "Sevilla B",
                        "ŠPANJOLSKA - 4.LIGA - GRUPA 4",
                        "sportplus",
                    ),
                    ("CD Estepona", "Sevilla B", "Spain 4 - Group 4", "maxbet"),
                ],
                &["Reserve"],
            ),
            (
                &[
                    ("Celta II", "Valladolid", "ŠPANIJA 2", "mozzartbet"),
                    (
                        "Celta [B]",
                        "Valladolid",
                        "ŠPANJOLSKA 2.LIGA",
                        "premier_kladionica",
                    ),
                    ("Celta B", "Valladolid", "ŠPANJOLSKA - 2.LIGA", "sportplus"),
                    ("Celta Fortuna", "Valladolid", "Španija - LaLiga 2", "wwin"),
                ],
                &["Reserve"],
            ),
            (
                &[
                    (
                        "Stuttgart [B]",
                        "Ingolstadt",
                        "NJEMAČKA 3.LIGA",
                        "premier_kladionica",
                    ),
                    ("Stuttgart II", "Ingolstadt", "Germany, 3. Liga", "betole"),
                    ("Stuttgart 2", "Ingolstadt", "Nemačka 3", "mdshop"),
                ],
                &["Reserve"],
            ),
            (
                &[
                    (
                        "Inter [U23]",
                        "Potenza",
                        "TALIJANSKA 3.LIGA GRUPA C",
                        "premier_kladionica",
                    ),
                    ("Inter U23", "Potenza", "Italy, Serie C - Group C", "betole"),
                ],
                &["U23"],
            ),
            (
                &[
                    ("Istiklol", "Al Arabi", "AFC", ""),
                    ("Istiklol", "Al Arabi (KW)", "AFC", ""),
                ],
                &[],
            ),
        ];
        for (listings, expected_tags) in groups {
            let results: Vec<_> = listings
                .iter()
                .map(|(home, away, league, book)| {
                    canonicalize_fixture(home, away, league, book, false)
                })
                .collect();
            assert!(
                results.iter().all(|result| result == &results[0]),
                "{results:?}"
            );
            assert_eq!(results[0].tags, *expected_tags);
        }
    }

    #[test]
    fn marker_lookalikes_and_book_specific_bare_b_stay_safe() {
        for (home, away, league, expected_home, expected_away, tags) in [
            (
                "Legia W.",
                "Slask W",
                "POLJSKA 1.LIGA",
                "Legia W.",
                "Slask W",
                vec![],
            ),
            (
                "Sheffield W.",
                "Notts County",
                "ENGLESKA 3",
                "Sheffield W.",
                "Notts County",
                vec![],
            ),
            (
                "Havant & W",
                "Bath",
                "ENGLAND 7 Southern",
                "Havant & W",
                "Bath",
                vec![],
            ),
            (
                "Roma",
                "Slovan B",
                "LIGA PRVAKA",
                "Roma",
                "Slovan B",
                vec![],
            ),
            (
                "Jagiellonia B",
                "Anderlecht",
                "EUROPSKA LIGA",
                "Jagiellonia B",
                "Anderlecht",
                vec![],
            ),
            (
                "Bodo/Glimt",
                "Valerenga",
                "NORWAY 1",
                "Bodo/Glimt",
                "Valerenga",
                vec![],
            ),
            (
                "Gimnasia Y",
                "Ferro",
                "Argentina 2",
                "Gimnasia Y",
                "Ferro",
                vec![],
            ),
            (
                "Willem II",
                "Ajax",
                "Holandija 1",
                "Willem II",
                "Ajax",
                vec!["Reserve"],
            ),
        ] {
            let result = canonicalize_fixture(home, away, league, "", false);
            assert_eq!(result.home, expected_home);
            assert_eq!(result.away, expected_away);
            assert_eq!(
                result.tags,
                tags.into_iter().map(str::to_owned).collect::<Vec<_>>()
            );
        }
        for (home, away, book) in [
            ("Jagiellonia B", "Anderlecht", "premier_kladionica"),
            ("Roma", "Slovan B", "premier_kladionica"),
            ("Roma", "Slovan B.", "sportplus"),
            ("Steaua B.", "Chindia Tar.", "sportplus"),
            ("Termalica B B.", "Polonia B.", "sportplus"),
            ("Club b", "Other", "maxbet"),
        ] {
            let result = canonicalize_fixture(home, away, "x", book, false);
            assert_eq!(
                (result.home, result.away, result.tags),
                (home.to_owned(), away.to_owned(), vec![])
            );
        }
    }

    #[test]
    fn canonicalization_is_idempotent_and_allowlist_entries_are_canonical() {
        for (home, away, league) in [
            ("U21/Millwall", "Sheffield Utd.", "PREMIER LIGA KUP U21"),
            ("Brisbane Roar/Ž", "Perth/Ž", "Australija"),
            ("Porto Y", "PSV J", "LIGA ŠAMPIONA MLADI"),
            ("ML/Wigan", "Bolton", "nothing about age"),
            ("Benfica [B]", "Austria Wien (A)", "x"),
        ] {
            let once = canonicalize_fixture(home, away, league, "", false);
            let twice = canonicalize_fixture(&once.home, &once.away, league, "", false);
            assert_eq!(once, twice);
        }
        assert_eq!(
            canonical_team_name("Rapid Vienna (Am)", false),
            "Rapid Vienna II"
        );
        assert_eq!(canonical_team_name("Benfica [B]", false), "Benfica II");
        assert_eq!(
            canonical_team_name("Brisbane Roar/Ž", false),
            "Brisbane Roar (W)"
        );
        assert_eq!(
            canonical_team_name("Fluminense [1.ut.2:1]", false),
            "Fluminense"
        );
        for name in ["Wombat FC", "W Connection", "Womack"] {
            assert_eq!(canonical_team_name(name, false), name);
        }
        assert_eq!(canonical_team_name("Wolfsburg Wom", false), "Wolfsburg (W)");
        assert_eq!(canonical_team_name("Napoli Wom. (W)", false), "Napoli (W)");
    }

    #[test]
    fn reserve_by_age_is_scoped_and_youth_competitions_keep_their_age() {
        for name in ["Gent U23", "Gent/21"] {
            let result = canonicalize_fixture(name, "Francs Borains", "x", "", true);
            assert_eq!(result.home, "Gent II");
            assert_eq!(result.tags, vec!["Reserve".to_owned()]);
        }
        let italian = canonicalize_fixture("Inter U23", "Potenza", "x", "", false);
        assert_eq!(italian.home, "Inter U23");
        assert_eq!(italian.tags, vec!["U23".to_owned()]);
        let youth = canonicalize_fixture("Gent", "Brugge", "Liga mladi U19", "", true);
        assert_eq!(youth.tags, vec!["U19"]);
        let dotted = canonicalize_fixture(
            "FAC Wien",
            "Austria W.II",
            "AUSTRIJA 2",
            "mozzartbet",
            false,
        );
        assert_eq!(dotted.away, "Austria W. II");
        assert_eq!(dotted.tags, vec!["Reserve".to_owned()]);
        assert_eq!(
            RESERVE_AGE_COMPETITIONS,
            ["auto_belgija_challenger_pro_league"]
        );
    }
}
