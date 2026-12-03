"""The gold set: articles with hand-written expected answers (spec 003, R2; design §7).

    evaluation/gold/NAME.txt     the article, exactly as the LLM gets it
    evaluation/gold/NAME.json    {"source", "note", "published", "covers", "events": [{field: value or [values]}]}

A field left out of a gold event isn't scored. A list means "any of these"; null means "not reported".
The whole set is refused if any file is unusable, so a typo can't quietly skew a score.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, get_args

from disaster_tracker.articles import fingerprint
from disaster_tracker.checks import FIGURES, parse_event_date
from disaster_tracker.schema import HazardCode
from disaster_tracker.scoring import SCORED_FIELDS

ARTICLE_KEYS = ("source", "note", "published", "covers", "events")
EVENT_KEYS = ("label", *SCORED_FIELDS)
HAZARDS = frozenset(get_args(HazardCode))
DEFAULT_GOLD_DIR = Path("evaluation") / "gold"


class GoldError(ValueError):
    """The gold set can't be used. The message names every file and problem (S003-2.2)."""


@dataclass(frozen=True)
class GoldEvent:
    label: str
    expected: dict[str, tuple[Any, ...]]      # field -> accepted values; only labelled fields


@dataclass(frozen=True)
class GoldArticle:
    name: str                                 # the file name without its suffix
    text: str
    published: date | None
    source: str | None
    note: str | None
    covers: tuple[str, ...]
    events: tuple[GoldEvent, ...]
    labels_json: str                          # canonical JSON of the label file, for the fingerprint


@dataclass(frozen=True)
class GoldSet:
    path: Path
    articles: tuple[GoldArticle, ...]

    @property
    def events(self) -> int:
        return sum(len(a.events) for a in self.articles)

    @property
    def fingerprint(self) -> str:
        """Changes when any text or label changes, and only then (S003-2.4)."""
        digest = hashlib.sha256()
        for a in sorted(self.articles, key=lambda a: a.name):
            digest.update(f"{a.name}\n{fingerprint(a.text)}\n{a.labels_json}\n".encode())
        return digest.hexdigest()[:16]


def _value_problem(field: str, value: Any) -> str | None:
    """Why a single accepted value is unusable for `field`, or None."""
    if field == "event_type":
        return None if value in HAZARDS else f"{value!r} is not a hazard type the schema has"
    if field in FIGURES:
        if value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0):
            return None
        return f"{value!r} is not a whole number ≥ 0 or null"
    if field == "is_current_event":
        return None if isinstance(value, bool) else f"{value!r} is not true or false"
    if value is None:
        return None
    if not isinstance(value, str):
        return f"{value!r} is not text or null"
    if field == "date" and parse_event_date(value) is None:
        return f"{value!r} is not YYYY-MM-DD or YYYY-MM"
    return None


def _parse_event(raw: Any, index: int, problems: list[str]) -> GoldEvent | None:
    where = f"event {index + 1}"
    if not isinstance(raw, dict):
        problems.append(f"{where} is not a JSON object")
        return None
    if unknown := sorted(set(raw) - set(EVENT_KEYS)):
        problems.append(f"{where}: unknown key {', '.join(map(repr, unknown))} (allowed: {', '.join(EVENT_KEYS)})")
    expected: dict[str, tuple[Any, ...]] = {}
    for f in SCORED_FIELDS:
        if f not in raw:
            continue
        values = tuple(raw[f]) if isinstance(raw[f], list) else (raw[f],)
        if not values:
            problems.append(f"{where}: {f} is an empty list")
        for v in values:
            if problem := _value_problem(f, v):
                problems.append(f"{where}: {f} {problem}")
        expected[f] = values
    if not any(v for f in ("landmark", "place", "district", "state", "country_code") for v in expected.get(f, ())):
        problems.append(f"{where}: give a landmark, place, district, state or country_code, "
                        "or it can never be paired with an extracted event")
    label = raw.get("label")
    if label is not None and not isinstance(label, str):
        problems.append(f"{where}: label must be text")
    if not label:
        firsts = [next((v for v in expected.get(f, ()) if v), None) for f in ("place", "landmark", "district", "state")]
        label = next((v for v in firsts if v), where)
    return GoldEvent(str(label), expected)


def _parse_article(name: str, text: str, raw: Any, problems: list[str]) -> GoldArticle | None:
    if not isinstance(raw, dict):
        problems.append("the labels must be a JSON object")
        return None
    if unknown := sorted(set(raw) - set(ARTICLE_KEYS)):
        problems.append(f"unknown key {', '.join(map(repr, unknown))} (allowed: {', '.join(ARTICLE_KEYS)})")
    published = None
    if raw.get("published") is not None:
        try:
            published = date.fromisoformat(raw["published"])
        except (TypeError, ValueError):
            problems.append(f"published must be YYYY-MM-DD, got {raw['published']!r}")
    for key in ("source", "note"):
        if raw.get(key) is not None and not isinstance(raw[key], str):
            problems.append(f"{key} must be text")
    covers = raw.get("covers") or []
    if not isinstance(covers, list) or not all(isinstance(c, str) for c in covers):
        problems.append("covers must be a list of text tags")
        covers = []
    if not isinstance(raw.get("events"), list):
        problems.append("events is missing or is not a list")
        return None
    parsed = [_parse_event(item, i, problems) for i, item in enumerate(raw["events"])]
    events = [e for e in parsed if e is not None]
    labels = [e.label for e in events]
    if duplicates := sorted({x for x in labels if labels.count(x) > 1}):
        problems.append(f"two events share the label {', '.join(map(repr, duplicates))}: give each a distinct label")
    return GoldArticle(name=name, text=text, published=published, source=raw.get("source"), note=raw.get("note"),
                       covers=tuple(covers), events=tuple(events),
                       labels_json=json.dumps(raw, sort_keys=True, ensure_ascii=False))


def load_gold(path: Path) -> GoldSet:
    """Read and check every article in `path`. Any problem anywhere refuses the whole set (S003-2.1, 2.2)."""
    if not path.is_dir():
        raise GoldError(f"no gold set folder at {path}")
    texts = {p.stem: p for p in path.glob("*.txt")}
    labels = {p.stem: p for p in path.glob("*.json")}
    problems: list[str] = []
    for stem in sorted(set(texts) - set(labels)):
        problems.append(f"{texts[stem].name}: no {stem}.json with its labels")
    for stem in sorted(set(labels) - set(texts)):
        problems.append(f"{labels[stem].name}: no {stem}.txt with its article")
    articles = []
    for stem in sorted(set(texts) & set(labels)):
        file_problems: list[str] = []
        try:
            raw = json.loads(labels[stem].read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            problems.append(f"{labels[stem].name}: not valid JSON ({err.msg}, line {err.lineno})")
            continue
        text = texts[stem].read_text(encoding="utf-8")
        if not text.strip():
            file_problems.append("the article text is empty")
        article = _parse_article(stem, text, raw, file_problems)
        problems.extend(f"{labels[stem].name}: {p}" for p in file_problems)
        if article is not None:
            articles.append(article)
    if not problems and not articles:
        problems.append("no gold articles (NAME.txt + NAME.json) in the folder")
    if problems:
        raise GoldError(f"the gold set in {path} can't be used:\n  " + "\n  ".join(problems))
    return GoldSet(path, tuple(articles))
