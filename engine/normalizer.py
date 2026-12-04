"""
Team and League Name Normalizer

6-Stage Pipeline:
  1. Clean       — lowercase, strip, collapse whitespace, remove quotes
  2. Cyrillic    — Serbian Cyrillic → Latin transliteration
  3. Diacritics  — ž→z, č→c, š→s, ü→u, etc.
  4. Phonetic    — Bosnian phonetic overrides ("Čelzi" → "chelsea")
  5. Prefix strip — Remove FK, FC, NK, etc.
  6. Lookup      — Exact match in reverse map → canonical ID
     Fuzzy       — rapidfuzz fallback if no exact match (score ≥ 85)
"""

import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from engine.name_keys import raw_team_key

logger = logging.getLogger(__name__)

MAPPINGS_DIR = os.path.join(os.path.dirname(__file__), "..", "config")
TEAM_MAPPINGS_FILE = os.path.join(MAPPINGS_DIR, "team_mappings.json")
LEAGUE_MAPPINGS_FILE = os.path.join(MAPPINGS_DIR, "league_mappings.json")


# ---------------------------------------------------------------------------
# Transliteration tables
# ---------------------------------------------------------------------------

LATIN_DIACRITICS: dict[str, str] = {
    # Bosnian/Croatian/Serbian
    'č': 'c', 'ć': 'c', 'đ': 'dj', 'š': 's', 'ž': 'z',
    'Č': 'C', 'Ć': 'C', 'Đ': 'Dj', 'Š': 'S', 'Ž': 'Z',
    # German
    'ä': 'a', 'ö': 'o', 'ü': 'u', 'Ä': 'A', 'Ö': 'O', 'Ü': 'U', 'ß': 'ss',
    # Spanish/Portuguese
    'ñ': 'n', 'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u',
    'Á': 'A', 'É': 'E', 'Í': 'I', 'Ó': 'O', 'Ú': 'U', 'Ñ': 'N',
    # French/Italian
    'à': 'a', 'è': 'e', 'ì': 'i', 'ò': 'o', 'ù': 'u',
    'â': 'a', 'ê': 'e', 'î': 'i', 'ô': 'o', 'û': 'u',
    'ë': 'e', 'ï': 'i',
    # Scandinavian
    'ø': 'o', 'å': 'a', 'æ': 'ae', 'Ø': 'O', 'Å': 'A', 'Æ': 'AE',
    # Turkish
    'ğ': 'g', 'ı': 'i', 'Ğ': 'G', 'İ': 'I',
}

CYRILLIC_TO_LATIN: dict[str, str] = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'ђ': 'dj',
    'е': 'e', 'ж': 'z', 'з': 'z', 'и': 'i', 'ј': 'j', 'к': 'k',
    'л': 'l', 'љ': 'lj', 'м': 'm', 'н': 'n', 'њ': 'nj', 'о': 'o',
    'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'ћ': 'c', 'у': 'u',
    'ф': 'f', 'х': 'h', 'ц': 'c', 'ч': 'c', 'џ': 'dz', 'ш': 's',
    # uppercase
    'А': 'A', 'Б': 'B', 'В': 'V', 'Г': 'G', 'Д': 'D', 'Ђ': 'Dj',
    'Е': 'E', 'Ж': 'Z', 'З': 'Z', 'И': 'I', 'Ј': 'J', 'К': 'K',
    'Л': 'L', 'Љ': 'Lj', 'М': 'M', 'Н': 'N', 'Њ': 'Nj', 'О': 'O',
    'П': 'P', 'Р': 'R', 'С': 'S', 'Т': 'T', 'Ћ': 'C', 'У': 'U',
    'Ф': 'F', 'Х': 'H', 'Ц': 'C', 'Ч': 'C', 'Џ': 'Dz', 'Ш': 'S',
}

