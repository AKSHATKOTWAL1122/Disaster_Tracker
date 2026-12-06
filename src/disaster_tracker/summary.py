"""Summaries of a day or a week (spec 008, R1, R5.1; design §3, §6).

    build_summary(sessions, period)   the events of a period, as they stood at its last day
    to_markdown(summary)              the text `dtrack summary` prints and writes, and the dashboard shows
    figure_totals(rows)               sums that never count a missing figure as 0 (S008-1.5)
    md(text), safe_url(url)           text and links from articles and the LLM, safe in Markdown (S008-5.1)

Read only: no LLM, no network. Every figure names the article it came from (rule 1), and a figure no report
stated is "not reported", never 0 (rule 2).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import quote, urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from disaster_tracker.checks import FIGURES
from disaster_tracker.export import AreaNames
from disaster_tracker.hazards import HAZARDS
from disaster_tracker.merge import CONFIDENCE_ORDER, REJECTED, date_range, main_hazard, point_report, reported_on
from disaster_tracker.models import Article, Event, Report, SourceRun, utcnow

DAY, WEEK = "day", "week"
NEW, UPDATE = "new", "update"
PENDING = "pending"
FAILED = "failed"
NOT_REPORTED = "not reported"
FIGURE_LABELS = {"deaths": "Deaths", "displaced": "Displaced", "shelters_damaged": "Shelters damaged"}


# ------------------------------------------------------------------ text as written (R5.1) ----

# Characters Markdown, GitHub or Streamlit read inline: code, emphasis, links and images, HTML, table cells,
# math ($), strikethrough (~), Streamlit's :colour[...] and :emoji:, e-mail links (@), entities (&).
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>!|$~:@&])")
_WWW = re.compile(r"(?i)\b(www)\.")           # GitHub and Streamlit make www.… a link
# Characters kept as they are in a link: the URL syntax. Everything else (space, < > " ` \ { } | ^, non-ASCII)
# is percent-encoded, so a URL can't end a Markdown link or an HTML attribute early.
_URL_SAFE = ";/?:@&=+$,-_.!~*'()#%[]"


def md(text: object) -> str:
    """Text from an article, a feed or the LLM, to put inside a line of Markdown (S008-5.1).

    One line (it can't start a heading, a list item or a table row), with a backslash before every character
    Markdown reads inline. CommonMark shows an escaped punctuation character as itself, so it reads as written.
    """
    one_line = " ".join(str(text).split())
    return _WWW.sub(r"\1\\.", _MARKDOWN_SPECIAL.sub(r"\\\1", one_line))


def safe_url(url: str | None) -> str | None:
    """An http or https URL, percent-encoded where it could break a link; None for any other (S008-5.1, 5.2)."""
    if not url or not url.strip():
        return None
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    return quote(url, safe=_URL_SAFE)


def md_link(text: str, url: str | None) -> str:
    """`[text](<url>)` if the URL is http(s), else the text alone. `text` must already be Markdown."""
    link = safe_url(url)
    return f"[{text}](<{link}>)" if link else text


# ----------------------------------------------------------------------------- the period ----

def long_date(day: date, weekday: bool = False) -> str:
    """5 December 2026, or Saturday 5 December 2026."""
    text = f"{day.day} {day:%B %Y}"
    return f"{day:%A} {text}" if weekday else text


@dataclass(frozen=True)
class Period:
    kind: str                       # day / week
    first: date
    last: date

    @classmethod
    def of(cls, kind: str, last: date) -> Period:
        """A day, or the seven days ending on `last` (S008-1.1)."""
        if kind not in (DAY, WEEK):
            raise ValueError(f"a summary is of a {DAY} or a {WEEK}, not {kind!r}")
        return cls(kind, last - timedelta(days=6) if kind == WEEK else last, last)

    def __contains__(self, day: date) -> bool:
        return self.first <= day <= self.last

    @property
    def title(self) -> str:
        if self.kind == DAY:
            return f"Disaster summary: {long_date(self.last, weekday=True)}"
        if self.first.year == self.last.year:
            return f"Weekly disaster summary: {self.first.day} {self.first:%B} to {long_date(self.last)}"
        return f"Weekly disaster summary: {long_date(self.first)} to {long_date(self.last)}"

    @property
    def file_name(self) -> str:
        """day-2026-12-05.md, week-2026-12-05.md: named by the last day (S008-1.7)."""
        return f"{self.kind}-{self.last.isoformat()}.md"

    def utc_range(self) -> tuple[datetime, datetime]:
        """The period's days in UTC, for timestamps: [first 00:00, the day after last 00:00)."""
        return (datetime.combine(self.first, time(), UTC),
                datetime.combine(self.last + timedelta(days=1), time(), UTC))


# ---------------------------------------------------------------------------- the summary ----

@dataclass(frozen=True)
class Source:
    """The article a figure or a report comes from (rule 1)."""

    article_id: int
    outlet: str | None
    url: str | None
    reported_on: date
    estimated: bool                 # the article has no publication date: the event's date, or the day it was saved


@dataclass(frozen=True)
class Figure:
    latest: int | None              # None: no report stated it
    highest: int | None
    source: Source | None           # the article of the latest


@dataclass(frozen=True)
class EventSummary:
    event_id: int
    status: str                     # new / update
    hazard: str                     # our code
    where: str
    state: str                      # the group it is counted in (S008-1.5)
    first_date: str | None
    last_date: str | None
    mapped: bool                    # has a point
    reports_in_period: int
    reports_known: int              # not rejected, dated up to the period's last day
    confidence: str | None
    needs_review: bool
    figures: dict[str, Figure]
    text: str                       # the summary of its latest report
    articles: tuple[Source, ...]    # the articles of its reports in the period


@dataclass(frozen=True)
class Group:
    label: str
    events: int
    new: int
    totals: dict[str, tuple[int, int]]      # figure: (sum of stated figures, events that stated one)


@dataclass(frozen=True)
class ToReview:
    report_id: int
    event_id: int
    hazard: str
    where: str


@dataclass(frozen=True)
class FailedListing:
    source: str
    times: int
    last_error: str | None


@dataclass(frozen=True)
class Summary:
    period: Period
    made_at: datetime
    events: tuple[EventSummary, ...]
    by_hazard: tuple[Group, ...]
    by_state: tuple[Group, ...]
    to_review: tuple[ToReview, ...]
    articles_saved: int
    failed_listings: tuple[FailedListing, ...]


def figure_totals(rows: Iterable[Mapping[str, int | None]]) -> dict[str, tuple[int, int]]:
    """Per figure: (the sum of the stated values, how many rows stated one). None is skipped, never 0 (S008-1.5)."""
    rows = list(rows)
    totals = {}
    for name in FIGURES:
        stated = [row[name] for row in rows if row.get(name) is not None]
        totals[name] = (sum(stated), len(stated))  # type: ignore[arg-type]
    return totals


def total_text(total: tuple[int, int], events: int) -> str:
    """"6 (1 of 3 events)", or "not reported" when no event stated it."""
    value, stated = total
    if not stated:
        return NOT_REPORTED
    return f"{value:,} ({stated} of {plural(events, 'event')})"


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def state_label(name: str | None, country: str | None) -> str:
    """A state with its country, so Punjab in India and in Pakistan stay apart."""
    if name:
        return f"{name}, {country}" if country else name
    return f"{country} (state not known)" if country else "State not known"


def where_of(row: Report | Event) -> str:
    return ", ".join(p for p in (row.landmark, row.place, row.district, row.state, row.country) if p)


def _source(report: Report) -> Source:
    article = report.article
    return Source(article.id, article.outlet, article.url, reported_on(report), article.published_on is None)


def _figure(known: Sequence[Report], name: str) -> Figure:
    """The latest stated (reported date, then report ID: as merge.refresh) and the highest (S008-1.4)."""
    stated = [r for r in known if getattr(r, name) is not None]
    if not stated:
        return Figure(None, None, None)
    return Figure(getattr(stated[-1], name), max(getattr(r, name) for r in stated), _source(stated[-1]))


def _event_summary(event_id: int, known: list[Report], this: list[Report], period: Period,
                   names: AreaNames) -> EventSummary:
    """The event as its reports dated up to the period's last day give it. `known` is in reported-date order."""
    by_id = sorted(known, key=lambda r: r.id)          # the order merge.refresh takes place, dates and hazard in
    point = point_report(by_id)
    place = point or by_id[0]
    first_date, last_date = date_range(by_id)
    levels = [r.confidence for r in known if r.confidence in CONFIDENCE_ORDER]
    gazetteer_state = names.get(place.admin_source, 1, place.admin1_code)
    return EventSummary(
        event_id=event_id,
        status=NEW if reported_on(known[0]) in period else UPDATE,                  # S008-1.3
        hazard=main_hazard(by_id),
        where=where_of(place),
        state=state_label(gazetteer_state or place.state, place.country),
        first_date=first_date,
        last_date=last_date,
        mapped=point is not None,
        reports_in_period=len(this),
        reports_known=len(known),
        confidence=min(levels, key=CONFIDENCE_ORDER.__getitem__) if levels else None,
        needs_review=any(r.review_status == PENDING for r in known),
        figures={name: _figure(known, name) for name in FIGURES},
        text=known[-1].summary,
        articles=tuple({r.article_id: _source(r) for r in this}.values()),
    )


def _severity(e: EventSummary) -> tuple:
    """Deaths, then displaced, highest first, stated before not reported; then the event ID (S008-1.3)."""
    deaths, displaced = e.figures["deaths"].latest, e.figures["displaced"].latest
    return deaths is None, -(deaths or 0), displaced is None, -(displaced or 0), e.event_id


def _groups(events: Sequence[EventSummary], key: Callable[[EventSummary], str]) -> tuple[Group, ...]:
    members: dict[str, list[EventSummary]] = defaultdict(list)
    for e in events:
        members[key(e)].append(e)
    groups = [Group(label, len(es), sum(e.status == NEW for e in es),
                    figure_totals({n: e.figures[n].latest for n in FIGURES} for e in es))
              for label, es in members.items()]
    return tuple(sorted(groups, key=lambda g: (-g.events, g.label)))


def build_summary(sessions: sessionmaker[Session], period: Period, made_at: datetime | None = None) -> Summary:
    """The events with a report dated in the period, as they stood at its last day (S008-1.2–1.6). Reads only."""
    with sessions() as session:
        names = AreaNames(session)
        # last_reported_on is the latest reported date of an event's counted reports, so an event with a counted
        # report in the period has one on or after its first day. NULL: saved before spec 005, not merged since.
        events = session.scalars(
            select(Event)
            .where(or_(Event.last_reported_on.is_(None), Event.last_reported_on >= period.first))
            .options(selectinload(Event.reports).joinedload(Report.article))
            .options(selectinload(Event.reports).joinedload(Report.location))
            .order_by(Event.id)).all()
        listed: list[EventSummary] = []
        review: list[ToReview] = []
        for event in events:
            reports = sorted(event.reports, key=lambda r: (reported_on(r), r.id))
            if all(r.review_status == REJECTED for r in reports):                    # S003-6.5
                continue
            known = [r for r in reports if r.review_status != REJECTED and reported_on(r) <= period.last]
            this = [r for r in known if reported_on(r) in period]
            review += [ToReview(r.id, event.id, r.hazard_code, where_of(r)) for r in this
                       if r.review_status == PENDING]
            if this and any(r.is_current for r in known):                            # S008-1.2
                listed.append(_event_summary(event.id, known, this, period, names))

        start, end = period.utc_range()
        saved = session.scalar(select(func.count()).select_from(Article)
                               .where(Article.ingested_at >= start, Article.ingested_at < end)) or 0
        failures: dict[str, list[SourceRun]] = defaultdict(list)
        for run in session.scalars(select(SourceRun)
                                   .where(SourceRun.status == FAILED, SourceRun.listed_at >= start,
                                          SourceRun.listed_at < end)
                                   .order_by(SourceRun.listed_at, SourceRun.id)):
            failures[run.source].append(run)

    listed.sort(key=_severity)
    return Summary(
        period=period,
        made_at=made_at or utcnow(),
        events=tuple(listed),
        by_hazard=_groups(listed, lambda e: HAZARDS[e.hazard].label if e.hazard in HAZARDS else e.hazard),
        by_state=_groups(listed, lambda e: e.state),
        to_review=tuple(sorted(review, key=lambda r: r.report_id)),
        articles_saved=saved,
        failed_listings=tuple(FailedListing(source, len(runs), runs[-1].error)
                              for source, runs in sorted(failures.items())),
    )


# ------------------------------------------------------------------------------- Markdown ----

def hazard_label(code: str) -> str:
    return HAZARDS[code].label if code in HAZARDS else code


def source_text(source: Source) -> str:
    """The Assam Tribune, [article #12](<https://…>), 5 July 2025"""
    name = source.outlet or (urlsplit(source.url).netloc if safe_url(source.url) else None)
    when = long_date(source.reported_on) + (" (no publication date)" if source.estimated else "")
    link = md_link(f"article #{source.article_id}", source.url)
    return ", ".join(part for part in (md(name) if name else None, link, when) if part)


def figure_line(name: str, figure: Figure) -> str:
    label = FIGURE_LABELS[name]
    if figure.latest is None or figure.source is None:
        return f"- {label}: {NOT_REPORTED}"
    highest = f" (highest {figure.highest:,})" if figure.highest is not None and figure.highest != figure.latest else ""
    return f"- {label}: **{figure.latest:,}**{highest}, from {source_text(figure.source)}"


def _dates(e: EventSummary) -> str:
    if e.first_date and e.last_date and e.first_date != e.last_date:
        return f"{md(e.first_date)} to {md(e.last_date)}"
    return md(e.first_date) if e.first_date else "no date"


def _event_lines(number: int, e: EventSummary) -> list[str]:
    status = "new" if e.status == NEW else "update"
    facts = [f"Dates: {_dates(e)}",
             f"{plural(e.reports_known, 'report')}, {e.reports_in_period} in this period",
             f"confidence {e.confidence or 'not checked'}"]
    if e.needs_review:
        facts.append("a report waits for review")
    lines = [f"### {number}. {hazard_label(e.hazard)} in {md(e.where)}: {status} (event #{e.event_id})", "",
             "- " + " · ".join(facts)]
    if not e.mapped:
        lines.append("- Not on the map: its place wasn't found.")
    lines += [figure_line(name, e.figures[name]) for name in FIGURES]
    lines.append(f"- Summary: {md(e.text)}")
    lines.append("- Articles in this period: " + "; ".join(source_text(s) for s in e.articles))
    return lines


def _table(heading: str, groups: Sequence[Group]) -> list[str]:
    head = [heading, "Events", "New", *(FIGURE_LABELS[n] for n in FIGURES)]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for g in groups:
        cells = [md(g.label), str(g.events), str(g.new), *(total_text(g.totals[n], g.events) for n in FIGURES)]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def to_markdown(summary: Summary) -> str:
    """The summary as Markdown (S008-1.7): overview, events, what waits for review, collection."""
    period, events = summary.period, summary.events
    span = "that day" if period.kind == DAY else "in these seven days"
    lines = [f"# {period.title}", "",
             f"Made by dtrack on {summary.made_at:%Y-%m-%d %H:%M} UTC. An event is listed when one of its reports is "
             f"dated {span}: by its article's publication date, else by the event's own date, else by the day it was "
             f"saved. Figures are the latest the articles stated up to {long_date(period.last)}, each with its "
             f"article; \"{NOT_REPORTED}\" is not zero.",
             "", "## Overview", ""]
    if not events:
        lines.append("No event was reported in this period.")
    else:
        new = sum(e.status == NEW for e in events)
        overview = f"{plural(len(events), 'event')}: {new} new, {len(events) - new} updated."
        if unmapped := sum(not e.mapped for e in events):
            overview += f" {unmapped} not on the map: the place wasn't found."
        lines += [overview, "", *_table("Hazard", summary.by_hazard), "", *_table("State", summary.by_state),
                  "", "## Events"]
        for number, e in enumerate(events, 1):
            lines += ["", *_event_lines(number, e)]

    lines += ["", "## To review", ""]
    if summary.to_review:
        waits = "waits" if len(summary.to_review) == 1 else "wait"
        lines.append(f"{plural(len(summary.to_review), 'report')} of this period {waits} for a person; "
                     f"see them with `dtrack review`:")
        lines.append("")
        lines += [f"- report #{r.report_id} (event #{r.event_id}, {hazard_label(r.hazard)}, {md(r.where)})"
                  for r in summary.to_review]
    else:
        lines.append("No report of this period waits for review.")

    lines += ["", "## Collection", "",
              f"{plural(summary.articles_saved, 'article')} saved in this period (by the day they were saved, UTC)."]
    if summary.failed_listings:
        lines += ["", "Sources whose listing failed:", ""]
        lines += [f"- {md(f.source)}: {plural(f.times, 'time')}, last: {md(f.last_error or 'no message')}"
                  for f in summary.failed_listings]
    else:
        lines.append("No source listing failed.")
    return "\n".join(lines) + "\n"
