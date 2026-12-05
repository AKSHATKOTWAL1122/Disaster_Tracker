"""`dtrack fetch`: list every source, record new pages, turn pending ones into articles (spec 006; design §10).

    run_fetch(sessions, sources, lister=, fetcher=, ingest=, ...) -> FetchSummary

    for each source     list its items; record the new ones (pending) and the listing          R2
    queue               pending and failed items of these sources, newest first                R7.2
    for each item       stored URL? -> known_url                                              R3.1
                        download (robots.txt, delays) and take the main text                  R3, R4
                        detect the language; no hazard word -> irrelevant                    R5, R6
                        save it as `dtrack ingest` does -> ingested / duplicate              R7.1
                        an error -> failed, tried again next run, gave_up after 3            R7.3

Each item's status is saved in its own short transaction, after its article's. If the process dies
in between, the next run finds the article by its URL and records the item as `known_url`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import normalize_url
from disaster_tracker.feeds import FeedItem, SourceSkipped
from disaster_tracker.language import detect
from disaster_tracker.links import remove_link_lines
from disaster_tracker.models import Article, SourceRun, utcnow
from disaster_tracker.models import FeedItem as FeedItemRow
from disaster_tracker.pages import MIN_TEXT, article_text, page_text
from disaster_tracker.pipeline import ArticleMeta, IngestResult
from disaster_tracker.relevance import hazard_word, languages_with_words
from disaster_tracker.retry import describe
from disaster_tracker.sources import Source
from disaster_tracker.web import Blocked, NotArticle, Page, RobotsUnavailable, site_of

DEFAULT_MAX_ARTICLES = 30          # to the LLM per run (S006-7.2)
DEFAULT_STOP_AFTER = 3             # LLM or database failures in a row (S006-7.3), as `dtrack batch`
MAX_ATTEMPTS = 3                   # an item that failed this often is given up (S006-7.3)
RETRIED = ("pending", "failed")    # every other status is final: the page is never fetched again
FAILED = ("failed", "gave_up")
NOTE_CHARS = 80                    # of each removed link line, quoted in the detail (S011-1.3)


class Fetcher(Protocol):
    def get(self, url: str, *, kind: str = "page") -> Page: ...


Lister = Callable[[Source], list[FeedItem]]
Ingest = Callable[[str, ArticleMeta], IngestResult]


@dataclass(frozen=True)
class Listing:
    source: Source
    status: str                    # ok / failed / skipped (S006-2.6)
    items: int = 0
    new_items: int = 0
    error: str | None = None


@dataclass(frozen=True)
class Processed:
    number: int                    # 1-based position in this run's queue
    total: int
    url: str
    title: str | None
    status: str                    # the item's status after this run, `pending` if left for the next one
    detail: str | None = None
    language: str | None = None
    result: IngestResult | None = None

    @property
    def joined(self) -> int:
        """Reports that joined an existing event (S005-6.3)."""
        if self.result is None:
            return 0
        return sum(1 for o in self.result.outcomes if o.placement and o.placement.status == "merged")


@dataclass
class FetchSummary:
    listings: list[Listing] = field(default_factory=list)
    processed: list[Processed] = field(default_factory=list)
    queued: int = 0
    not_reached: int = 0           # left pending: the cap, a stop or an interruption
    sent_to_llm: int = 0           # articles that cost a request (S006-7.2)
    stopped: bool = False          # stop_after failures in a row
    interrupted: bool = False      # Control+C
    unknown_languages: Counter[str] = field(default_factory=Counter)   # S006-5.4
    warnings: list[str] = field(default_factory=list)

    @property
    def statuses(self) -> Counter[str]:
        return Counter(p.status for p in self.processed)

    @property
    def events(self) -> int:
        return sum(len(p.result.outcomes) for p in self.processed if p.result and not p.result.duplicate)

    @property
    def joined(self) -> int:
        return sum(p.joined for p in self.processed)

    @property
    def ok(self) -> bool:
        """Exit status 0 (S006-7.5): every source listed or skipped, no item failed, the run not stopped."""
        return (all(listing.status != "failed" for listing in self.listings) and not self.stopped
                and not any(p.status in FAILED for p in self.processed))


# ----------------------------------------------------------------------- listing ----

def record_listing(sessions: sessionmaker[Session], source: Source, items: Iterable[FeedItem],
                   now: datetime) -> Listing:
    """Save the source's new items (status pending) and the listing, in one transaction (S006-2.5, 2.6)."""
    items = list(items)
    fresh: dict[str, FeedItem] = {}
    for item in items:
        if (key := normalize_url(item.url)) and key not in fresh:
            fresh[key] = item
    with sessions.begin() as session:
        known = set(session.scalars(select(FeedItemRow.url_normalized)
                                    .where(FeedItemRow.url_normalized.in_(list(fresh)))))
        new = {k: v for k, v in fresh.items() if k not in known}
        for key, item in new.items():
            session.add(FeedItemRow(
                url=item.url, url_normalized=key, source=source.name, source_kind=source.kind, title=item.title,
                outlet=item.outlet, published_on=item.published_on, listed_text=item.text, status="pending",
                attempts=0, first_seen_at=now))
        session.add(SourceRun(source=source.name, source_kind=source.kind, listed_at=now, status="ok",
                              items=len(items), new_items=len(new)))
    return Listing(source, "ok", len(items), len(new))


