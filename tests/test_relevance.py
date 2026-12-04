"""Spec 006, R5: only articles about hazards go to the LLM."""

from pathlib import Path

import pytest

from disaster_tracker.gold import load_gold
from disaster_tracker.relevance import HAZARD_WORDS, hazard_word, languages_with_words
from disaster_tracker.sources import load_sources


@pytest.mark.parametrize(("text", "word"), [
    ("Six killed as floods hit Dhemaji", "flood"),
    ("Flash-flooding closed Route 90", "flood"),
    ("NDRF teams rushed to the spot", "ndrf"),
    ("A cloud burst near Kullu", "cloud burst"),
    ("असम में " + "\u092c\u093e\u095d" + " का कहर जारी", "बाढ"),     # ढ़ precomposed (U+095D)
    ("असम में " + "\u092c\u093e\u0922\u093c" + " का कहर जारी", "बाढ"),     # ढ + nukta (U+093C)
    ("असम में " + "\u092c\u093e\u0922" + " का कहर जारी", "बाढ"),     # no nukta at all
    ("बिहार में तूफ़ान", "तूफान"),
    ("ঘূর্ণিঝড়ের দাপটে সাগরদ্বীপে", "ঘূর্ণিঝড়"),
    ("জিয়াধল নৈৰ বানপানীত ধেমাজি", "বানপানী"),          # Assamese suffix -ত
    ("שני מטיילים נסחפו בשיטפון", "נסחף"),              # first word found; final ף matches medial פ in נסחפו
    ("הכביש נסגר בגלל השיטפונות", "שיטפון"),            # prefix ה, suffix ות: final ן matches medial נ
])
def test_hazard_words_are_found_in_every_built_in_language(text, word):
    """S006-5.1, S006-5.2: NFKC, case-folded, nukta-free; non-Latin words match inside words."""
    from disaster_tracker.relevance import normalize
    assert hazard_word(text) == normalize(word)


@pytest.mark.parametrize("text", [
    "The Sensex rose 400 points on Tuesday.",
    "Bloodflood is a band from Leeds.",                   # Latin words must start a word
    "प्रधानमंत्री ने नई योजना शुरू की",
    "השר להפצת שנאה",
])
def test_articles_without_hazard_words_are_not_relevant(text):
    """S006-5.1: no hazard word -> None, so no LLM request."""
    assert hazard_word(text) is None


def test_extra_words_from_the_sources_file_are_used():
    """S006-5.2: [keywords] words are added to the built-in ones, and every list is used on every article."""
    tamil = "சென்னையில் கனமழை காரணமாக வெள்ளம்"
    assert hazard_word(tamil) is None
    assert hazard_word(tamil, {"ta": ["வெள்ளம்"]}) == "வெள்ளம்"
    assert hazard_word("Flood in Chennai", {"ta": ["வெள்ளம்"]}) == "flood"


def test_built_in_words_cover_five_languages():
    """S006-5.2: English, Hindi, Bengali, Assamese and Hebrew."""
    assert set(HAZARD_WORDS) == {"en", "hi", "bn", "as", "he"}
    assert languages_with_words({"ta": ["x"]}) == {"en", "hi", "bn", "as", "he", "ta"}


def test_every_gold_article_with_an_event_has_a_hazard_word():
    """S006-5.3: the filter would have passed every gold-set article that has a disaster event."""
    gold = load_gold(Path(__file__).resolve().parents[1] / "evaluation" / "gold")
    with_events = [a for a in gold.articles if a.events]
    assert len(with_events) >= 16
    missed = [a.name for a in with_events if hazard_word(a.text) is None]
    assert missed == []


def test_the_example_keywords_dont_match_common_hindi_words():
    """S006-5.2: the example file's extra words don't make every Hindi article relevant (design §8)."""
    extra = load_sources(Path(__file__).resolve().parents[1] / "sources.example.toml").keywords
    assert hazard_word("यह काम पूरा हुआ और सरकार ने नई योजना शुरू की", extra) is None
