"""Spec 006, R6.1: the language of an article."""

from pathlib import Path

import pytest

from disaster_tracker.gold import load_gold
from disaster_tracker.language import detect

GOLD = {a.name: a.text for a in load_gold(Path(__file__).resolve().parents[1] / "evaluation" / "gold").articles}


@pytest.mark.parametrize(("name", "language"), [
    ("hi-bihar-flood", "hi"), ("bn-cyclone", "bn"), ("as-dhemaji-flood", "as"), ("he-negev-flash-flood", "he"),
    ("assam-floods", "en"), ("negev-roads", "en"),
])
def test_the_gold_articles_languages_are_detected(name, language):
    """S006-6.1: ISO 639-1 code of the text's language, Assamese told apart from Bengali."""
    assert detect(GOLD[name]) == language


def test_a_text_without_letters_has_no_language():
    """S006-6.1: digits and punctuation only -> None."""
    assert detect("12,000 — 45 / 2025-07-04") is None
    assert detect("") is None