def _record_problem(sessions: sessionmaker[Session], source: Source, status: str, error: str, now: datetime) -> Listing:
    with sessions.begin() as session:
        session.add(SourceRun(source=source.name, source_kind=source.kind, listed_at=now, status=status, items=0,
                              new_items=0, error=error))
    return Listing(source, status, error=error)


# ------------------------------------------------------------------------- queue ----

@dataclass(frozen=True)
class _Queued:
    id: int
    url: str
    url_normalized: str
    source_kind: str
    title: str | None
    outlet: str | None
    published_on: date | None
    listed_text: str | None
    first_seen_at: datetime


def queue(sessions: sessionmaker[Session], names: Sequence[str]) -> list[_Queued]:
    """Pending and failed items of these sources, newest first: publication date, then listing time (S006-7.2)."""
    with sessions() as session:
        rows = session.scalars(select(FeedItemRow).where(FeedItemRow.status.in_(RETRIED),
                                                         FeedItemRow.source.in_(list(names)))).all()
        items = [_Queued(r.id, r.url, r.url_normalized, r.source_kind, r.title, r.outlet, r.published_on,
                         r.listed_text, r.first_seen_at) for r in rows]
    # Sorted here, not in SQL: "NULLS LAST" is spelled differently by different databases (rule 12).
    return sorted(items, key=lambda q: (q.published_on or date.min, q.first_seen_at, q.id), reverse=True)


def _save(sessions: sessionmaker[Session], item_id: int, status: str, detail: str | None, now: datetime, *,
          language: str | None = None, article_id: int | None = None, failed: bool = False) -> str:
    """Store the item's outcome; a failure counts an attempt, and the third gives it up (S006-7.3)."""
    with sessions.begin() as session:
        row = session.get(FeedItemRow, item_id)
        row.last_attempt_at = now
        if failed:
            row.attempts += 1
            if row.attempts >= MAX_ATTEMPTS:
                status, detail = "gave_up", f"{detail} (failed {row.attempts} times; not tried again)"
        row.status, row.detail = status, detail
        if language is not None:
            row.language = language
        if article_id is not None:
            row.article_id = article_id
        return status


def _stored_article(sessions: sessionmaker[Session], url_normalized: str) -> int | None:
    with sessions() as session:
        return session.scalar(select(Article.id).where(Article.url_normalized == url_normalized)
                              .order_by(Article.id).limit(1))


def usable_date(value: date | None, today: date) -> date | None:
    """A publication date, unless it is more than a day after today (S006-4.4): a local date may be a day ahead."""
    return value if value is not None and value <= today + timedelta(days=1) else None