PHONETIC_OVERRIDES: dict[str, str] = {
    "mancester junajted": "manchester united",
    "mancester siti": "manchester city",
    "celzi": "chelsea",
    "njukasl": "newcastle",
    "liverpul": "liverpool",
    "bajern minhen": "bayern munchen",
    "barselona": "barcelona",
    "atletiko madrid": "atletico madrid",
    "pari sen zermen": "paris saint germain",
    "juventus torino": "juventus",
    "lacio": "lazio",
    "dortmund": "borussia dortmund",
    "lajpcig": "rb leipzig",
    "arsenal london": "arsenal",
    "crvena zvezda": "red star belgrade",
    "zvezda": "red star belgrade",
}

# Club type designators — stripped from prefixes and suffixes
CLUB_DESIGNATORS: set[str] = {
    "fk", "fc", "nk", "hšk", "hsk", "sc", "sk", "bk", "if",
    "gnk", "rnk", "hnk", "ofk", "tsc", "rfk", "ask", "bsc",
    "afc", "ssc", "acf", "us", "as", "og", "cd", "cf", "ca",
    "rc", "rcd", "ud", "sd", "sp", "ss", "cs", "deportivo", "atletico",
    # Swedish / Austrian / German suffixes observed on WWIN/Sportplus/MDShop (vision 2026-08-20)
    "aif", "sv", "rb", "vfb", "tsg", "ssv", "ksv", "asv", "ev", "osk",
    "wac", "skn", "scr", "aks",
    "ac", "cfc", "bfc", "rfc", "vfl", "fsv", "ssg", "usc", "tss",
}

