"""Re-extract stored articles after a prompt or model change (spec 003, R7; design §11).

    outdated(sessions, model)      articles whose answer came from another model asked for or prompt version
    reextract_article(...)         new answer (stored if there is one) -> replace the article's reports and events
    run_reextract(...)             every outdated article; stop after N failures in a row; Control+C

The old answers stay in llm_calls, and the article itself is unchanged, so nothing is lost: every
old figure can still be traced to its article and its raw reply.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import fingerprint
from disaster_tracker.checks import label
from disaster_tracker.extract import PROMPT_VERSION, Extractor
from disaster_tracker.geocode import SearchFn
from disaster_tracker.llm_calls import OK, same_date
from disaster_tracker.locate import Locator
from disaster_tracker.merge import MergeRules, refresh_events
from disaster_tracker.models import Article, LLMCall, Report, utcnow
from disaster_tracker.pipeline import ReportOutcome, locate_all, save_reports
from disaster_tracker.retry import describe
from disaster_tracker.schema import DisasterEvent
from disaster_tracker.scoring import event_side, pair

DEFAULT_STOP_AFTER = 3
COMPARED = ("event_type", "date", "deaths", "displaced", "shelters_damaged", "is_current_event")


@dataclass(frozen=True)
class Planned:
    article_id: int
    was: str              # what the stored answer came from, for the user
    stored: bool          # an answer for the configured model and prompt is already logged: no request


def _keys(session: Session, article: Article) -> set[tuple[str, str]] | None:
    """(model asked for, prompt version) of the answer(s) behind an article; None if unknown (design §11)."""
    if article.reports:
        calls = {c.id: c for c in session.scalars(
            select(LLMCall).where(LLMCall.id.in_([r.llm_call_id for r in article.reports if r.llm_call_id])))}
        keys = set()
        for r in article.reports:
            call = calls.get(r.llm_call_id) if r.llm_call_id else None
            # Spec 001 reports have no call; their recorded model is the one that answered.
            keys.add((call.requested_model, call.prompt_version) if call else (r.llm_model, r.prompt_version))
        return keys
    newest = session.scalars(
        select(LLMCall).where(LLMCall.article_fingerprint == article.fingerprint, LLMCall.status == OK)
        .order_by(LLMCall.id.desc()).limit(1)).first()
    return {(newest.requested_model, newest.prompt_version)} if newest else None


def _has_stored_answer(session: Session, article: Article, model: str) -> bool:
    return session.scalar(
        select(LLMCall.id).where(LLMCall.article_fingerprint == fingerprint(article.text),
                                 same_date(article.published_on), LLMCall.requested_model == model,
                                 LLMCall.prompt_version == PROMPT_VERSION, LLMCall.status == OK).limit(1)
    ) is not None


def outdated(sessions: sessionmaker[Session], model: str) -> tuple[list[Planned], int]:
    """(articles to re-extract, number already up to date) for the configured model and prompt (S003-7.1)."""
    planned, up_to_date = [], 0
    with sessions() as session:
        for article in session.scalars(select(Article).order_by(Article.id)):
            keys = _keys(session, article)
            if keys == {(model, PROMPT_VERSION)}:
                up_to_date += 1
                continue
            was = ("no record of the model or prompt" if keys is None
                   else "; ".join(f"{m}, prompt {p}" for m, p in sorted(keys)))
            planned.append(Planned(article.id, was, _has_stored_answer(session, article, model)))
    return planned, up_to_date


def report_as_event(r: Report) -> DisasterEvent:
    """A stored report in the LLM's shape, so old and new answers can be compared."""
    return DisasterEvent(
        event_type=r.hazard_code, landmark=r.landmark, place=r.place, search_names=list(r.search_names or []),
        district=r.district, state=r.state, country=r.country, country_code=r.country_code, date=r.event_date,
        deaths=r.deaths, displaced=r.displaced, shelters_damaged=r.shelters_damaged,
        is_current_event=r.is_current, summary=r.summary,
    )


