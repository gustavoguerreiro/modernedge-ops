"""Match the names other systems use to the canonical names from the contracts.

Every source spells a building or a client its own way:

    contract      Meridian One        Corlett Building    Corlett Asset Management
    time clock    MERIDIAN 1          CORLETT BLDG
    dispatch      Meridian One Bldg   Corlett
    finance       Meridian 1          Corlett Bldg        Corlett Asset Mgmt LLC

No table of these spellings is kept in the code, because an unseen dataset
would spell things differently. Instead, names are compared word by word with
rules that hold for any English abbreviation:

  * a word matches itself, ignoring case and punctuation;
  * a number matches its word ("1" ~ "One");
  * an abbreviation matches the word it shortens: same first letter, and its
    letters appear in the word in order ("TWR" ~ "Tower", "Bldg" ~ "Building",
    "Mgmt" ~ "Management").

The first words must match, because the first word is the distinctive part of
a name ("Fairlane Management Co" must never match "Corlett Asset Management").
The candidate with the most matching words wins. A tie means the name is
ambiguous ("Bramwell" alone could be House or Annex), and it is not matched.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Number words, so "Meridian 1" matches "Meridian One". This is the English
# language, not client data.
_NUMBERS = {str(n): word for n, word in enumerate(
    "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE".split())}

# Confidence recorded with each kind of match (scale in exceptions.py).
EXACT, ALL_WORDS, SOME_WORDS = 1.0, 0.9, 0.8


@dataclass(frozen=True)
class Match:
    name: str          # the canonical name matched
    method: str        # EXACT, ALL_WORDS or SOME_WORDS
    confidence: float


def words(name: str) -> list[str]:
    """Upper-case words, without text in parentheses.

    "Meridian One Bldg (OLD - DO NOT USE)" -> ["MERIDIAN", "ONE", "BLDG"]: the
    note in parentheses is about the record, not part of the name.
    """
    name = re.sub(r"\([^)]*\)", " ", name)
    return re.findall(r"[A-Z0-9]+", name.upper())


def word_matches(alias: str, canonical: str) -> bool:
    """Whether one word of an alias stands for one word of a canonical name."""
    if alias == canonical or _NUMBERS.get(alias) == canonical:
        return True
    # Abbreviation: shorter, same first letter, letters in order.
    if 2 <= len(alias) < len(canonical) and alias[0] == canonical[0]:
        letters = iter(canonical)
        return all(letter in letters for letter in alias)  # consumes `letters` in order
    return False


def _matched_words(alias: list[str], canonical: list[str]) -> int:
    """How many words match, in order (a longest common subsequence),
    with the first words required to match. 0 means no match."""
    if not alias or not canonical or not word_matches(alias[0], canonical[0]):
        return 0
    rest_a, rest_c = alias[1:], canonical[1:]
    # best[i][j]: matches between rest_a[:i] and rest_c[:j]
    best = [[0] * (len(rest_c) + 1) for _ in range(len(rest_a) + 1)]
    for i, a in enumerate(rest_a, 1):
        for j, c in enumerate(rest_c, 1):
            best[i][j] = max(best[i - 1][j], best[i][j - 1],
                             best[i - 1][j - 1] + word_matches(a, c))
    return 1 + best[-1][-1]


def match_name(alias: str, candidates: list[str]) -> Match | None:
    """The candidate `alias` stands for, or None if none or more than one fits."""
    alias_words = words(alias)
    if not alias_words:
        return None

    for candidate in candidates:
        if words(candidate) == alias_words:
            return Match(candidate, "EXACT", EXACT)

    scored = [(_matched_words(alias_words, words(c)), c) for c in candidates]
    best = max((score for score, _ in scored), default=0)
    winners = [c for score, c in scored if score == best]
    if best == 0 or len(winners) > 1:
        return None

    [winner] = winners
    if best == len(words(winner)):
        return Match(winner, "ALL_WORDS", ALL_WORDS)   # every word of the name is there
    return Match(winner, "SOME_WORDS", SOME_WORDS)     # e.g. "Corlett" for Corlett Building


def is_ambiguous(alias: str, candidates: list[str]) -> bool:
    """True when `alias` fits two or more candidates equally well."""
    alias_words = words(alias)
    scores = [_matched_words(alias_words, words(c)) for c in candidates]
    best = max(scores, default=0)
    return best > 0 and scores.count(best) > 1


# --- People ---------------------------------------------------------------------
#
# People are written as "GONZALEZ, MIGUEL T" (payroll), "GONZALEZ, MIGUEL" and
# "Miguel Gonzalez" (the two clock layouts), "Miguel G." (dispatch) and
# "Brian E. Walker" (forms). Each is reduced to a first name and a last name.


@dataclass(frozen=True)
class PersonName:
    first: str  # upper case, letters and digits only
    last: str   # the same; a single letter when only the initial is written


def _clean(text: str) -> str:
    """Upper case, accents removed, letters and digits only: "Djordjević" -> "DJORDJEVIC"."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def person_name(text: str) -> PersonName | None:
    """Split a written name into first and last name. Middle initials are dropped.

    "LAST, FIRST M"  -> the part before the comma is the last name.
    "First M. Last"  -> the first word is the first name, the rest (without
                        single-letter middle initials) the last name.
    """
    if "," in text:
        last, _, rest = text.partition(",")
        given = rest.split()
        if not given or not _clean(last):
            return None
        return PersonName(_clean(given[0]), _clean(last))

    parts = text.split()
    if len(parts) < 2:
        return None
    first, rest = parts[0], parts[1:]
    # "Brian E. Walker": drop the middle initial; "Miguel G.": keep the only one.
    if len(rest) > 1:
        rest = [w for w in rest[:-1] if len(_clean(w)) > 1] + rest[-1:]
    return PersonName(_clean(first), "".join(_clean(w) for w in rest))


def _initial_of(x: str, y: str) -> bool:
    """One is a single letter that starts the other: "W" and "WALKER"."""
    shorter, longer = sorted((x, y), key=len)
    return len(shorter) == 1 and longer.startswith(shorter)


def same_person(a: PersonName, b: PersonName) -> str | None:
    """How two names agree: "FULL", "INITIAL" (one gives only an initial,
    "Miguel G." or "F. Berisha"), or None."""
    if not (a.first and b.first and a.last and b.last):
        return None
    first = a.first == b.first or _initial_of(a.first, b.first)
    last = a.last == b.last or _initial_of(a.last, b.last)
    if not (first and last):
        return None
    return "FULL" if a.first == b.first and a.last == b.last else "INITIAL"