# Patterns for special categories (also used by base scraper)
AGE_GROUP_PATTERN = re.compile(
    r'\b(U-?\d{2}|Under[\s-]?\d{2}|Omladinci|Kadeti|Juniori|Pioniri)\b',
    re.IGNORECASE,
)
RESERVE_PATTERN = re.compile(
    r'\b(Rezerve|Reserves?|II\b|B\s*tim|2nd|Drugi?\s*tim)\b',
    re.IGNORECASE,
)
# 'W' alone is a women's marker only when NOT followed by a letter — avoids
# false positives on clubs like "W Connection" (Trinidad men's club).
WOMEN_PATTERN = re.compile(
    # "Ž"/"Wom" are the forms NSoft and MaxBet use for a women's competition
    # ("Evrokup Ž", "Alba Berlin Wom"). The bare "W" still requires that it is
    # not the first letter of a following word, so "W Connection" stays a men's
    # club.
    r'\b(Žene|Ženski|Ž|Women|Wom|Ladies|WTA)\b'
    r'|(?:\bITF\s+W\d{1,3}\b)'
    r'|(?:\bW\b)(?!\s*[A-Za-z])',
    re.IGNORECASE,
)
ESPORTS_PATTERN = re.compile(
    r'\b(SRL|Simulated Reality|Esoccer|Cyber|E-?sports?|Virtual)\b',
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Fixture canonicalization
#
# Every book marks youth, reserve and women's sides in its own way, and some
# append notes that are not part of a club's name at all (measured on the
# 2026-10-20 prematch scan):
#
#   Mozzartbet   "Porto Y" / "PSV J" (youth league), "Millwall M21"
#   NSoft        "Porto U19", "Sturm Graz 2", "Porto B"
#   MBet         "FC Porto U19", "Sturm Graz (Am)", "Al Ahli (UAE)"
#   SportPlus    "ML/Porto", "U21/Millwall", "R/Sarmiento", "NŽ/Vaxjo",
#                "Macclesfield (1:1)"
#   Premier      "ML/FC Porto", "21/Wigan", "RE/Guarani", "Benfica [B]" (= "Benfica B"),
#                "Fluminense [1.ut.2:1]"
#   WWIN         "Porto/19", "Torque/Rez.", "Brisbane Roar/Ž", "Sturm Graz (A)",
#                "Al Arabi (KW)"
#
# The certainty gate compares raw names, so each of these was a pair a human had
# to approve by hand (the allowlist holds dozens: "Benfica B|Benfica [B]",
# "Rapid 2|Rapid Vienna (Am)", "Middlesbrough U21|Middlesbrough/21"), and the
# category tags disagreed between books ("M21" was not an age marker, "Legia W."
# was tagged Women), which is a hard reject. Canonicalization rewrites a listing
# to `<base name> [U<age>|Youth] [II] [(W)]` and derives its tags from the same
# parse, so every book spells a category the same way.
# ---------------------------------------------------------------------------

_AGE_TAG = re.compile(r"^U\d{2}$")
# Notes that are never part of a club's name: a first-leg or aggregate score.
_SCORE_NOTE = re.compile(
    r"\s*\(\s*\d+\s*[:\-]\s*\d+\s*\)|\s*\[[^\]]*?\d+\s*:\s*\d+[^\]]*\]"
)
# A marker written in front of the name: "ML/Porto", "U21/Millwall", "21/Wigan".
_PREFIX_MARKER = re.compile(r"^(?P<tag>ML|NŽ|NZ|RE|R|U?\d{2})/(?P<name>\S.*)$", re.IGNORECASE)
# Markers written after the name, tried in order until none applies.
_SUFFIX_MARKERS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"/(?P<age>\d{2})$"), "age"),
    (re.compile(r"/(?:Ž|Z)$", re.IGNORECASE), "women"),
    (re.compile(r"/Rez\.?$", re.IGNORECASE), "reserve"),
    (re.compile(r"\s*\((?:W|Ž|Women|Žene)\)$", re.IGNORECASE), "women"),
    (re.compile(r"\s*\((?:Am\.?|A|Res\.?|Rez\.?)\)$", re.IGNORECASE), "reserve"),
    # Premier marks every reserve side "[B]" ("Sevilla [B]", "Hoffenheim [B]",
    # "Dinamo [B]"), where the other books write "Sevilla B", "Hoffenheim II"
    # or "Dinamo Zagreb II" (SR12-1).
    (re.compile(r"\s*\[B\]$"), "reserve"),
    (re.compile(r"\s*\((?:U|M|Sub)-?(?P<age>\d{2})\)$", re.IGNORECASE), "age"),
    # Premier's age bracket: "Inter [U23]" is everyone else's "Inter U23".
    (re.compile(r"\s*\[(?:U|M|Sub)?-?(?P<age>\d{2})\]$", re.IGNORECASE), "age"),
    (re.compile(r"(?:\s+|(?<=\.))(?:U|M|Sub)-?(?P<age>\d{2})$", re.IGNORECASE), "age"),
    (re.compile(r"\s+Youth$", re.IGNORECASE), "youth"),
    (re.compile(r"\s+(?:Women|Žene)$", re.IGNORECASE), "women"),
    # MBet (and Mozzartbet live) abbreviate the marker as "Wom"/"Wom." on top
    # of the "(W)" bracket: "Arsenal Wom. (W)" is the same club as "Arsenal (W)".
    # M10-3: the M10-2 audit measured this as the largest single spelling gap.
    (re.compile(r"\s+Wom\.?$", re.IGNORECASE), "women"),
    # A bare trailing "B" is not here: it depends on the book (`_BARE_B`).
    # Premier's "Jagiellonia B", "Slovan B" and "Polonia B" are Bialystok,
    # Bratislava and Bytom, senior clubs.
    (re.compile(r"\s+(?:II|2)$"), "reserve"),
    # Mozzartbet joins the marker to an abbreviation: "Austria W.II".
    (re.compile(r"(?<=\.)II$"), "reserve"),
]
# A bracketed country or venue note ("(KSA)", "(Arg)", "(N)"), checked after the
# markers above so "(Am)" and "(W)" are never read as countries.
_QUALIFIER_NOTE = re.compile(r"\s*\((?:[A-Za-z]{1,4}\.?)\)$")
# Single letters that mean a youth side only inside a youth competition
# (Mozzartbet's "Porto Y" / "PSV J"); elsewhere "Gimnasia Y" is Jujuy.
_YOUTH_LETTER = re.compile(r"\s+[JY]$")
# The Dutch and Belgian reserve prefix: "Jong Ajax" is Mozzartbet's "Ajax II"
# and NSoft's "Ajax 2" (SR12-1, measured 2026-11-18).
_JONG_PREFIX = re.compile(r"^Jong\s+(?P<name>\S.*)$", re.IGNORECASE)
# A bare trailing capital "B" (no dot). Every book but Premier writes a reserve
# side this way ("Sevilla B", "Gent B", "Celta B") and a city initial with a
# dot ("Slovan B.", "Steaua B."); Premier writes its reserves "[B]" and uses a
# bare "B" for the initial ("Jagiellonia B", "Slovan B", "Polonia B").
_BARE_B = re.compile(r"\s+B$")
BARE_B_INITIAL_BOOKS = frozenset({"premier_kladionica"})
# Senior competitions (canonical league id) where a side marked with an age is
# the club's reserve side: in Belgium's Challenger Pro League "Gent U23",
# "Gent/21", "Gent B", "KAA Gent II" and "Gent [B]" are one club (2026-11-18
# scan).
RESERVE_AGE_COMPETITIONS = frozenset({"auto_belgija_challenger_pro_league"})
# Reserve sides one book calls by their own name while the others use the
# parent club plus a marker, each seen on the 2026-11-18 prematch scan.
_RESERVE_NICKNAMES = {
    "club nxt": "Club Brugge",
    "anderlecht futures": "Anderlecht",
    "celta fortuna": "Celta",
    "valladolid promesas": "Valladolid",
    "young violets wien": "Austria Wien",
}

