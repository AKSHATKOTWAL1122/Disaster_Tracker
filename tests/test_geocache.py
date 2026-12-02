"""Spec 002, R5: each question is sent to Nominatim once, and stored answers are used like fresh ones."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from conftest import FakeSearch, hit, make_event
from disaster_tracker.config import ConfigError, load_settings
from disaster_tracker.geocache import CachedSearch
from disaster_tracker.geocode import geocode_event
from disaster_tracker.models import GeocodeCacheEntry

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


class Now:
    def __init__(self, at: datetime = T0):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def cached(sessions, inner, now=None, days=90) -> CachedSearch:
    return CachedSearch(inner, sessions, max_age=timedelta(days=days), now=now or Now())


def entries(sessions) -> list[GeocodeCacheEntry]:
    with sessions() as s:
        return list(s.scalars(select(GeocodeCacheEntry).order_by(GeocodeCacheEntry.id)))


def test_answers_are_stored_whole_including_empty_ones(sessions):
    """S002-5.1: every hit Nominatim returned is stored, keyed by geocoder, normalised query and country;
    "nothing found" is stored too."""
    hits = [hit(27.48, 94.58, osm_id=101), hit(27.5, 94.6, cls="highway", typ="primary", osm_id=7)]
    search = cached(sessions, FakeSearch({"Dhemaji": hits}))
    assert search("Dhemaji", "IN") == hits
    assert search("Atlantis", None) == []

    dhemaji, atlantis = entries(sessions)
    assert (dhemaji.geocoder, dhemaji.query, dhemaji.query_key, dhemaji.country_code) == (
        "nominatim", "Dhemaji", "dhemaji", "in")
    assert dhemaji.hits == hits and dhemaji.fetched_at.replace(tzinfo=UTC) == T0
    assert (atlantis.query_key, atlantis.country_code, atlantis.hits) == ("atlantis", "", [])


def test_a_repeated_question_is_answered_without_nominatim(sessions):
    """S002-5.2: the same query and country within the limit come from the cache: no request, no rate-limit wait."""
    inner = FakeSearch({"Dhemaji": [hit(27.48, 94.58)]})
    now = Now()
    search = cached(sessions, inner, now=now)
    search("Dhemaji", "in")
    now.at = T0 + timedelta(days=89)
    assert search("  DHEMAJI ", "IN") == [hit(27.48, 94.58)]      # same normalised query, same country
    assert search("Atlantis", "in") == [] and search("Atlantis", "in") == []
    assert inner.calls == [("Dhemaji", "in"), ("Atlantis", "in")]
    assert (search.hits, search.misses) == (2, 2)


def test_the_country_is_part_of_the_question(sessions):
    """S002-5.2: "Victoria" in Canada and "Victoria" anywhere are different questions."""
    inner = FakeSearch({"Victoria": [hit(48.4, -123.4)]})
    search = cached(sessions, inner)
    search("Victoria", "ca")
    search("Victoria", None)
    assert inner.calls == [("Victoria", "ca"), ("Victoria", None)]
    assert [e.country_code for e in entries(sessions)] == ["ca", ""]


def test_an_old_answer_is_asked_again_and_replaced(sessions):
    """S002-5.3: past DT_GEOCODE_CACHE_DAYS the question goes to Nominatim again; the new answer replaces the old."""
    inner = FakeSearch({"Dhemaji": []})
    now = Now()
    search = cached(sessions, inner, now=now)
    search("Dhemaji", "in")
    inner.hits["Dhemaji"] = [hit(27.48, 94.58)]                      # someone mapped it on OSM since
    now.at = T0 + timedelta(days=91)
    assert search("Dhemaji", "in") == [hit(27.48, 94.58)]
    (entry,) = entries(sessions)
    assert entry.hits == [hit(27.48, 94.58)]
    assert entry.fetched_at.replace(tzinfo=UTC) == T0 + timedelta(days=91)
    assert len(inner.calls) == 2


def test_zero_days_means_always_ask_again(sessions):
    """S002-5.3: DT_GEOCODE_CACHE_DAYS=0 turns reuse off; answers are still stored."""
    inner = FakeSearch({"Dhemaji": [hit(27.48, 94.58)]})
    search = cached(sessions, inner, days=0)
    search("Dhemaji", "in")
    search("Dhemaji", "in")
    assert len(inner.calls) == 2 and len(entries(sessions)) == 1


def test_failed_requests_are_not_stored(sessions):
    """S002-5.4: an error reaches the caller and leaves nothing in the cache, so the next try asks again."""
    inner = FakeSearch(fail_on={"Haflong"})
    search = cached(sessions, inner)
    for _ in range(2):
        with pytest.raises(OSError):
            search("Haflong", "in")
    assert entries(sessions) == [] and len(inner.calls) == 2


def test_stored_answers_go_through_the_street_filter_like_fresh_ones(sessions):
    """S002-5.5: the cache holds the street hit too; geocode_event still skips it for a place, and still
    takes it for the landmark."""
    street = hit(31.77, 35.21, cls="highway", typ="residential", osm_type="way", osm_id=55)
    kibbutz = hit(31.1, 34.5, cls="place", typ="village", osm_type="node", osm_id=66)
    inner = FakeSearch({"Tze'elim": [street, kibbutz]})
    search = cached(sessions, inner)

    as_place = make_event(place="Tze'elim", district=None, state=None)
    as_landmark = make_event(place=None, landmark="Tze'elim", district=None, state=None)
    fresh = geocode_event(as_place, search)
    from_cache = geocode_event(as_place, search)
    landmark = geocode_event(as_landmark, search)

    assert len(inner.calls) == 1
    assert fresh == from_cache
    assert from_cache.match.osm_id == 66                     # the street was skipped
    assert landmark.match.osm_id == 55                       # but a landmark may be a street


def test_cache_days_setting(monkeypatch):
    """S002-5.2: DT_GEOCODE_CACHE_DAYS defaults to 90 and must be a whole number."""
    assert load_settings(env={}).geocode_cache_days == 90
    assert load_settings(env={"DT_GEOCODE_CACHE_DAYS": "7"}).geocode_cache_days == 7
    with pytest.raises(ConfigError, match="DT_GEOCODE_CACHE_DAYS"):
        load_settings(env={"DT_GEOCODE_CACHE_DAYS": "a week"})
