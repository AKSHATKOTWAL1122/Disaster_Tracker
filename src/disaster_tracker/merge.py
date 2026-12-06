"""Merge reports into events (spec 005; design §3–§8).

    link(a, b, rules)                  are two reports of one event? (R2)
    place_report(session, report, rules)   at save: join the best event, or start one (R1)
    refresh(event)                     the event's values from its reports (R3)
    merge_all(session, rules)          `dtrack merge`: every report again, in saved order (R4)
    split(...) / join(...)             a person's corrections (R5)
    event_view(...) / merged_events()  for `dtrack events` (R6)

A report is one event as one article describes it. An event is every report of one real-world
disaster. Nothing here changes a report's own figures or names: it only chooses which event a
report belongs to, and computes the event's values from its reports (rule 1: every number keeps
its source, the report and its article).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from disaster_tracker.checks import FIGURES, parse_event_date
from disaster_tracker.config import DEFAULT_MERGE_DAYS, DEFAULT_MERGE_KM
from disaster_tracker.hazards import HAZARDS
from disaster_tracker.models import Event, Report, as_utc, utcnow

NEW, MERGED, MANUAL = "new", "merged", "manual"
ACCEPTED, REJECTED = "accepted", "rejected"
LINKABLE_PRECISION = ("local", "landmark", "district")             # not region (S005-2.3)
PRECISION_ORDER = {"local": 0, "landmark": 1, "district": 2, "region": 3}
LOCATION_DOUBT = ("outside_district", "outside_state")             # spec 004 location checks
CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}
EARTH_RADIUS_KM = 6371.0
PLACE_COLUMNS = ("landmark", "place", "district", "state", "country", "country_code",
                 "admin_source", "admin1_code", "admin2_code")


@dataclass(frozen=True)
class MergeRules:
    """How close two reports must be to be linked (S005-2.1, 2.4)."""

    km: float = DEFAULT_MERGE_KM
    days: int = DEFAULT_MERGE_DAYS


def family(hazard_code: str | None) -> str | None:
    """The hazard's EM-DAT disaster type: flood, flash flood and cloudburst are all Flood (design D1)."""
    h = HAZARDS.get(hazard_code or "")
    return h.emdat_type if h else None


FAMILY_CODES: dict[str, tuple[str, ...]] = defaultdict(tuple)
for _code, _hazard in HAZARDS.items():
    if _hazard.emdat_type:
        FAMILY_CODES[_hazard.emdat_type] += (_code,)


def full_date(value: str | None) -> date | None:
    """A YYYY-MM-DD date; None for a month, no date or a bad one (S005-2.3)."""
    parsed = parse_event_date(value) if value else None
    if parsed is None or parsed[2] is None:
        return None
    return date(*parsed)                                           # type: ignore[arg-type]


def km_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def location_doubted(report: Report) -> bool:
    """A point outside the district or state the article names, not accepted by a person (S005-2.2)."""
    return report.review_status != ACCEPTED and any(
        f.get("check") in LOCATION_DOUBT for f in report.flags or [])


# ------------------------------------------------------------------- the link rule ----

@dataclass(frozen=True)
class MergeItem:
    """What the link rule needs from one report (design §3)."""

    report_id: int | None
    article_id: int | None
    event_id: int | None
    family: str | None
    country: str | None
    day: date | None
    lat: float | None
    lon: float | None
    district: tuple[str, str] | None          # (gazetteer source, admin2_code)
    eligible: bool
    manual: bool = False
    district_name: str | None = None          # as the article names it, for the note


def item_of(report: Report) -> MergeItem:
    location = report.location
    article_id = report.article.id if report.article is not None else report.article_id
    day = full_date(report.event_date)
    country = (report.country_code or "").strip().lower() or None
    eligible = (report.review_status != REJECTED and not location_doubted(report) and day is not None
                and location is not None and report.geocode_precision in LINKABLE_PRECISION
                and family(report.hazard_code) is not None and country is not None)
    district = ((report.admin_source, report.admin2_code) if report.admin_source and report.admin2_code else None)
    return MergeItem(report.id, article_id, report.event_id, family(report.hazard_code), country, day,
                     location.lat if location else None, location.lon if location else None, district,
                     eligible, report.merge_status == MANUAL, report.district)