_LEAGUE_WOMEN = re.compile(
    r"\b(?:Women|Womens|Žene|Ženska|Ženski|Feminin\w*|Femenin\w*|NWSL|WSL)\b"
    r"|\((?:Ž|W)\)|(?<!\w)Ž(?!\w)|(?<![\w.&'])W(?![\w.'])",
    re.IGNORECASE,
)
_LEAGUE_RESERVE = re.compile(r"\b(?:Rezerv\w*|Reserv\w*)\b", re.IGNORECASE)
_LEAGUE_AGE = re.compile(
    r"\b(?:U|M|Sub)-?(?P<a>\d{2})\b|\bdo\s+(?P<b>\d{2})\b|\bunder\s*(?P<c>\d{2})\b",
    re.IGNORECASE,
)
_LEAGUE_YOUTH_19 = re.compile(r"\b(?:mladi|mladih|youth|omladin\w*|junior\w*)\b", re.IGNORECASE)
_LEAGUE_YOUTH_21 = re.compile(r"\b(?:development|razvojn\w*)\b", re.IGNORECASE)
_LEAGUE_YOUTH_23 = re.compile(r"\brevelac\w*\b", re.IGNORECASE)


@dataclass(frozen=True)
class CanonicalFixture:
    """A listing's teams in the canonical spelling, and the categories they carry."""

    home: str
    away: str
    tags: tuple[str, ...]


@dataclass
class _TeamParse:
    base: str
    age: str = ""        # "U21", or "Youth" when the age is not stated
    reserve: bool = False
    women: bool = False


