"""Ask Nominatim each question once (spec 002, R5; design §4).

`CachedSearch` is a SearchFn wrapped around another SearchFn (normally NominatimClient).
It stores Nominatim's whole answer, empty answers included, so the attempt order and the
street filter in geocode_event still decide which hit to use (S002-5.5). Failed requests
are never stored (S002-5.4).

Each answer is saved in its own short transaction, separate from the article's: a
Nominatim answer is valid whether or not the article gets saved.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import normalize_text
from disaster_tracker.geocode import SearchFn
from disaster_tracker.models import GeocodeCacheEntry, as_utc, utcnow

DEFAULT_MAX_AGE_DAYS = 90


class CachedSearch:
    """A SearchFn that answers from geocode_cache when it can (S002-5.1–5.3)."""

    def __init__(
        self,
        inner: SearchFn,
        sessions: sessionmaker[Session],
        *,
        max_age: timedelta = timedelta(days=DEFAULT_MAX_AGE_DAYS),
        geocoder: str = "nominatim",
        now: Callable[[], datetime] = utcnow,
    ):
        self.inner = inner
        self.max_age = max_age
        self.geocoder = geocoder
        self._sessions = sessions
        self._now = now
        self.hits = 0          # answered from the cache
        self.misses = 0        # sent to the geocoder

    def __call__(self, query: str, country_code: str | None) -> list[dict[str, Any]]:
        key = normalize_text(query)
        country = (country_code or "").lower()      # "" = no country, so the unique key works (design §4)
        with self._sessions() as session:
            entry = self._find(session, key, country)
            if entry is not None and self._now() - as_utc(entry.fetched_at) < self.max_age:
                self.hits += 1
                return list(entry.hits)

        self.misses += 1
        answer = self.inner(query, country_code)    # an exception here is not stored (S002-5.4)
        self._store(query, key, country, answer)
        return answer

    def _find(self, session: Session, key: str, country: str) -> GeocodeCacheEntry | None:
        return session.scalars(
            select(GeocodeCacheEntry).where(
                GeocodeCacheEntry.geocoder == self.geocoder,
                GeocodeCacheEntry.query_key == key,
                GeocodeCacheEntry.country_code == country,
            )
        ).first()

    def _store(self, query: str, key: str, country: str, answer: list[dict[str, Any]]) -> None:
        """Insert, or replace an expired entry (S002-5.3)."""
        try:
            with self._sessions.begin() as session:
                entry = self._find(session, key, country)
                if entry is None:
                    session.add(GeocodeCacheEntry(geocoder=self.geocoder, query=query, query_key=key,
                                                  country_code=country, hits=answer, fetched_at=self._now()))
                else:
                    entry.hits, entry.fetched_at = answer, self._now()
        except IntegrityError:
            # Another process stored the same key a moment ago. Its answer is as good as ours.
            pass