# --------------------------------------------------------------------------- run ----

def run_fetch(
    sessions: sessionmaker[Session],
    sources: Sequence[Source],
    *,
    lister: Lister,
    fetcher: Fetcher,
    ingest: Ingest,
    keywords: Mapping[str, Sequence[str]] | None = None,
    max_articles: int = DEFAULT_MAX_ARTICLES,
    stop_after: int = DEFAULT_STOP_AFTER,
    now: Callable[[], datetime] = utcnow,
    on_listing: Callable[[Listing], None] = lambda _listing: None,
    on_queue: Callable[[int], None] = lambda _count: None,
    on_item: Callable[[Processed], None] = lambda _processed: None,
    on_warning: Callable[[str], None] = lambda _warning: None,
) -> FetchSummary:
    summary = FetchSummary()
    try:
        for source in sources:
            summary.listings.append(listing := _list(sessions, source, lister, now()))
            on_listing(listing)
    except KeyboardInterrupt:
        summary.interrupted = True
        return summary

    todo = queue(sessions, [s.name for s in sources])
    summary.queued = len(todo)
    on_queue(len(todo))
    covered = languages_with_words(keywords)
    unavailable: set[str] = set()          # sites whose robots.txt couldn't be read this run
    in_a_row = 0
    for number, item in enumerate(todo, start=1):
        if summary.sent_to_llm >= max_articles or in_a_row >= stop_after:
            summary.stopped = in_a_row >= stop_after
            summary.not_reached = len(todo) - number + 1
            break
        try:
            done, llm_failure = _process(sessions, item, number, len(todo), fetcher, ingest, keywords, now(),
                                         unavailable)
        except KeyboardInterrupt:          # the item stays pending; what is saved is kept (S006-7.5)
            summary.interrupted = True
            summary.not_reached = len(todo) - number + 1
            break
        in_a_row = in_a_row + 1 if llm_failure else 0 if done.status in ("ingested", "duplicate") else in_a_row
        if done.result is not None and not done.result.duplicate and not done.result.cached or llm_failure:
            summary.sent_to_llm += 1
        if done.status == "irrelevant" and done.language and done.language not in covered:
            summary.unknown_languages[done.language] += 1
        for warning in done.result.warnings if done.result else ():
            if warning not in summary.warnings:
                summary.warnings.append(warning)
                on_warning(warning)
        summary.processed.append(done)
        on_item(done)
    return summary


def _list(sessions: sessionmaker[Session], source: Source, lister: Lister, now: datetime) -> Listing:
    """One source's listing. A failure is recorded and doesn't stop the others (S006-2.2)."""
    try:
        items = lister(source)
    except SourceSkipped as skipped:
        return _record_problem(sessions, source, "skipped", str(skipped), now)
    except Exception as err:
        return _record_problem(sessions, source, "failed", describe(err), now)
    return record_listing(sessions, source, items, now)


def removed_note(lines: Sequence[str]) -> str:
    """`removed 1 link line: "Also Read: …"`, each line cut to NOTE_CHARS (S011-1.3)."""
    quoted = ", ".join(f'"{line if len(line) <= NOTE_CHARS else line[:NOTE_CHARS - 1].rstrip() + "…"}"'
                       for line in lines)
    return f"removed {len(lines)} link line{'' if len(lines) == 1 else 's'}: {quoted}"


