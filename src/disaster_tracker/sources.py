"""The sources `dtrack fetch` watches: sources.toml, read and checked (spec 006, R1; design §4).

    load_sources(path) -> Sources      or SourcesError, with a message naming the file, source and problem

Everything is checked before a single request is made (S006-1.2). Unknown tables and keys are refused,
as in batch files (S002-7.2), so a misspelled setting can't be silently ignored.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pycountry

DEFAULT_GDELT_TIMESPAN = "1d"
DEFAULT_GDELT_RECORDS = 75
MAX_GDELT_RECORDS = 250            # the DOC API's maximum
DEFAULT_RELIEFWEB_LIMIT = 20
MAX_RELIEFWEB_LIMIT = 1000         # ReliefWeb's maximum per call (design §2)
_TIMESPAN = re.compile(r"\d+(min|h|d|w|m|months?)", re.IGNORECASE)   # GDELT's syntax: 15min, 24h, 1d, 2w, 3months
_LANGUAGE = re.compile(r"[a-z]{2,3}")


class SourcesError(Exception):
    """The sources file can't be used. The message is written for the user."""


@dataclass(frozen=True)
class RssSource:
    name: str
    url: str
    kind: str = "rss"

    def describe(self) -> str:
        return self.url


@dataclass(frozen=True)
class GdeltSource:
    name: str
    query: str
    timespan: str = DEFAULT_GDELT_TIMESPAN
    max_records: int = DEFAULT_GDELT_RECORDS
    kind: str = "gdelt"

    def describe(self) -> str:
        return f'"{self.query}", {self.timespan}'


@dataclass(frozen=True)
class ReliefWebSource:
    name: str
    query: str | None = None
    countries: tuple[str, ...] = ()
    limit: int = DEFAULT_RELIEFWEB_LIMIT
    kind: str = "reliefweb"

    def describe(self) -> str:
        parts = [f'"{self.query}"' if self.query else "all reports"]
        if self.countries:
            parts.append("in " + ", ".join(self.countries))
        return " ".join(parts)


Source = RssSource | GdeltSource | ReliefWebSource


@dataclass(frozen=True)
class Sources:
    path: Path
    sources: tuple[Source, ...] = ()
    keywords: dict[str, tuple[str, ...]] = field(default_factory=dict)   # extra hazard words per language

    def named(self, names: list[str]) -> tuple[Source, ...]:
        """The sources with these names, in file order; SourcesError for a name the file doesn't have."""
        if unknown := [n for n in names if n not in {s.name for s in self.sources}]:
            raise SourcesError(f"{self.path}: no source named {', '.join(map(repr, unknown))}. "
                               f"Sources: {', '.join(repr(s.name) for s in self.sources)}")
        return tuple(s for s in self.sources if s.name in names)


# kind -> (required keys, optional keys)
_KEYS: dict[str, tuple[set[str], set[str]]] = {
    "rss": ({"name", "url"}, set()),
    "gdelt": ({"name", "query"}, {"timespan", "max_records"}),
    "reliefweb": ({"name"}, {"query", "countries", "limit"}),
}


def load_sources(path: Path) -> Sources:
    """Read and check the sources file (S006-1.1, 1.2)."""
    if not path.is_file():
        raise SourcesError(f"{path}: no such file. Copy sources.example.toml to {path.name} and keep the sources "
                           "you want, or point DT_SOURCES at your file.")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as err:
        raise SourcesError(f"{path}: can't read the file ({err})") from err
    except tomllib.TOMLDecodeError as err:
        raise SourcesError(f"{path}: not valid TOML ({err})") from err

    if unknown := sorted(set(data) - {*_KEYS, "keywords"}):
        raise SourcesError(f"{path}: unknown table {', '.join(map(repr, unknown))} "
                           f"(allowed: [[rss]], [[gdelt]], [[reliefweb]], [keywords])")
    sources: list[Source] = []
    for kind in _KEYS:
        entries = data.get(kind, [])
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise SourcesError(f"{path}: '{kind}' must be written as [[{kind}]] tables")
        for number, entry in enumerate(entries, start=1):
            sources.append(_source(path, kind, number, entry))
    seen: set[str] = set()
    for s in sources:
        if s.name in seen:
            raise SourcesError(f"{path}: two sources are named {s.name!r}; names must be unique")
        seen.add(s.name)
    if not sources:
        raise SourcesError(f"{path}: no sources. Add [[rss]], [[gdelt]] or [[reliefweb]] tables "
                           "(see sources.example.toml)")
    return Sources(path, tuple(sources), _keywords(path, data.get("keywords", {})))


def _source(path: Path, kind: str, number: int, entry: dict[str, Any]) -> Source:
    required, optional = _KEYS[kind]
    where = f"{path}: [[{kind}]] number {number}" + (f" ({entry['name']!r})" if isinstance(entry.get("name"), str)
                                                       else "")

    def fail(problem: str) -> SourcesError:
        return SourcesError(f"{where}: {problem}")

    if unknown := sorted(set(entry) - required - optional):
        raise fail(f"unknown key {', '.join(map(repr, unknown))} (allowed: {', '.join(sorted(required | optional))})")
    for key in sorted(required):
        if key not in entry:
            raise fail(f"'{key}' is missing")

    def text(key: str) -> str | None:
        value = entry.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise fail(f"'{key}' must be a non-empty string")
        return value.strip()

    def whole(key: str, default: int, low: int, high: int) -> int:
        value = entry.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise fail(f"'{key}' must be a whole number from {low} to {high}, got {value!r}")
        return value

    name = text("name") or ""
    if kind == "rss":
        url = text("url") or ""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise fail(f"'url' must be an http or https address, got {url!r}")
        return RssSource(name, url)
    if kind == "gdelt":
        timespan = text("timespan") or DEFAULT_GDELT_TIMESPAN
        if not _TIMESPAN.fullmatch(timespan):
            raise fail(f"'timespan' must be like 15min, 24h, 1d, 2w or 3months, got {timespan!r}")
        return GdeltSource(name, text("query") or "", timespan,
                           whole("max_records", DEFAULT_GDELT_RECORDS, 1, MAX_GDELT_RECORDS))
    countries = entry.get("countries", [])
    if isinstance(countries, str):
        countries = [countries]
    if not isinstance(countries, list) or not all(isinstance(c, str) for c in countries):
        raise fail("'countries' must be a list of ISO 3166 alpha-3 codes, e.g. [\"IND\"]")
    codes = []
    for c in countries:
        if len(c.strip()) != 3 or pycountry.countries.get(alpha_3=c.strip().upper()) is None:
            raise fail(f"{c!r} is not an ISO 3166 alpha-3 country code (India is IND, Israel ISR)")
        codes.append(c.strip().upper())
    return ReliefWebSource(name, text("query"), tuple(codes), whole("limit", DEFAULT_RELIEFWEB_LIMIT, 1,
                                                                    MAX_RELIEFWEB_LIMIT))


def _keywords(path: Path, table: Any) -> dict[str, tuple[str, ...]]:
    """[keywords]: language code -> list of extra hazard words (S006-5.2)."""
    if not isinstance(table, dict):
        raise SourcesError(f"{path}: [keywords] must be a table of lists, e.g. ta = [\"வெள்ளம்\"]")
    words: dict[str, tuple[str, ...]] = {}
    for language, values in table.items():
        if not _LANGUAGE.fullmatch(language):
            raise SourcesError(f"{path}: [keywords] {language!r} is not a language code like 'ta' or 'mr'")
        if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
            raise SourcesError(f"{path}: [keywords] {language} must be a list of non-empty words")
        words[language] = tuple(v.strip() for v in values)
    return words
