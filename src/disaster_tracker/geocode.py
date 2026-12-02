"""Place names -> coordinates with OpenStreetMap Nominatim (spec 001, R6; spec 002, R1.3).

The attempt order and the highway filter are the legacy script's, unchanged. They now
sit in a pure function over a `search` callable, so tests can check them without the
network. geocache.CachedSearch wraps any `search` with the geocode cache (spec 002, R5).

Coordinates come from the geocoder, never from the LLM (constitution rule 3).
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlencode

from disaster_tracker.retry import (
    NOMINATIM_RETRY,
    RetryPolicy,
    call_with_retry,
    describe,
    is_transient_http_error,
)

# (query, country_code or None) -> Nominatim hits as parsed JSON
SearchFn = Callable[[str, str | None], list[dict[str, Any]]]

Precision = Literal["local", "landmark", "district", "region"]
Status = Literal["matched", "not_found", "error"]


class Place(Protocol):
    """What geocoding reads. A DisasterEvent from the LLM and a stored Report both have it (spec 002 §5)."""

    place: str | None
    search_names: list[str]
    landmark: str | None
    district: str | None
    state: str | None
    country_code: str | None


@dataclass(frozen=True)
class Attempt:
    query: str
    allow_streets: bool
    precision: Precision


@dataclass(frozen=True)
class GeocodeMatch:
    lat: float
    lon: float
    precision: Precision
    query: str
    feature_class: str | None
    feature_type: str | None
    osm_type: str | None
    osm_id: int | None
    display_name: str | None

    @property
    def geocoded_from(self) -> str:
        """Same format as the legacy `geocoded_from` column, e.g. 'Dhemaji -> boundary/administrative'."""
        return f"{self.query} -> {self.feature_class}/{self.feature_type}"


@dataclass(frozen=True)
class GeocodeOutcome:
    status: Status
    match: GeocodeMatch | None = None
    error: str | None = None


def build_attempts(e: Place) -> list[Attempt]:
    """Queries to try, most specific first (S001-6.1).

    Short queries work best: "Ashosh River, southern Israel" found nothing, "Ashosh" does.
    The landmark comes AFTER the place names, because "Route 90" alone would match a random
    spot on a 500 km road. There's never a country-only fallback: a dot in the middle of a
    country is misleading.
    """
    candidates: list[tuple[str | None, bool, Precision]] = [(e.place, False, "local")]
    candidates += [(name, False, "local") for name in (e.search_names or [])]
    candidates += [
        (e.landmark, True, "landmark"),    # streets are OK only when searching for the road itself
        (e.district, False, "district"),
        (e.state, False, "region"),        # rough! filter on precision in QGIS if needed
    ]
    attempts: list[Attempt] = []
    tried: set[str] = set()
    for query, allow_streets, precision in candidates:
        query = (query or "").strip()
        if not query or query in tried:
            continue
        tried.add(query)
        attempts.append(Attempt(query, allow_streets, precision))
    return attempts


def _to_match(hit: dict[str, Any], attempt: Attempt) -> GeocodeMatch:
    osm_id = hit.get("osm_id")
    return GeocodeMatch(
        lat=float(hit["lat"]),
        lon=float(hit["lon"]),
        precision=attempt.precision,
        query=attempt.query,
        feature_class=hit.get("class"),
        feature_type=hit.get("type"),
        osm_type=hit.get("osm_type"),
        osm_id=int(osm_id) if osm_id is not None else None,
        display_name=hit.get("display_name"),
    )


def geocode_event(e: Place, search: SearchFn) -> GeocodeOutcome:
    """Try each attempt in order. Never raises: failures come back as a status (S001-6.5).

    As in the legacy script, an error stops the attempts: if Nominatim is down, the next
    query would fail too. By then the client has already retried the query (S002-1.3).
    """
    for attempt in build_attempts(e):
        try:
            hits = search(attempt.query, e.country_code)
        except Exception as err:  # any failure becomes a stored status
            return GeocodeOutcome("error", error=f"{attempt.query!r}: {describe(err)}")
        for hit in hits:
            # class 'highway' = streets and roads. Without this filter "Tze'elim" matched a
            # STREET called Tze'elim in Jerusalem, ~100 km from the kibbutz (S001-6.2).
            if hit.get("class") == "highway" and not attempt.allow_streets:
                continue
            return GeocodeOutcome("matched", match=_to_match(hit, attempt))
    return GeocodeOutcome("not_found")


class RateLimiter:
    """Leaves at least `min_interval` seconds between the starts of calls (S001-6.4)."""

    def __init__(self, min_interval: float = 1.0, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] | None = None):
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            remaining = self._last + self.min_interval - self._clock()
            if remaining > 0:
                sleep = time.sleep if self._sleep is None else self._sleep   # late lookup: tests block real sleeps
                sleep(remaining)
        self._last = self._clock()


class NominatimClient:
    """A SearchFn backed by Nominatim. Policy: at most 1 request/second, identify yourself.

    Transient failures (408, 429, 5xx, timeouts, connection errors) are retried, waiting 2 s
    then 4 s, or longer if Nominatim sends Retry-After. Every attempt waits for the rate
    limiter and sends the User-Agent (S002-1.3). A 403 (blocked) is never retried.
    """

    def __init__(self, url: str, user_agent: str, *, limiter: RateLimiter | None = None,
                 opener: Callable[..., Any] = urllib.request.urlopen, timeout: float = 10,
                 retry: RetryPolicy = NOMINATIM_RETRY, sleep: Callable[[float], None] | None = None):
        self.url = url
        self.user_agent = user_agent
        self._limiter = limiter or RateLimiter(1.0, sleep=sleep)
        self._opener = opener
        self._timeout = timeout
        self._retry = retry
        self._sleep = sleep

    def __call__(self, query: str, country_code: str | None) -> list[dict[str, Any]]:
        params: dict[str, str | int] = {"q": query, "format": "json", "limit": 5}
        if country_code:
            params["countrycodes"] = country_code.lower()   # search only inside this country (S001-6.3)
        request = urllib.request.Request(
            f"{self.url}?{urlencode(params)}", headers={"User-Agent": self.user_agent}
        )

        def attempt(_number: int) -> list[dict[str, Any]]:
            self._limiter.wait()
            with self._opener(request, timeout=self._timeout) as response:
                return json.load(response)

        return call_with_retry(attempt, policy=self._retry, is_transient=is_transient_http_error, sleep=self._sleep)
