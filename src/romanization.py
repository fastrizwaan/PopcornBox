# romanization.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Spelling variants of romanized Hindi/Urdu words.

These titles have no fixed Latin spelling: TMDb's "Main Abdul Qadir Hoon"
is HUM's "Mein Abdul Qadir Hoon", "Pyaar" is also "Pyar". Title matching
compares words in one canonical spelling, so the variants below count as the
same word. Only words that are not common English words (or release tags)
are listed, and both sides of a comparison go through canon(), so a title
still matches itself.
"""

_GROUPS = (
    ("mein", "main", "mai", "mei", "mien"),
    ("hoon", "hun", "hon", "houn"),
    ("nahi", "nahin"),
    ("pyar", "pyaar", "piyar"),
    ("mohabbat", "muhabbat", "mohabat", "muhabat"),
    ("zindagi", "zindgi", "zindagee"),
    ("ishq", "ishk"),
    ("yeh", "ye"),
    ("kya", "kia"),
    ("kyun", "kyon", "kyu"),
    ("mujhe", "mujhay"),
    ("tujhe", "tujhay"),
    ("mere", "meray"),
    ("tere", "teray"),
)

_CANON = {variant: group[0] for group in _GROUPS for variant in group}


def canon(word):
    """The canonical spelling of one lower-case word."""
    return _CANON.get(word, word)


def canon_words(words):
    return [_CANON.get(w, w) for w in words]
