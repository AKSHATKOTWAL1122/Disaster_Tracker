"""How place names are compared (spec 003 design §8). Here, not in scoring.py, so checks.py can use it
too (spec 011 design §4): scoring imports checks."""

from __future__ import annotations

import re
import unicodedata

_APOSTROPHES = re.compile(r"['’‘`ʼ]")
_NON_WORD = re.compile(r"[^\w\s]|_")


def name_key(name: str) -> str:
    """NFKC, case-fold, apostrophes dropped, other punctuation -> space, spaces collapsed (design §8).

    "Ze'elim" -> "zeelim"; "Kochi–Munnar Road" -> "kochi munnar road".
    """
    text = _APOSTROPHES.sub("", unicodedata.normalize("NFKC", name).casefold())
    return " ".join(_NON_WORD.sub(" ", text).split())


def contains(outer: str, inner: str) -> bool:
    """`inner` occurs in `outer` as whole words. Both are name keys. "upper assam" contains "assam"."""
    return bool(inner) and f" {inner} " in f" {outer} "