@dataclass(frozen=True)
class Link:
    other: MergeItem
    km: float
    days: int
    same_district: bool                         # linked by district, not by distance

    def note(self) -> str:
        """For `merge_note`, e.g. '3.2 km from report #7 (article #2), 1 day apart' (S005-1.3)."""
        days = f"{self.days} day{'' if self.days == 1 else 's'} apart"
        whom = f"report #{self.other.report_id} (article #{self.other.article_id})"
        if self.same_district and self.other.district:
            code = self.other.district[1]
            name = f"{self.other.district_name} ({code})" if self.other.district_name else code
            return f"same district {name} as {whom}, {self.km:.1f} km apart, {days}"
        return f"{self.km:.1f} km from {whom}, {days}"


def link(a: MergeItem, b: MergeItem, rules: MergeRules) -> Link | None:
    """S005-2.1: the link from a to b, or None. Both must be eligible (S005-2.2, 2.3)."""
    if not (a.eligible and b.eligible) or a.article_id == b.article_id:
        return None
    if a.family != b.family or a.country != b.country:
        return None
    assert a.day and b.day and a.lat is not None and a.lon is not None and b.lat is not None and b.lon is not None
    days = abs((a.day - b.day).days)
    if days > rules.days:
        return None
    km = km_between(a.lat, a.lon, b.lat, b.lon)
    if km <= rules.km:
        return Link(b, km, days, False)
    if a.district is not None and a.district == b.district:
        return Link(b, km, days, True)
    return None


def _best_link(item: MergeItem, members: Iterable[MergeItem], rules: MergeRules) -> Link | None:
    links = [lk for m in members if (lk := link(item, m, rules)) is not None]
    return min(links, key=lambda lk: (lk.km, lk.days, lk.other.report_id or 0)) if links else None


# ---------------------------------------------------------------- at save (R1) ----

@dataclass(frozen=True)
class Placement:
    """Which event a saved report went to (S005-1.3, 6.3)."""

    status: Literal["new", "merged"]
    event_id: int
    reports: int                              # how many reports the event has now
    note: str | None = None


def _candidates(session: Session, item: MergeItem, rules: MergeRules) -> dict[int, list[MergeItem]]:
    """Linkable stored reports by event: same country and family, within the date window (design §4)."""
    if not item.eligible:
        return {}
    assert item.day is not None and item.family is not None
    lo = (item.day - timedelta(days=rules.days)).isoformat()
    hi = (item.day + timedelta(days=rules.days)).isoformat()
    rows = session.scalars(
        select(Report)
        .where(func.lower(Report.country_code) == item.country, Report.hazard_code.in_(FAMILY_CODES[item.family]),
               Report.location_id.is_not(None), Report.event_date >= lo, Report.event_date <= hi)
        .options(joinedload(Report.location))
        .order_by(Report.id)).all()
    same_article = set(session.scalars(select(Report.event_id).where(Report.article_id == item.article_id))) \
        if item.article_id is not None else set()
    by_event: dict[int, list[MergeItem]] = defaultdict(list)
    for row in rows:
        if row.event_id not in same_article:                       # S005-1.4
            by_event[row.event_id].append(item_of(row))
    return by_event


def choose_event(session: Session, item: MergeItem, rules: MergeRules) -> tuple[int, Link] | None:
    """S005-1.1, 1.2: the event with the nearest linked report, then fewest days, then the oldest."""
    best: tuple[tuple[float, int, int], int, Link] | None = None
    candidates = _candidates(session, item, rules)
    if not candidates:
        return None
    first_ids = dict(session.execute(select(Report.event_id, func.min(Report.id))
                                     .where(Report.event_id.in_(list(candidates))).group_by(Report.event_id)).all())
    for event_id, members in candidates.items():
        lk = _best_link(item, members, rules)
        if lk is None:
            continue
        key = (lk.km, lk.days, first_ids[event_id])
        if best is None or key < best[0]:
            best = (key, event_id, lk)
    return (best[1], best[2]) if best else None