def changes(old: list[DisasterEvent], new: list[DisasterEvent]) -> list[str]:
    """What a re-extraction changed: figures old → new for events at the same place, added, removed (S003-7.4)."""
    pairs = pair([event_side(e) for e in old], [event_side(e) for e in new])
    lines = []
    for i, j in pairs:
        diffs = [f"{f} {getattr(old[i], f)} → {getattr(new[j], f)}"
                 for f in COMPARED if getattr(old[i], f) != getattr(new[j], f)]
        if diffs:
            lines.append(f"{label(new[j])}: " + ", ".join(diffs))
    paired_old, paired_new = {i for i, _ in pairs}, {j for _, j in pairs}
    lines += [f"removed: {e.event_type} at {label(e)}" for i, e in enumerate(old) if i not in paired_old]
    lines += [f"added: {e.event_type} at {label(e)}" for j, e in enumerate(new) if j not in paired_new]
    return lines


@dataclass(frozen=True)
class Reextracted:
    article_id: int
    cached: bool
    outcomes: tuple[ReportOutcome, ...]
    changes: tuple[str, ...]
    warnings: tuple[str, ...]


def reextract_article(sessions: sessionmaker[Session], article_id: int, *, extractor: Extractor, search: SearchFn,
                      now: Callable[[], datetime] = utcnow, locator: Locator | None = None,
                      rules: MergeRules | None = None) -> Reextracted:
    """Replace one article's reports with ones from a new answer, in one transaction (S005-4.6).

    Events that still hold other articles' reports are kept and computed again; the new reports are
    merged as at ingest.
    """
    with sessions() as session:
        article = session.get_one(Article, article_id)
        text, published_on = article.text, article.published_on
        old = [report_as_event(r) for r in article.reports]

    # A stored answer if there is one (S003-7.2); the article's publication date goes with it (S010-5.1).
    extraction = extractor.extract(text, published_on=published_on)
    located = locate_all(extraction.events, search, locator)      # outside the transaction, as at ingest (S004-7.4)

    with sessions.begin() as session:
        article = session.get_one(Article, article_id)
        reports = list(article.reports)
        events = {r.event_id for r in reports}
        for r in reports:
            session.delete(r)
        session.flush()
        refresh_events(session, events)                           # emptied: deleted; shared: recomputed
        session.expire(article, ["reports"])
        outcomes = save_reports(session, article, extraction, located, now(), rules)
    return Reextracted(article_id, extraction.cached, outcomes, tuple(changes(old, [o.event for o in outcomes])),
                       extraction.warnings + tuple(w for loc in located for w in loc.warnings))


@dataclass
class ReextractSummary:
    total: int = 0
    done: int = 0
    failed: int = 0
    not_attempted: int = 0
    stopped: bool = False
    interrupted: bool = False
    warnings: list[str] = field(default_factory=list)


def run_reextract(planned: list[Planned], reextract_one: Callable[[int], Reextracted], *,
                  stop_after: int = DEFAULT_STOP_AFTER,
                  on_done: Callable[[int, Reextracted], None] = lambda _n, _r: None,
                  on_failed: Callable[[int, Planned, str], None] = lambda _n, _p, _e: None,
                  on_warning: Callable[[str], None] = lambda _w: None) -> ReextractSummary:
    """Every planned article in turn. A failure leaves that article unchanged and goes on (S003-7.3, 7.4)."""
    summary = ReextractSummary(total=len(planned))
    in_a_row = 0
    for number, item in enumerate(planned, start=1):
        if in_a_row >= stop_after:
            summary.stopped = True
            summary.not_attempted = len(planned) - number + 1
            break
        try:
            result = reextract_one(item.article_id)
        except KeyboardInterrupt:
            summary.interrupted = True
            summary.not_attempted = len(planned) - number + 1
            break
        except Exception as err:
            summary.failed += 1
            in_a_row += 1
            on_failed(number, item, describe(err))
            continue
        in_a_row = 0
        summary.done += 1
        for warning in result.warnings:
            if warning not in summary.warnings:
                summary.warnings.append(warning)
                on_warning(warning)
        on_done(number, result)
    return summary
