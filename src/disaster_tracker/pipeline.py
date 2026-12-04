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

Spec 004: after geocoding, every event is located (locate.py): placed from the gazetteer when
Nominatim can't, given its district and state codes, checked against the district and state the
article names, and a landmark's line fetched. Also before the transaction, for the same reason.

Spec 005: each report joins the event it describes, or starts one (merge.py), inside the same
transaction, and the event's values are computed from all of its reports.

Spec 006: every new article's language is detected and saved (S006-6.1). The text goes to the LLM as it
is, in its own language (S006-6.2).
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
from disaster_tracker.geocode import GeocodeOutcome, SearchFn, geocode_event
from disaster_tracker.language import detect
from disaster_tracker.locate import AdminPlace, Located, Locator, admin_columns, location_for
from disaster_tracker.merge import MergeRules, Placement, place_report
from disaster_tracker.models import Article, Report, utcnow
from disaster_tracker.schema import DisasterEvent


class EmptyArticleError(ValueError):
    """The article text is empty or only whitespace."""


@dataclass(frozen=True)
class ArticleMeta:
    url: str | None = None
    title: str | None = None
    outlet: str | None = None
    published_on: date | None = None
    language: str | None = None           # ISO 639-1; detected from the text when not given (S006-6.1)


@dataclass(frozen=True)
class ReportOutcome:
    report_id: int
    event_id: int
    event: DisasterEvent
    geocode: GeocodeOutcome
    flags: tuple[Flag, ...] = ()          # sanity checks (S003-5.6)
    confidence: str | None = None         # high / medium / low (S004-3.4)
    review_status: str | None = None      # pending, or None (S003-6.2)
    admin: AdminPlace | None = None       # the district and state the point is in (S004-2.1)
    placement: Placement | None = None    # the event it joined or started (S005-1.3, 6.3)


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
    locator: Locator | None = None,
    rules: MergeRules | None = None,
) -> IngestResult:
    meta = meta or ArticleMeta()
    if not text.strip():
        raise EmptyArticleError("the article text is empty")

    fp = fingerprint(text)
    if (existing := _find_by_fingerprint(sessions, fp)) is not None:
        return IngestResult(article_id=existing, duplicate=True)

    extraction = extractor.extract(text, published_on=meta.published_on)       # the date goes too (S010-1.1)
    # Geocode before opening the transaction. At 1 request/second this takes seconds, and
    # SQLite would block other writers for all of that time.
    located = locate_all(extraction.events, search, locator)

    timestamp = now()
    try:
        with sessions.begin() as session:
            article = Article(
                text=text, fingerprint=fp, url=meta.url, url_normalized=normalize_url(meta.url),
                title=meta.title, outlet=meta.outlet, published_on=meta.published_on, ingested_at=timestamp,
                language=meta.language or detect(text),
            )
            session.add(article)
            outcomes = save_reports(session, article, extraction, located, timestamp, rules)
            article_id = article.id
    except IntegrityError as err:
        # Another process stored the same text between our check and our insert. Only the
        # fingerprint's unique constraint means that; any other integrity error is a real failure.
        if "fingerprint" in str(err.orig).lower() and (existing := _find_by_fingerprint(sessions, fp)) is not None:
            return IngestResult(article_id=existing, duplicate=True)
        raise

    return IngestResult(article_id=article_id, duplicate=False, model=extraction.model,
                        prompt_version=extraction.prompt_version, model_version=extraction.model_version,
                        outcomes=outcomes, cached=extraction.cached,
                        warnings=extraction.warnings + tuple(w for loc in located for w in loc.warnings))


def locate_all(events: list[DisasterEvent], search: SearchFn, locator: Locator | None) -> list[Located]:
    """Geocode, then locate, every event (S001-6; S004-2 to 6). Never raises: failures are statuses."""
    locator = locator or Locator()
    return [locator.locate(e, geocode_event(e, search)) for e in events]


def save_reports(session: Session, article: Article, extraction: Extraction, located: list[Located],
                 timestamp: datetime, rules: MergeRules | None = None) -> tuple[ReportOutcome, ...]:
    """Add one report per extracted event to `article`, checked, each in its event (S003-5, 6; S004-3; S005-1).

    Runs inside the caller's transaction. Reports are placed one by one, so the second report of an
    article sees the first and stays out of its event (S005-1.4).
    """
    rules = rules or MergeRules()
    session.flush()                           # the article gets its ID, even with no events (S001-3.5)
    reference = article.published_on or timestamp.date()
    all_flags = check_events(extraction.events, article.text, reference)
    outcomes = []
    for e, loc, figure_flags in zip(extraction.events, located, all_flags, strict=True):
        geo = loc.geocode
        flags = figure_flags + list(loc.flags)
        with session.no_autoflush:            # the report gets its event in place_report
            location = location_for(session, geo.match, loc.geometry) if geo.match else None
            report = Report(
                article=article, location=location, hazard_code=e.event_type,
                search_names=list(e.search_names),
                geocode_status=geo.status,
                geocode_precision=geo.match.precision if geo.match else None,
                geocode_query=geo.match.query if geo.match else None,
                geocode_error=geo.error,
                llm_model=extraction.model, prompt_version=extraction.prompt_version,
                llm_call_id=extraction.llm_call_id, extracted_at=timestamp,
                confidence=confidence(flags), flags=[f.as_dict() for f in flags],
                review_status="pending" if needs_review(flags) else None,
                **admin_columns(loc.admin), **_place_and_figures(e),
            )
        placement = place_report(session, report, rules)   # flushes: IDs assigned, constraints checked
        outcomes.append(ReportOutcome(report.id, report.event_id, e, geo, tuple(flags), report.confidence,
                                      report.review_status, loc.admin, placement))
    return tuple(outcomes)
