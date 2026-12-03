"""Place names -> coordinates with OpenStreetMap Nominatim (spec 001, R6; spec 002, R1.3).

The attempt order and the highway filter are the legacy script's, unchanged. They now
sit in a pure function over a `search` callable, so tests can check them without the
network. geocache.CachedSearch wraps any `search` with the geocode cache (spec 002, R5).

Spec 004 (R4): the precision comes from the object found (its place_rank and class), not from
the query; a country or a business is never accepted; NominatimClient.geometry() fetches a
landmark's line or area.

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
# (osm_type, osm_id) -> the object's GeoJSON geometry, or None (spec 004, R6)
GeometryFn = Callable[[str, int], dict[str, Any] | None]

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


# OSM classes of roads, rivers and other structures: a landmark when a way or relation (S004-4.1).
LANDMARK_CLASSES = frozenset({"highway", "waterway", "railway", "bridge", "man_made", "aeroway"})
# A business named after a place is not the place: "Route 90" in Israel is only a deli (S004-4.3).
BUSINESS_CLASSES = frozenset({"shop", "office", "craft"})
COUNTRY_MAX_RANK = 4          # place_rank 4 = a country; never a match (S004-4.2)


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
    place_rank: int | None = None         # Nominatim's place_rank (S004-4.4)
    address_type: str | None = None       # Nominatim's addresstype, e.g. state_district
    geocoder: str = "nominatim"           # or a gazetteer source, for a point placed from it (S004-5.1)
    admin_code: str | None = None         # the gazetteer area, for a point placed from it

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


def place_rank(hit: dict[str, Any]) -> int | None:
    """Nominatim's place_rank (a number, or a string in some answers), or None."""
    try:
        return int(hit["place_rank"])
    except (KeyError, TypeError, ValueError):
        return None


def precision_of(hit: dict[str, Any], attempt: Attempt) -> Precision:
    """What the object found is, not what was asked for (S004-4.1; design §7).

    Ranks: 5-9 states and regions, 10-12 districts and counties, 13+ cities down to buildings.
    Without a rank (a test fake, another server), the query decides, as before spec 004.
    """
    rank = place_rank(hit)
    if rank is None:
        return attempt.precision
    # A road or river is a line or area. A node of those classes is a point in a place: "Dahej" matched
    # Dahej railway station (spec 004 verification), which says where the town is.
    if hit.get("class") in LANDMARK_CLASSES and hit.get("osm_type") != "node":
        return "landmark"
    if attempt.precision == "landmark" and rank >= 13:   # the landmark query found a site, not an admin area
        return "landmark"
    if rank <= 9:
        return "region"
    if rank <= 12:
        return "district"
    return "local"


def acceptable(hit: dict[str, Any], attempt: Attempt) -> bool:
    """Whether a hit may be the match for this query (S001-6.2; S004-4.2, 4.3)."""
    # class 'highway' = streets and roads. Without this filter "Tze'elim" matched a
    # STREET called Tze'elim in Jerusalem, ~100 km from the kibbutz (S001-6.2).
    if hit.get("class") == "highway" and not attempt.allow_streets:
        return False
    if hit.get("class") in BUSINESS_CLASSES:
        return False
    rank = place_rank(hit)
    return rank is None or rank > COUNTRY_MAX_RANK      # a dot in the middle of a country is misleading


def _to_match(hit: dict[str, Any], attempt: Attempt) -> GeocodeMatch:
    osm_id = hit.get("osm_id")
    return GeocodeMatch(
        lat=float(hit["lat"]),
        lon=float(hit["lon"]),
        precision=precision_of(hit, attempt),
        query=attempt.query,
        feature_class=hit.get("class"),
        feature_type=hit.get("type"),
        osm_type=hit.get("osm_type"),
        osm_id=int(osm_id) if osm_id is not None else None,
        display_name=hit.get("display_name"),
        place_rank=place_rank(hit),
        address_type=hit.get("addresstype"),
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
            if acceptable(hit, attempt):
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
        return self._get(f"{self.url}?{urlencode(params)}")

    def geometry(self, osm_type: str, osm_id: int) -> dict[str, Any] | None:
        """The line or area of one OSM object as GeoJSON, or None if Nominatim has none (S004-6.1).

        /lookup with polygon_geojson=1, simplified to about 50 m. Same rate limit, User-Agent and
        retries as a search.
        """
        params = {"osm_ids": f"{osm_type[:1].upper()}{osm_id}", "format": "json", "polygon_geojson": 1,
                  "polygon_threshold": POLYGON_THRESHOLD}
        answer = self._get(f"{lookup_url(self.url)}?{urlencode(params)}")
        return next((r["geojson"] for r in answer if isinstance(r, dict) and r.get("geojson")), None)

    def _get(self, url: str) -> Any:
        request = urllib.request.Request(url, headers={"User-Agent": self.user_agent})

        def attempt(_number: int) -> Any:
            self._limiter.wait()
            with self._opener(request, timeout=self._timeout) as response:
                return json.load(response)

        return call_with_retry(attempt, policy=self._retry, is_transient=is_transient_http_error, sleep=self._sleep)


POLYGON_THRESHOLD = 0.0005      # degrees, about 50 m: enough for a map, far smaller than the full line


def lookup_url(search_url: str) -> str:
    """The /lookup endpoint next to a /search endpoint: https://host/search -> https://host/lookup."""
    base = search_url.rstrip("/")
    return base.rsplit("/", 1)[0] + "/lookup"