def _parse_team(name: str, women_league: bool, bare_b_reserve: bool = False) -> _TeamParse:
    """Split a raw team name into its base name and category markers.

    ``bare_b_reserve`` says the book writes a reserve side "X B" (see
    ``_BARE_B``); without it a bare trailing "B" is left alone.
    """
    text = " ".join(str(name or "").split())
    text = _SCORE_NOTE.sub("", text).strip()
    parse = _TeamParse(base=text)

    jong = _JONG_PREFIX.match(text)
    if jong:
        text = jong.group("name").strip()
        parse.reserve = True

    prefix = _PREFIX_MARKER.match(text)
    if prefix:
        tag = prefix.group("tag").upper()
        text = prefix.group("name").strip()
        if tag == "ML":
            parse.age = "Youth"
        elif tag in ("NŽ", "NZ"):
            parse.women = True
        elif tag in ("R", "RE"):
            parse.reserve = True
        else:
            parse.age = f"U{tag[-2:]}"

    changed = True
    while changed and text:
        changed = False
        for pattern, kind in _SUFFIX_MARKERS:
            hit = pattern.search(text)
            if not hit or hit.start() == 0:
                continue
            if kind == "age":
                parse.age = parse.age if _AGE_TAG.match(parse.age) else f"U{hit.group('age')}"
            elif kind == "youth":
                parse.age = parse.age or "Youth"
            elif kind == "women":
                parse.women = True
            else:
                parse.reserve = True
            text = text[: hit.start()].rstrip(" /")
            changed = True
            break
        if not changed:
            qualifier = _QUALIFIER_NOTE.search(text)
            if qualifier and qualifier.start() > 0:
                text = text[: qualifier.start()].rstrip()
                changed = True
        if not changed and women_league and re.search(r"\s+W$", text):
            # A bare trailing "W" is a women's marker only inside a women's
            # competition; elsewhere it abbreviates Warsaw, Wroclaw, Wanderers.
            text = text[:-1].rstrip()
            parse.women = True
            changed = True
        if not changed and bare_b_reserve:
            bare_b = _BARE_B.search(text)
            if bare_b and bare_b.start() > 0:
                text = text[: bare_b.start()].rstrip()
                parse.reserve = True
                changed = True
    nickname = _RESERVE_NICKNAMES.get(raw_team_key(text))
    if nickname:
        text = nickname
        parse.reserve = True
    parse.base = text or parse.base
    return parse


def _league_age(league: str) -> str:
    hit = _LEAGUE_AGE.search(league)
    if hit:
        return f"U{hit.group('a') or hit.group('b') or hit.group('c')}"
    if _LEAGUE_YOUTH_19.search(league):
        return "U19"
    if _LEAGUE_YOUTH_21.search(league):
        return "U21"
    if _LEAGUE_YOUTH_23.search(league):
        return "U23"
    return ""


def canonicalize_fixture(
    home: str,
    away: str,
    league: str = "",
    bookmaker: str = "",
    reserve_by_age: bool = False,
) -> CanonicalFixture:
    """Rewrite one listing into the canonical team spelling, with its categories.

    Team markers apply to their own team; a category the competition states
    ("Liga šampiona mladi", "Argentina Reserve League", "Danska 1 Ž") applies
    to both. The result is idempotent: canonicalizing a canonical listing
    returns it unchanged.

    ``bookmaker`` selects the book's bare-"B" convention (``_BARE_B``); an
    unknown book keeps a bare "B" as part of the name. ``reserve_by_age``
    says the competition is a senior one whose age-marked sides are reserve
    sides (Belgium's second tier, where "Gent U23" is "KAA Gent II"); the
    caller decides it from the canonical league id.
    """
    league = league or ""
    women_league = bool(_LEAGUE_WOMEN.search(league))
    league_reserve = bool(_LEAGUE_RESERVE.search(league))
    league_age = _league_age(league)
    bare_b_reserve = bool(bookmaker) and bookmaker not in BARE_B_INITIAL_BOOKS

    teams = [
        _parse_team(home, women_league, bare_b_reserve),
        _parse_team(away, women_league, bare_b_reserve),
    ]
    if reserve_by_age and not league_age:
        for team in teams:
            if team.age:
                team.age = ""
                team.reserve = True
    if league_age and all(_YOUTH_LETTER.search(t.base) for t in teams):
        for team in teams:
            team.base = _YOUTH_LETTER.sub("", team.base)
            team.age = team.age or "Youth"

    tags: set[str] = set()
    names: list[str] = []
    for team in teams:
        if league_age and not _AGE_TAG.match(team.age):
            team.age = league_age
        team.reserve = team.reserve or league_reserve
        team.women = team.women or women_league
        parts = [team.base]
        if team.age:
            parts.append(team.age)
            tags.add(team.age)
        if team.reserve:
            parts.append("II")
            tags.add("Reserve")
        if team.women:
            parts.append("(W)")
            tags.add("Women")
        names.append(" ".join(parts))
    if ESPORTS_PATTERN.search(f"{home} {away} {league}"):
        tags.add("Esports")
    return CanonicalFixture(home=names[0], away=names[1], tags=tuple(sorted(tags)))