def _process(sessions: sessionmaker[Session], item: _Queued, number: int, total: int, fetcher: Fetcher,
             ingest: Ingest, keywords: Mapping[str, Sequence[str]] | None, now: datetime,
             unavailable: set[str]) -> tuple[Processed, bool]:
    """One item, start to end. Returns what happened, and whether it was an LLM or database failure."""
    removed: tuple[str, ...] = ()               # link lines taken out of the main text (S011-1.2)

    def finish(status: str, detail: str | None = None, *, language: str | None = None, article_id: int | None = None,
               failed: bool = False, result: IngestResult | None = None) -> Processed:
        if removed:                                                                       # S011-1.3
            detail = "; ".join(part for part in (detail, removed_note(removed)) if part)
        status = _save(sessions, item.id, status, detail, now, language=language, article_id=article_id,
                       failed=failed)
        return Processed(number, total, item.url, item.title, status, detail, language, result)

    if (stored := _stored_article(sessions, item.url_normalized)) is not None:        # S006-3.1
        return finish("known_url", f"already stored as article #{stored}", article_id=stored), False

    page_title = page_outlet = None
    page_date: date | None = None
    if item.source_kind == "reliefweb" and item.listed_text:
        main = item.listed_text                                                           # S006-4.1
    else:
        if site_of(item.url) in unavailable:
            return Processed(number, total, item.url, item.title, "pending",
                             "robots.txt could not be read; tried again next run"), False
        try:
            page = fetcher.get(item.url)
        except Blocked as err:
            return finish("blocked", str(err)), False
        except NotArticle as err:
            return finish("not_article", str(err)), False
        except RobotsUnavailable as err:                                                 # S006-3.2
            unavailable.add(site_of(item.url))
            return Processed(number, total, item.url, item.title, "pending", str(err)), False
        except Exception as err:
            return finish("failed", f"download: {describe(err)}", failed=True), False
        found = page_text(page.body, page.final_url)
        main = found.text or ""
        page_title, page_outlet, page_date = found.title, found.site_name, found.date
    main, removed = remove_link_lines(main)                                               # S011-1.2
    if len(main.strip()) < MIN_TEXT:                                                      # S006-4.2
        return finish("no_text", f"only {len(main.strip())} characters of main text" if main.strip()
                      else "no main text found"), False

    title = item.title or page_title
    text = article_text(title, main)                                                      # S006-4.3
    language = detect(text)                                                               # S006-6.1
    if (word := hazard_word(text, keywords)) is None:                                     # S006-5.1
        return finish("irrelevant", "no hazard word", language=language), False

    meta = ArticleMeta(url=item.url, title=title, outlet=item.outlet or page_outlet,     # S006-4.4
                       published_on=usable_date(item.published_on, now.date()) or usable_date(page_date, now.date()),
                       language=language)
    try:
        result = ingest(text, meta)                                                       # S006-7.1
    except Exception as err:
        return finish("failed", describe(err), language=language, failed=True), True
    if result.duplicate:
        return finish("duplicate", f"same text as article #{result.article_id}", language=language,
                      article_id=result.article_id, result=result), False
    return finish("ingested", f"hazard word: {word}", language=language, article_id=result.article_id,
                  result=result), False


# ---------------------------------------------------------------- dtrack sources ----

@dataclass(frozen=True)
class SourceState:
    """What `dtrack sources` prints for one source (S006-1.3): read from the database, no request."""

    source: Source
    statuses: Counter[str]
    last_ok: SourceRun | None              # its last successful listing
    last: SourceRun | None                 # its last listing, whatever happened


def source_states(sessions: sessionmaker[Session], sources: Sequence[Source]) -> list[SourceState]:
    names = [s.name for s in sources]
    with sessions() as session:
        counts: dict[str, Counter[str]] = {n: Counter() for n in names}
        for name, status, count in session.execute(
                select(FeedItemRow.source, FeedItemRow.status, func.count())
                .where(FeedItemRow.source.in_(names)).group_by(FeedItemRow.source, FeedItemRow.status)):
            counts[name][status] = count
        states = []
        for source in sources:
            runs = select(SourceRun).where(SourceRun.source == source.name).order_by(SourceRun.listed_at.desc(),
                                                                                    SourceRun.id.desc()).limit(1)
            states.append(SourceState(source, counts[source.name],
                                      session.scalars(runs.where(SourceRun.status == "ok")).first(),
                                      session.scalars(runs).first()))
        return states
