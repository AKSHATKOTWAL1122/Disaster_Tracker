"""One article in -> article, reports, events and locations saved (spec 001; design §5).

    1. blank text?            -> EmptyArticleError, no external calls
    2. fingerprint known?     -> duplicate result, no external calls
    3. LLM extraction         -> an exception here means nothing is stored
    4. geocode every event    -> never raises; status recorded per report
    5. ONE transaction        -> all rows saved together, or none

Spec 002: the extractor is normally a LoggedExtractor, so step 3 may reuse a stored answer,
and each report records the llm_calls row its answer came from.

Spec 003: every report is checked (checks.py) and saved with its flags, confidence and review
status. `save_reports` is shared with `dtrack reextract`, so both save in exactly the same way.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import fingerprint, normalize_url
from disaster_tracker.checks import Flag, check_events, confidence, needs_review
from disaster_tracker.extract import Extraction, Extractor
from disaster_tracker.geocode import GeocodeMatch, GeocodeOutcome, SearchFn, geocode_event
from disaster_tracker.models import Article, Event, Location, Report, utcnow
from disaster_tracker.schema import DisasterEvent

GEOCODER = "nominatim"


class EmptyArticleError(ValueError):
    """The article text is empty or only whitespace."""


@dataclass(frozen=True)
class ArticleMeta:
    url: str | None = None
    title: str | None = None
    outlet: str | None = None
    published_on: date | None = None


@dataclass(frozen=True)
class ReportOutcome:
    report_id: int
    event_id: int
    event: DisasterEvent
    geocode: GeocodeOutcome
    flags: tuple[Flag, ...] = ()          # sanity checks (S003-5.6)
    confidence: str | None = None         # high / medium / low (S003-6.1)
    review_status: str | None = None      # pending, or None (S003-6.2)


@dataclass(frozen=True)
class IngestResult:
    article_id: int
    duplicate: bool                       # True -> nothing was sent to the LLM or saved
    model: str | None = None
    prompt_version: str | None = None
    model_version: str | None = None      # listed version of the model that answered (S003-1.4)
    outcomes: tuple[ReportOutcome, ...] = ()
    cached: bool = False                  # True -> the LLM answer was a stored one; no request (S002-3.4)
    warnings: tuple[str, ...] = ()        # model warnings (S002-4.1, 4.2)


def _find_by_fingerprint(sessions: sessionmaker[Session], fp: str) -> int | None:
    with sessions() as session:
        return session.scalar(select(Article.id).where(Article.fingerprint == fp))


def location_for(session: Session, match: GeocodeMatch) -> Location:
    """Reuse the row for this OSM object if there is one (S001-4.4), otherwise create it."""
    if match.osm_type is not None and match.osm_id is not None:
        existing = session.scalar(
            select(Location).where(
                Location.geocoder == GEOCODER,
                Location.osm_type == match.osm_type,
                Location.osm_id == match.osm_id,
            )
        )
        if existing is not None:
            return existing
    location = Location(
        geocoder=GEOCODER, osm_type=match.osm_type, osm_id=match.osm_id, lat=match.lat, lon=match.lon,
        feature_class=match.feature_class, feature_type=match.feature_type, display_name=match.display_name,
    )
    session.add(location)
    return location


def _place_and_figures(e: DisasterEvent) -> dict:
    """The columns reports and events share, as the article stated them."""
    return dict(
        landmark=e.landmark, place=e.place, district=e.district, state=e.state,
        country=e.country, country_code=e.country_code, event_date=e.date,
        deaths=e.deaths, displaced=e.displaced, shelters_damaged=e.shelters_damaged,
        is_current=e.is_current_event, summary=e.summary,
    )


def ingest_article(
    sessions: sessionmaker[Session],
    text: str,
    *,
    extractor: Extractor,
    search: SearchFn,
    meta: ArticleMeta | None = None,
    now: Callable[[], datetime] = utcnow,
) -> IngestResult:
    meta = meta or ArticleMeta()
    if not text.strip():
        raise EmptyArticleError("the article text is empty")

    fp = fingerprint(text)
    if (existing := _find_by_fingerprint(sessions, fp)) is not None:
        return IngestResult(article_id=existing, duplicate=True)

    extraction = extractor.extract(text)
    # Geocode before opening the transaction. At 1 request/second this takes seconds, and
    # SQLite would block other writers for all of that time.
    geocodes = [geocode_event(e, search) for e in extraction.events]

    timestamp = now()
    try:
        with sessions.begin() as session:
            article = Article(
                text=text, fingerprint=fp, url=meta.url, url_normalized=normalize_url(meta.url),
                title=meta.title, outlet=meta.outlet, published_on=meta.published_on, ingested_at=timestamp,
            )
            session.add(article)
            outcomes = save_reports(session, article, extraction, geocodes, timestamp)
            article_id = article.id
    except IntegrityError as err:
        # Another process stored the same text between our check and our insert. Only the
        # fingerprint's unique constraint means that; any other integrity error is a real failure.
        if "fingerprint" in str(err.orig).lower() and (existing := _find_by_fingerprint(sessions, fp)) is not None:
            return IngestResult(article_id=existing, duplicate=True)
        raise

    return IngestResult(article_id=article_id, duplicate=False, model=extraction.model,
                        prompt_version=extraction.prompt_version, model_version=extraction.model_version,
                        outcomes=outcomes, cached=extraction.cached, warnings=extraction.warnings)


def save_reports(session: Session, article: Article, extraction: Extraction, geocodes: list[GeocodeOutcome],
                 timestamp: datetime) -> tuple[ReportOutcome, ...]:
    """Add one report and one event per extracted event to `article`, checked (spec 001 §5; S003-5, 6).

    Runs inside the caller's transaction. Flushes, so the returned outcomes carry their IDs.
    """
    reference = article.published_on or timestamp.date()
    all_flags = check_events(extraction.events, article.text, reference)
    saved: list[tuple[Report, DisasterEvent, GeocodeOutcome, list[Flag]]] = []
    for e, geo, flags in zip(extraction.events, geocodes, all_flags, strict=True):
        location = location_for(session, geo.match) if geo.match else None
        shared = _place_and_figures(e)
        level = confidence(flags)
        # One new event per report until spec 005 merges them (S001-4.3).
        event = Event(hazard_code=e.event_type, location=location, confidence=level,
                      created_at=timestamp, updated_at=timestamp, **shared)
        report = Report(
            article=article, event=event, location=location, hazard_code=e.event_type,
            search_names=list(e.search_names),
            geocode_status=geo.status,
            geocode_precision=geo.match.precision if geo.match else None,
            geocode_query=geo.match.query if geo.match else None,
            geocode_error=geo.error,
            llm_model=extraction.model, prompt_version=extraction.prompt_version,
            llm_call_id=extraction.llm_call_id, extracted_at=timestamp,
            confidence=level, flags=[f.as_dict() for f in flags],
            review_status="pending" if needs_review(flags) else None,
            **shared,
        )
        session.add_all([event, report])
        saved.append((report, e, geo, flags))
    session.flush()   # assigns IDs; any constraint error surfaces here and rolls back
    return tuple(ReportOutcome(r.id, r.event_id, e, geo, tuple(flags), r.confidence, r.review_status)
                 for r, e, geo, flags in saved)
