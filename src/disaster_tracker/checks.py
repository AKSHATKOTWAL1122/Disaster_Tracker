"""Sanity checks on extracted events, confidence and review status (spec 003, R5, R6; design §4).

    check_events(events, text, reference)  ->  one list of Flags per event
    confidence(flags)                      ->  "high" / "medium" / "low"
    needs_review(flags)                    ->  True when a person should look

Pure functions: used at ingest, by `dtrack reextract` and by `dtrack eval`. A check never changes
or removes a value; it only adds a flag for a person to look at (constitution rule 4).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from itertools import combinations
from typing import Literal, Protocol

Confidence = Literal["high", "medium", "low"]
FIGURES = ("deaths", "displaced", "shelters_damaged")

# How much each check lowers confidence (S004-3.4, which supersedes S003-6.1). large_figure only sends
# the report to review (S003-6.2).
SEVERITY: dict[str, Confidence | None] = {
    "not_in_text": "low",
    "bad_date": "low",
    "future_date": "low",
    "zero_figure": "medium",
    "total_of_others": "medium",
    "large_figure": None,
    # Location checks (spec 004, R3). The two "unknown" ones only say a check couldn't run (design D11).
    "outside_district": "low",
    "outside_state": "low",
    "district_unknown": None,
    "state_unknown": None,
}

# At or above these, a figure dominates a map or a sum, so a person checks it (S003-5.5).
LARGE = {"deaths": 100, "displaced": 100_000, "shelters_damaged": 10_000}

# Subsets of more events than this aren't tried one by one; only their full sum is (design §4).
MAX_SUBSET_EVENTS = 12


class Checkable(Protocol):
    landmark: str | None
    place: str | None
    district: str | None
    state: str | None
    date: str | None
    deaths: int | None
    displaced: int | None
    shelters_damaged: int | None


@dataclass(frozen=True)
class Flag:
    check: str            # one of SEVERITY's keys
    field: str            # the field it is about, e.g. "deaths" or "date"
    message: str          # for the reviewer

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


# ---------------------------------------------------------------- numbers in text ----

_UNITS = {w: i for i, w in enumerate([
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"])}
_TENS = {w: 10 * i for i, w in enumerate(
    ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], start=2)}
_BIG = {"thousand": 10**3, "lakh": 10**5, "lakhs": 10**5, "lac": 10**5, "lacs": 10**5,
        "million": 10**6, "millions": 10**6, "crore": 10**7, "crores": 10**7, "billion": 10**9}
_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?|[a-z]+")


def numbers_in(text: str) -> set[int]:
    """Every whole number the text states: digits, words, and either with a multiplier (S003-5.1).

    `12,000` and `1,20,000` -> 12000, 120000; `1.2 lakh` -> 120000; `forty-five` -> 45;
    `two lakh` -> 200000; `a dozen` -> 12. A decimal with no multiplier (`46.2`) gives nothing.
    """
    tokens = _TOKEN.findall(text.lower().replace("-", " "))
    found: set[int] = set()
    total = current = 0.0
    active = False
    last = ""                           # kind of the previous token in this number

    def flush() -> None:
        nonlocal total, current, active, last
        if active:
            value = round(total + current, 3)       # 1.15 lakh is 114999.99999999999 in floats
            if value == int(value):
                found.add(int(value))
        total = current = 0.0
        active, last = False, ""

    for i, token in enumerate(tokens):
        following = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token[0].isdigit():
            flush()
            current, active, last = float(token.replace(",", "") or 0), True, "digit"
        elif token in _UNITS:
            if active and last in ("unit", "digit"):
                flush()
            current += _UNITS[token]
            active, last = True, "unit"
        elif token in _TENS:
            if active and last in ("unit", "tens", "digit"):
                flush()
            current += _TENS[token]
            active, last = True, "tens"
        elif token == "hundred":
            current = (current or 1) * 100
            active, last = True, "hundred"
        elif token == "dozen":
            current = (current or 1) * 12
            active, last = True, "unit"
        elif token in _BIG:
            total += (current or 1) * _BIG[token]
            current, active, last = 0.0, True, "big"
        elif token == "a" and (following in _BIG or following in ("hundred", "dozen")):
            flush()
            current, active, last = 1.0, True, "unit"
        elif token == "and" and active and following in {**_UNITS, **_TENS}:
            continue                     # "two hundred and fifty"
        else:
            flush()
    flush()
    return found


# --------------------------------------------------------------------------- dates ----

def parse_event_date(value: str) -> tuple[int, int, int | None] | None:
    """(year, month, day or None) for YYYY-MM-DD or YYYY-MM; None if it is neither or not a real date."""
    match = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", value.strip())
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    day = int(match.group(3)) if match.group(3) else None
    try:
        date(year, month, day or 1)
    except ValueError:
        return None
    return year, month, day


def _date_flags(e: Checkable, reference: date) -> list[Flag]:
    if not e.date:
        return []
    parsed = parse_event_date(e.date)
    if parsed is None:
        return [Flag("bad_date", "date", f"date {e.date!r} is not YYYY-MM-DD or YYYY-MM, or is not a real date")]
    year, month, day = parsed
    later = (date(year, month, day) > reference) if day else ((year, month) > (reference.year, reference.month))
    if later:
        return [Flag("future_date", "date",
                     f"date {e.date} is after {reference.isoformat()}, when the article was published or saved. "
                     "A forecast, or a wrong year?")]
    return []


# ------------------------------------------------------------------------- the checks ----

def label(e: Checkable) -> str:
    """A short name for an event in messages: its most specific place name."""
    return next((p for p in (e.place, e.landmark, e.district, e.state) if p), "an event")


def _figure_flags(e: Checkable, stated: set[int]) -> list[Flag]:
    flags = []
    for name in FIGURES:
        value = getattr(e, name)
        if value is None:
            continue
        shown = name.replace("_", " ")
        if value == 0:
            flags.append(Flag("zero_figure", name, f"{shown} is 0. Confirm the article says none: "
                                                   "'none reported' means not reported (null)."))
        elif value not in stated:
            flags.append(Flag("not_in_text", name, f"{shown} {value:,} does not appear as a number in the article."))
        if value >= LARGE[name]:
            flags.append(Flag("large_figure", name, f"{shown} {value:,} is large (≥ {LARGE[name]:,}): worth a check."))
    return flags


def _total_flags(events: Sequence[Checkable]) -> list[list[Flag]]:
    """S003-5.3: a figure equal to the sum of the same figure in two or more other events."""
    flags: list[list[Flag]] = [[] for _ in events]
    for name in FIGURES:
        values = [(i, getattr(e, name)) for i, e in enumerate(events) if (getattr(e, name) or 0) > 0]
        for i, value in values:
            others = [(j, v) for j, v in values if j != i]
            if len(others) < 2:
                continue
            sizes = range(2, len(others) + 1) if len(others) <= MAX_SUBSET_EVENTS else [len(others)]
            part = next((combo for size in sizes for combo in combinations(others, size)
                         if sum(v for _, v in combo) == value), None)
            if part is not None:
                sum_text = " + ".join(f"{v:,}" for _, v in part)
                names = ", ".join(label(events[j]) for j, _ in part)
                flags[i].append(Flag("total_of_others", name,
                                     f"{name.replace('_', ' ')} {value:,} = {sum_text}, the figures for {names} in the "
                                     "same article. It may be their total, which counts them twice."))
    return flags


def check_events(events: Sequence[Checkable], text: str, reference: date) -> list[list[Flag]]:
    """Flags for each event of one article (S003-5.1–5.5). `reference`: publication date, or the day saved."""
    stated = numbers_in(text)
    totals = _total_flags(events)
    return [_figure_flags(e, stated) + _date_flags(e, reference) + totals[i] for i, e in enumerate(events)]


def confidence(flags: Sequence[Flag]) -> Confidence:
    """low > medium > high: the most serious flag decides (S004-3.4)."""
    severities = {SEVERITY[f.check] for f in flags}
    if "low" in severities:
        return "low"
    if "medium" in severities:
        return "medium"
    return "high"


def needs_review(flags: Sequence[Flag]) -> bool:
    """Not high confidence, or a large figure (S003-6.2)."""
    return confidence(flags) != "high" or any(f.check == "large_figure" for f in flags)
