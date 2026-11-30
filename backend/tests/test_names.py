"""Name matching: abbreviations, numbers, ambiguity."""

import pytest

from app.resolve.names import is_ambiguous, match_name, word_matches

BUILDINGS = ["Harbor Tower", "Harbor Plaza", "Lindell Building", "Pier One"]


@pytest.mark.parametrize("alias, canonical", [
    ("TWR", "TOWER"), ("PLZ", "PLAZA"), ("BLDG", "BUILDING"), ("HSE", "HOUSE"),
    ("ANX", "ANNEX"), ("MGMT", "MANAGEMENT"), ("1", "ONE"),
])
def test_abbreviations_and_numbers(alias, canonical):
    assert word_matches(alias, canonical)


@pytest.mark.parametrize("alias, canonical", [
    ("TWR", "TRAIN"),     # letters out of order / missing
    ("PTWR", "TOWER"),    # different first letter
    ("T", "TOWER"),       # one letter is too little to go on
    ("TOWERS", "TOWER"),  # longer than the word
])
def test_non_abbreviations(alias, canonical):
    assert not word_matches(alias, canonical)


def test_exact_match_ignores_case_and_punctuation():
    match = match_name("HARBOR-TOWER", BUILDINGS)
    assert (match.name, match.method, match.confidence) == ("Harbor Tower", "EXACT", 1.0)


def test_abbreviated_name_matches_all_words():
    match = match_name("HARBOR TWR", BUILDINGS)
    assert (match.name, match.method) == ("Harbor Tower", "ALL_WORDS")
    assert match_name("PIER 1", BUILDINGS).name == "Pier One"


def test_extra_words_and_notes_in_parentheses_are_tolerated():
    assert match_name("Pier One Bldg (OLD - DO NOT USE)", BUILDINGS).name == "Pier One"


def test_partial_name_matches_with_lower_confidence():
    match = match_name("Lindell", BUILDINGS)
    assert (match.name, match.method, match.confidence) == ("Lindell Building", "SOME_WORDS", 0.8)


def test_shared_first_word_alone_is_ambiguous():
    assert match_name("Harbor", BUILDINGS) is None
    assert is_ambiguous("Harbor", BUILDINGS)


def test_first_word_must_match():
    # "Co" abbreviates nothing here, and "Management" alone is not enough.
    assert match_name("Fairlane Management Co", ["Corlett Asset Management"]) is None
    assert match_name("TRAINING ROOM - HQ", BUILDINGS) is None
    assert not is_ambiguous("TRAINING ROOM - HQ", BUILDINGS)