def canonical_team_name(name: str, bare_b_reserve: bool = False) -> str:
    """One team's canonical spelling when no competition is known (allowlist entries)."""
    team = _parse_team(name, women_league=False, bare_b_reserve=bare_b_reserve)
    parts = [team.base]
    if team.age:
        parts.append(team.age)
    if team.reserve:
        parts.append("II")
    if team.women:
        parts.append("(W)")
    return " ".join(parts)


class TeamNormalizer:
    """
    Multi-stage team/league name normalizer for the Bosnian betting market.

    Handles:
    - Bosnian/Croatian/Serbian diacritics (č, ć, đ, š, ž)
    - Serbian Cyrillic → Latin transliteration
    - Bosnian phonetic transliterations of foreign names ("Čelzi" → "chelsea")
    - Club prefix stripping (FK, FC, NK, etc.)
    - Neutral venue markers (N)
    - Known mapping lookup + fuzzy fallback
    """

    def __init__(self) -> None:
        self.team_mappings: dict[str, list[str]] = {}
        self.team_reverse_map: dict[str, str] = {}   # cleaned_variation → canonical_id
        self.league_mappings: dict[str, list[str]] = {}
        self.league_reverse_map: dict[str, str] = {}  # cleaned_variation → canonical_id
        self.country_reverse_map: dict[str, str] = {}
        self._load_mappings()

    def _load_mappings(self) -> None:
        """Load all mapping JSON files and build reverse indices."""
        # Team mappings
        if os.path.exists(TEAM_MAPPINGS_FILE):
            with open(TEAM_MAPPINGS_FILE, encoding="utf-8") as f:
                self.team_mappings = json.load(f)
            count = 0
            for canonical_id, variations in self.team_mappings.items():
                if canonical_id.startswith("_"):
                    continue
                for name in variations:
                    cleaned = self._full_clean(name)
                    self.team_reverse_map[cleaned] = canonical_id
                    count += 1
            logger.info(f"Loaded {len(self.team_mappings)} team mappings ({count} variations)")
        else:
            logger.warning(f"team_mappings.json not found at {TEAM_MAPPINGS_FILE}")

        # League mappings
        if os.path.exists(LEAGUE_MAPPINGS_FILE):
            with open(LEAGUE_MAPPINGS_FILE, encoding="utf-8") as f:
                self.league_mappings = json.load(f)
            count = 0
            for canonical_id, variations in self.league_mappings.items():
                if canonical_id.startswith("_"):
                    continue
                for name in variations:
                    cleaned = self._league_clean(name)
                    self.league_reverse_map[cleaned] = canonical_id
                    count += 1
            logger.info(f"Loaded {len(self.league_mappings)} league mappings ({count} variations)")
        else:
            logger.warning(f"league_mappings.json not found at {LEAGUE_MAPPINGS_FILE}")

    # -------------------------------------------------------------------------
    # Cleaning stages
    # -------------------------------------------------------------------------

    def _clean(self, name: str) -> str:
        """Stage 1: lowercase, strip, collapse whitespace, remove quotes."""
        name = str(name).strip().lower()
        name = re.sub(r'\s+', ' ', name)
        name = re.sub(r'[""„"\'`]', '', name)
        return name

    def _cyrillic_to_latin(self, name: str) -> str:
        """Stage 2: Convert Cyrillic characters to Latin equivalents."""
        result = []
        for char in name:
            mapped = CYRILLIC_TO_LATIN.get(char)
            if mapped:
                result.append(mapped.lower())
            else:
                result.append(char)
        return ''.join(result)

    def _remove_diacritics(self, name: str) -> str:
        """Stage 3: Remove diacritics (ž→z, č→c, š→s, ü→u, etc.)."""
        for diacritic, replacement in LATIN_DIACRITICS.items():
            name = name.replace(diacritic.lower(), replacement.lower())
        # Final unicode normalization for anything missed
        nfkd = unicodedata.normalize('NFKD', name)
        return ''.join(c for c in nfkd if not unicodedata.combining(c))

    def _apply_phonetic_overrides(self, name: str) -> str:
        """Stage 4: Apply Bosnian phonetic transliteration overrides."""
        return PHONETIC_OVERRIDES.get(name, name)

    def _strip_club_designators(self, name: str) -> str:
        """Stage 5: Remove common club prefix/suffix designators (FK, FC, etc.)."""
        MULTI_PREFIXES = ["club deportivo", "club sportivo", "club atletico"]
        for prefix in MULTI_PREFIXES:
            if name.startswith(prefix + " "):
                name = name[len(prefix) + 1:].strip()
                break

        # Dotted abbreviations like "R.B. Salzburg" -> "rb salzburg" -> strip "rb"
        # and "Univ.Craiova" -> "univ craiova" (dot between words without space)
        # Remove dots between letters before splitting, keep dot in "1. liga" leagues
        # but for teams we can safely turn "r.b." -> "rb ".
        # This is team-specific; league names keep dots via separate path.
        # Here we normalize dotted team tokens: "r.b." -> "rb" and "univ.craiova" -> "univ craiova"
        name = re.sub(r"\b([a-z]\.)+", lambda m: m.group(0).replace(".", "") + " ", name)
        # General dot between word characters without space (e.g. "Univ.Craiova" -> "Univ Craiova")
        name = re.sub(r"(?<=[a-z])\.(?=[a-z])", " ", name, flags=re.IGNORECASE)
        # Trailing abbreviation dot (e.g. "Univ. Craiova" -> "Univ Craiova", "Lech P." -> "Lech P")
        name = re.sub(r"(?<=[a-z])\.(?=\s|$)", " ", name, flags=re.IGNORECASE)
        name = re.sub(r"\s+", " ", name).strip()

        words = name.split()
        if not words:
            return name

        # Strip leading designator (repeated, e.g. "fc salzburg")
        while len(words) > 1 and words[0] in CLUB_DESIGNATORS:
            words = words[1:]
        # Strip trailing designator (repeated, e.g. "kapfenberg sv", "mjallby aif")
        while len(words) > 1 and words[-1] in CLUB_DESIGNATORS:
            words = words[:-1]
        # Also strip dotted combos left as single token like "rb" after dot removal
        # and handle "lillestrom" vs "lillestrom" already clean

        return ' '.join(words) if words else name

    def _strip_neutral_venue(self, name: str) -> str:
        """Remove neutral venue indicators like (N), [N], (n)."""
        return re.sub(r'\s*[\(\[]n[\)\]]\s*', ' ', name, flags=re.IGNORECASE).strip()

    def _league_clean(self, name: str) -> str:
        """Clean a competition name: like a team name, minus club designators.

        Stripping "AFC"/"FC" is right for clubs and wrong for competitions:
        "AFC Champions League" became "champions league" and resolved to UEFA's.
        """
        name = self._remove_diacritics(self._cyrillic_to_latin(self._clean(name)))
        return self._strip_neutral_venue(name).strip()

    def _full_clean(self, name: str) -> str:
        """Run all cleaning stages to produce a normalized string."""
        name = self._clean(name)
        name = self._cyrillic_to_latin(name)
        name = self._remove_diacritics(name)
        name = self._apply_phonetic_overrides(name)
        name = self._strip_club_designators(name)
        name = self._strip_neutral_venue(name)
        return name.strip()

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def normalize_team(self, name: str) -> str:
        """
        Normalize a team name to a canonical ID.

        Returns canonical team ID if found in mappings,
        otherwise returns cleaned name as fallback. The lookup is not scoped by
        league: `config/team_mappings.json` carries no league, so the old
        `league_scope` argument was accepted and ignored (removed, M10-18).
        """
        if not name:
            return ""

        # Stage 1-5: full clean
        cleaned = self._full_clean(name)

        # Stage 6: exact lookup (post-strip)
        if cleaned in self.team_reverse_map:
            return self.team_reverse_map[cleaned]

        # Also try with prefix still attached (e.g. "fk sarajevo")
        cleaned_with_prefix = self._remove_diacritics(
            self._cyrillic_to_latin(self._clean(name))
        )
        if cleaned_with_prefix in self.team_reverse_map:
            return self.team_reverse_map[cleaned_with_prefix]

        # Stage 7: fuzzy fallback (score ≥ 85)
        if self.team_reverse_map:
            candidates = list(self.team_reverse_map.keys())
            result = process.extractOne(
                cleaned,
                candidates,
                scorer=fuzz.token_sort_ratio,
                score_cutoff=85,
            )
            if result:
                matched_name, score, _ = result
                canonical = self.team_reverse_map.get(matched_name, matched_name)
                logger.debug(
                    f"Fuzzy team match: '{name}' → '{canonical}' "
                    f"(via '{matched_name}', score={score})"
                )
                return canonical

        # Fallback: return cleaned name
        return cleaned

    # Ambiguous short names that must stay generic (vision 2026-08-20: "Premier Liga" maps to both BIH and ENG)
    GENERIC_LEAGUE_RAW = {
        "premier liga", "premijer liga", "premier league",
        "super liga", "superliga",
        "1. liga", "1.liga", "2. liga", "2.liga", "3. liga", "3.liga",
        "kup", "klubovi", "fudbal", "football", "soccer",
        # Added after live leak analysis 2026-08-20: short names ambiguous across countries
        "bundesliga", "prva liga",
    }

    def normalize_league(self, league_name: str) -> str:
        """Normalize a league name to its canonical ID."""
        if not league_name:
            return ""

        cleaned = self._league_clean(league_name)

        # Keep ambiguous/vague league strings generic — prevents false hard rejects
        # on short names like "Premier Liga" that appear for both BIH and ENG fixtures.
        # Qualified variants like "BIH Premijer Liga" or "Engleska 1" map via exact lookup below.
        if cleaned in self.GENERIC_LEAGUE_RAW:
            return cleaned

        # Exact lookup
        if cleaned in self.league_reverse_map:
            return self.league_reverse_map[cleaned]

        # No fuzzy fallback: a near-miss league name is a different competition
        # as often as not ("Liga Prvaka" scored 90 against Slovenia's "Prva
        # Liga", "Parva Liga" — Bulgaria — 95). An unmapped name stays
        # unmapped; the gate settles it on exact teams, and
        # scripts/derive_mappings.py maps it from shared fixtures.
        return cleaned

    def normalize_country(self, country_name: str) -> str:
        """Normalize a country name to its canonical ID."""
        if not country_name:
            return ""
        cleaned = self._full_clean(country_name)
        return self.country_reverse_map.get(cleaned, cleaned)

    def detect_special_category(self, text: str) -> list[str]:
        """Detect if text contains age-group/reserve/women's/esports markers."""
        tags = []
        if ESPORTS_PATTERN.search(text):
            tags.append("Esports")
        if AGE_GROUP_PATTERN.search(text):
            age_match = re.search(r'U-?(\d{2})', text, re.IGNORECASE)
            tags.append(f"U{age_match.group(1)}" if age_match else "Youth")
        if RESERVE_PATTERN.search(text):
            tags.append("Reserve")
        if WOMEN_PATTERN.search(text):
            tags.append("Women")
        return tags