def _new_event(report: Report) -> Event:
    """An empty event for a report; refresh() fills in its values."""
    return Event(hazard_code=report.hazard_code, country=report.country, is_current=report.is_current,
                 summary=report.summary)


def place_report(session: Session, report: Report, rules: MergeRules) -> Placement:
    """Put a report being saved into its event (S005-1.1–1.4). Flushes; refreshes the event."""
    with session.no_autoflush:                     # the report has no event yet, so it can't be flushed
        item = item_of(report)
        chosen = choose_event(session, item, rules)
        if chosen is not None:
            event = session.get_one(Event, chosen[0])
            report.merge_status, report.merge_note = MERGED, chosen[1].note()
        else:
            event = _new_event(report)
            session.add(event)
            report.merge_status, report.merge_note = NEW, None
        report.event = event
    session.add(report)
    session.flush()
    session.expire(event, ["reports"])
    refresh(event)
    return Placement(report.merge_status, event.id, len(event.reports), report.merge_note)  # type: ignore[arg-type]


# --------------------------------------------------------------- the values (R3) ----

def reported_on(report: Report) -> date:
    """The article's publication date; else the report's own full date; else the day it was saved (S005-3.1)."""
    article = report.article
    return article.published_on or full_date(report.event_date) or as_utc(article.ingested_at).date()


def counted(reports: Sequence[Report]) -> list[Report]:
    """The reports an event's values come from: not rejected; all of them if every one is (S005-3.1)."""
    return [r for r in reports if r.review_status != REJECTED] or list(reports)


def point_report(reports: Sequence[Report]) -> Report | None:
    """S005-3.3: a report with a point, unflagged first, best precision, earliest on a tie."""
    located = [r for r in reports if r.location is not None]
    if not located:
        return None
    return min(located, key=lambda r: (location_doubted(r), PRECISION_ORDER.get(r.geocode_precision or "", 9), r.id))


def date_range(reports: Sequence[Report]) -> tuple[str | None, str | None]:
    """Earliest and latest full date; months if there is no full date (S005-3.4)."""
    full = sorted(r.event_date for r in reports if full_date(r.event_date))
    if full:
        return full[0], full[-1]
    months = sorted(r.event_date for r in reports if r.event_date and parse_event_date(r.event_date))
    if months:
        return months[0], months[-1]
    first = reports[0].event_date
    return first, first


def main_hazard(reports: Sequence[Report]) -> str:
    """The hazard most of the reports give; on a tie, the one given first."""
    counts = Counter(r.hazard_code for r in reports)
    order = {code: i for i, code in reversed(list(enumerate(r.hazard_code for r in reports)))}
    return max(counts, key=lambda code: (counts[code], -order[code]))


def review_status(reports: Sequence[Report]) -> str | None:
    """For the map: pending if any counted report is, else accepted if any is (S005-6.4)."""
    statuses = {r.review_status for r in counted(reports)}
    return "pending" if "pending" in statuses else ACCEPTED if ACCEPTED in statuses else None


def refresh(event: Event) -> None:
    """Compute every value of an event from its reports (S005-3.1–3.6). One report: its own values."""
    reports = sorted(event.reports, key=lambda r: r.id)
    if not reports:
        return
    use = counted(reports)
    by_time = sorted(use, key=lambda r: (reported_on(r), r.id))
    latest = by_time[-1]

    for name in FIGURES:                                           # S005-3.2
        stated = [getattr(r, name) for r in by_time if getattr(r, name) is not None]
        setattr(event, name, stated[-1] if stated else None)
        setattr(event, f"{name}_max", max(stated) if stated else None)

    point = point_report(use)                                      # S005-3.3
    source = point or use[0]
    event.location = point.location if point else None
    for name in PLACE_COLUMNS:
        setattr(event, name, getattr(source, name))

    event.event_date, event.end_date = date_range(use)            # S005-3.4
    event.last_reported_on = reported_on(latest)
    event.hazard_code = main_hazard(use)
    event.is_current = any(r.is_current for r in use)
    event.summary = latest.summary
    levels = [r.confidence for r in use if r.confidence in CONFIDENCE_ORDER]
    event.confidence = min(levels, key=CONFIDENCE_ORDER.__getitem__) if levels else None    # S005-3.5


