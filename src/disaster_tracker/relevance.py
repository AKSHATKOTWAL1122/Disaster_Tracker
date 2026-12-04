"""Is an article about a hazard at all? Asked before paying for the LLM (spec 006, R5; design §8).

    hazard_word(text, extra) -> the first hazard word found, or None

A cost filter, not an accuracy one: a wrong pass costs one request, a wrong miss loses an event. So the
lists are generous, and only the LLM decides what is an event (design D5). Every list is used on every
article, so the filter never depends on the language detector being right.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from functools import lru_cache

NUKTA = "\u093c"        # Devanagari: बाढ़ may be written ढ़, ढ + nukta, or ढ
# Hebrew writes five letters differently at the end of a word: שיטפון, but שיטפונות. Folded to the
# medial form, a word matches with a suffix after it too: נסחף in נסחפו.
HEBREW_FINALS = str.maketrans("ךםןףץ", "כמנפצ")

# Built-in words per language (ISO 639-1). Short words that sit inside common words are left out:
# Hindi लू (heatwave) is inside लूट (robbery); Hebrew סערה (storm) is mostly a political uproar.
HAZARD_WORDS: dict[str, tuple[str, ...]] = {
    "en": ("flood", "inundat", "waterlog", "deluge", "cloudburst", "cloud burst", "landslide", "landslip",
           "mudslide", "avalanche", "cyclone", "hurricane", "typhoon", "storm", "tornado", "lightning",
           "earthquake", "quake", "tremor", "tsunami", "drought", "heatwave", "heat wave", "heatstroke",
           "cold wave", "wildfire", "forest fire", "blaze", "explosion", "blast", "gas leak", "building collapse",
           "evacuat", "relief camp", "ndrf", "sdrf"),
    "hi": ("बाढ़", "जलभराव", "जलजमाव", "सैलाब", "भूस्खलन", "बादल फट", "चक्रवात", "तूफान", "आंधी", "भूकंप", "भूकम्प",
           "सुनामी", "सूखा", "सूखे", "शीतलहर", "आकाशीय बिजली", "वज्रपात", "जंगल में आग", "जंगल की आग", "विस्फोट",
           "धमाका", "गैस रिसाव", "राहत शिविर"),
    "bn": ("বন্যা", "বানভাসি", "জলমগ্ন", "জলাবদ্ধ", "ভূমিধস", "ধস", "ঘূর্ণিঝড়", "ঝড়", "টর্নেডো", "বজ্রপাত", "ভূমিকম্প",
           "সুনামি", "খরা", "তাপপ্রবাহ", "দাবদাহ", "দাবানল", "অগ্নিকাণ্ড", "বিস্ফোরণ", "ত্রাণশিবির", "ত্রাণ শিবির"),
    "as": ("বানপানী", "বানত", "বানৰ", "গৰাখহনীয়া", "ভূমিস্খলন", "ধুমুহা", "ঘূৰ্ণীবতাহ", "ভূমিকম্প", "খৰাং",
           "সাহায্য শিবিৰ"),
    "he": ("שיטפון", "שטפון", "הצפה", "הצפות", "הוצף", "רעידת אדמה", "מפולת", "סופה", "סופת", "ציקלון",
           "הוריקן", "טייפון", "צונאמי", "בצורת", "גל חום", "שריפה", "שרפה", "שריפת", "פיצוץ", "דליפת גז", "קריסת מבנה",
           "נסחף"),
}


def normalize(text: str) -> str:
    """NFKC, case-folded, no Devanagari nukta, Hebrew final letters folded, whitespace collapsed (S006-5.2)."""
    text = unicodedata.normalize("NFKC", text).casefold().replace(NUKTA, "").translate(HEBREW_FINALS)
    return " ".join(text.split())


def _is_latin(word: str) -> bool:
    """Only Latin letters (Basic Latin to Latin Extended-B), digits, spaces and punctuation."""
    return all(ord(c) < 0x250 or not c.isalpha() for c in word)


@lru_cache(maxsize=16)
def _pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    """One regex: Latin words must start a word; words in other scripts match anywhere (S006-5.2)."""
    keys = sorted({normalize(w) for w in words if w.strip()}, key=len, reverse=True)
    alternatives = [(r"(?<!\w)" if _is_latin(k) else "") + re.escape(k) for k in keys]
    return re.compile("|".join(alternatives))


def all_words(extra: Mapping[str, Sequence[str]] | None = None) -> tuple[str, ...]:
    words = [w for ws in HAZARD_WORDS.values() for w in ws]
    words += [w for ws in (extra or {}).values() for w in ws]
    return tuple(words)


def hazard_word(text: str, extra: Mapping[str, Sequence[str]] | None = None) -> str | None:
    """The first hazard word in `text` (normalised), or None: then the article is not sent to the LLM (S006-5.1)."""
    match = _pattern(all_words(extra)).search(normalize(text))
    return match.group(0) if match else None


def languages_with_words(extra: Mapping[str, Sequence[str]] | None = None) -> set[str]:
    """Languages that have hazard words of their own (S006-5.4)."""
    return set(HAZARD_WORDS) | set(extra or {})