def refresh_events(session: Session, event_ids: Iterable[int]) -> None:
    """Refresh these events, deleting any left with no report."""
    session.flush()
    for event_id in sorted(set(event_ids)):
        event = session.get(Event, event_id)
        if event is None:
            continue
        session.expire(event, ["reports"])
        if not event.reports:
            session.delete(event)
        else:
            refresh(event)
    session.flush()


# ------------------------------------------------------------- `dtrack merge` (R4) ----

@dataclass
class _Group:
    members: list[MergeItem] = field(default_factory=list)
    articles: set[int | None] = field(default_factory=set)
    event_id: int | None = None                  # a manual group keeps its event
    notes: dict[int, str] = field(default_factory=dict)

    @property
    def first_id(self) -> int:
        return min(m.report_id or 0 for m in self.members)

    def add(self, item: MergeItem, note: str | None = None) -> None:
        self.members.append(item)
        self.articles.add(item.article_id)
        if note is not None and item.report_id is not None:
            self.notes[item.report_id] = note


@dataclass(frozen=True)
class EventChange:
    event_id: int
    before: tuple[int, ...]                      # report IDs before
    after: tuple[int, ...]                       # and after; () = the event was removed


@dataclass(frozen=True)
class MergeResult:
    reports: int
    events: int
    merged_events: int                           # events with more than one report
    changes: tuple[EventChange, ...]


def _window(day: date, days: int) -> list[date]:
    return [day + timedelta(days=d) for d in range(-days, days + 1)]


def group_reports(items: Sequence[MergeItem], rules: MergeRules) -> list[_Group]:
    """S005-4.1: reports by ID; manual ones stay in their events; the others as saving would place them."""
    groups: list[_Group] = []
    index: dict[tuple[str | None, str | None], dict[date, list[tuple[MergeItem, _Group]]]] = defaultdict(
        lambda: defaultdict(list))

    def remember(item: MergeItem, group: _Group) -> None:
        if item.eligible and item.day is not None:
            index[(item.country, item.family)][item.day].append((item, group))

    manual: dict[int, _Group] = {}
    for item in items:                                              # seed a person's decisions first
        if item.manual and item.event_id is not None:
            group = manual.setdefault(item.event_id, _Group(event_id=item.event_id))
            group.add(item)
            remember(item, group)
    groups.extend(manual.values())

    for item in sorted(items, key=lambda i: i.report_id or 0):
        if item.manual and item.event_id is not None:
            continue
        best: tuple[tuple[float, int, int, int], _Group, Link] | None = None
        if item.eligible and item.day is not None:
            for day in _window(item.day, rules.days):
                for other, group in index[(item.country, item.family)].get(day, []):
                    if item.article_id in group.articles:            # S005-1.4
                        continue
                    lk = link(item, other, rules)
                    if lk is None:
                        continue
                    # As at save (choose_event): nearest, fewest days, oldest event, then nearest report ID.
                    key = (lk.km, lk.days, group.first_id, other.report_id or 0)
                    if best is None or key < best[0]:
                        best = (key, group, lk)
        if best is not None:
            best[1].add(item, best[2].note())
            remember(item, best[1])
        else:
            group = _Group()
            group.add(item)
            groups.append(group)
            remember(item, group)
    return groups


def _assign_event_ids(groups: list[_Group]) -> None:
    """S005-4.2: each old event goes to the group holding most of its reports; manual groups keep theirs."""
    claimed = {g.event_id for g in groups if g.event_id is not None}
    pairs = []
    for index, group in enumerate(groups):
        if group.event_id is not None:
            continue
        counts = Counter(m.event_id for m in group.members if m.event_id is not None and m.event_id not in claimed)
        pairs += [(-count, group.first_id, event_id, index) for event_id, count in counts.items()]
    for _count, _first, event_id, index in sorted(pairs):
        if groups[index].event_id is None and event_id not in claimed:
            groups[index].event_id = event_id
            claimed.add(event_id)


def merge_all(session: Session, rules: MergeRules) -> MergeResult:
    """`dtrack merge`: every stored report placed again, in saved order, in the caller's transaction (R4)."""
    reports = {r.id: r for r in session.scalars(
        select(Report).order_by(Report.id).options(joinedload(Report.location), joinedload(Report.article)))}
    items = [item_of(r) for r in reports.values()]
    before: dict[int, list[int]] = defaultdict(list)
    for r in reports.values():
        before[r.event_id].append(r.id)

    groups = group_reports(items, rules)
    _assign_event_ids(groups)
    for group in groups:
        if group.event_id is None:
            event = _new_event(reports[group.first_id])
            session.add(event)
            session.flush()
            group.event_id = event.id

    for group in groups:
        for m in group.members:
            report = reports[m.report_id]                           # type: ignore[index]
            report.event_id = group.event_id                        # type: ignore[assignment]
            if m.manual:
                continue
            if m.report_id in group.notes:                          # joined through a link
                report.merge_status, report.merge_note = MERGED, group.notes[m.report_id]
            else:                                                   # started its group
                report.merge_status, report.merge_note = NEW, None
    session.flush()

    kept = {g.event_id for g in groups}
    for event in session.scalars(select(Event).where(Event.id.not_in(kept))):
        session.delete(event)
    session.flush()
    session.expire_all()
    events = session.scalars(select(Event).options(
        selectinload(Event.reports).joinedload(Report.article), selectinload(Event.reports).joinedload(Report.location),
    ).execution_options(populate_existing=True)).all()
    for event in events:
        refresh(event)
    session.flush()

    after = {g.event_id: sorted(m.report_id or 0 for m in g.members) for g in groups}
    changes = [EventChange(e, tuple(sorted(before.get(e, []))), tuple(after.get(e, [])))
               for e in sorted(set(before) | set(after)) if sorted(before.get(e, [])) != after.get(e, [])]
    return MergeResult(len(reports), len(groups), sum(1 for g in groups if len(g.members) > 1), tuple(changes))


# ------------------------------------------------------- a person's corrections (R5) ----

class UnknownIds(ValueError):
    """An ID given to split or join is not a report or not an event. Nothing was changed."""


def _freeze(session: Session, event_ids: Iterable[int], note: str) -> None:
    """S005-5.3: every report of these events becomes manual; a report already manual keeps its note."""
    for report in session.scalars(select(Report).where(Report.event_id.in_(list(event_ids)))):
        if report.merge_status != MANUAL:
            report.merge_status, report.merge_note = MANUAL, note


def _check(session: Session, report_ids: Sequence[int], event_id: int | None = None) -> dict[int, Report]:
    found = {r.id: r for r in session.scalars(select(Report).where(Report.id.in_(list(report_ids))))}
    problems = [f"no report with ID {', '.join(map(str, sorted(set(report_ids) - set(found))))}"] \
        if set(report_ids) - set(found) else []
    if event_id is not None and session.get(Event, event_id) is None:
        problems.insert(0, f"no event with ID {event_id}")
    if problems:
        raise UnknownIds("; ".join(problems) + ". Nothing was changed.")
    return found


def split(sessions: sessionmaker[Session], report_ids: Sequence[int],
          now: Callable[[], datetime] = utcnow) -> dict[int, int]:
    """S005-5.1, 5.3: each report into an event of its own (a new one unless it is alone). {report: event}."""
    day = now().date().isoformat()
    with sessions.begin() as session:
        reports = _check(session, report_ids)
        touched: set[int] = set()
        placed: dict[int, int] = {}
        for report_id in report_ids:
            report = reports[report_id]
            old = report.event_id
            touched.add(old)
            alone = session.scalar(select(func.count()).select_from(Report).where(Report.event_id == old)) == 1
            if not alone:
                event = _new_event(report)
                session.add(event)
                session.flush()
                report.event_id = event.id
                touched.add(event.id)
            report.merge_status = MANUAL
            report.merge_note = f"split from event #{old} by a person on {day}"
            session.flush()
            placed[report_id] = report.event_id
        _freeze(session, touched, f"event changed by a person on {day} (split)")
        refresh_events(session, touched)
    return placed


def join(sessions: sessionmaker[Session], event_id: int, report_ids: Sequence[int],
         now: Callable[[], datetime] = utcnow) -> None:
    """S005-5.2, 5.3: move the reports into the event, whatever the rules say."""
    day = now().date().isoformat()
    with sessions.begin() as session:
        reports = _check(session, report_ids, event_id)
        touched = {event_id}
        for report_id in report_ids:
            report = reports[report_id]
            if report.event_id != event_id:
                touched.add(report.event_id)
                report.merge_note = f"joined to event #{event_id} from event #{report.event_id} by a person on {day}"
                report.event_id = event_id
            else:
                report.merge_note = f"kept in event #{event_id} by a person on {day}"
            report.merge_status = MANUAL
        session.flush()
        _freeze(session, touched, f"event changed by a person on {day} (join)")
        refresh_events(session, touched)


# ------------------------------------------------------------------ seeing events (R6) ----

@dataclass(frozen=True)
class TimelineEntry:
    reported_on: date
    estimated: bool                        # no publication date: the event's date, or the day it was saved
    report_id: int
    article_id: int
    source: str | None                     # outlet, else URL
    figures: dict[str, int | None]
    merge_status: str | None
    merge_note: str | None
    review_status: str | None


@dataclass(frozen=True)
class EventView:
    event_id: int
    hazard: str
    where: str
    first_date: str | None
    last_date: str | None
    is_current: bool
    confidence: str | None
    figures: dict[str, tuple[int | None, int | None]]       # name: (latest, highest)
    last_reported_on: date | None
    timeline: tuple[TimelineEntry, ...]


def _where(event: Event) -> str:
    return ", ".join(p for p in (event.landmark, event.place, event.district, event.state, event.country) if p)


def _view(event: Event) -> EventView:
    reports = sorted(event.reports, key=lambda r: (reported_on(r), r.id))
    timeline = tuple(TimelineEntry(
        reported_on(r), r.article.published_on is None, r.id, r.article_id, r.article.outlet or r.article.url,
        {name: getattr(r, name) for name in FIGURES}, r.merge_status, r.merge_note, r.review_status)
        for r in reports)
    figures = {name: (getattr(event, name), getattr(event, f"{name}_max")) for name in FIGURES}
    return EventView(event.id, event.hazard_code, _where(event), event.event_date, event.end_date, event.is_current,
                     event.confidence, figures, event.last_reported_on, timeline)


def _events_query():
    return select(Event).options(selectinload(Event.reports).joinedload(Report.article))


def event_view(sessions: sessionmaker[Session], event_id: int) -> EventView | None:
    """S005-6.2: an event's values and its timeline, or None."""
    with sessions() as session:
        event = session.scalars(_events_query().where(Event.id == event_id)).first()
        return _view(event) if event is not None else None


def merged_events(sessions: sessionmaker[Session]) -> tuple[list[EventView], int]:
    """S005-6.1: (events with more than one report, number of events in all)."""
    with sessions() as session:
        multi = select(Report.event_id).group_by(Report.event_id).having(func.count() > 1)
        events = session.scalars(_events_query().where(Event.id.in_(multi)).order_by(Event.id)).all()
        total = session.scalar(select(func.count()).select_from(Event)) or 0
        return [_view(e) for e in events], total
