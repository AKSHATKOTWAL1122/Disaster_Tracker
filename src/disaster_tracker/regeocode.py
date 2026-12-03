"""Geocode again the reports whose geocoding failed (spec 002, R6; design §5).

Only reports with geocode_status = 'error' are retried. A `not_found` report would get
the same answer from the same queries; `dtrack locate` (spec 004) places those from the gazetteer.
A fixed report is located as at ingest (S004-7.4). No LLM call is made.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.geocode import GeocodeOutcome, SearchFn, geocode_event
from disaster_tracker.locate import Located, Locator, apply_located
from disaster_tracker.models import Report


@dataclass(frozen=True)
class RegeocodeOutcome:
    report_id: int
    where: str                     # the place names, for the printed line
    outcome: GeocodeOutcome


def failed_report_ids(sessions: sessionmaker[Session]) -> list[int]:
    with sessions() as session:
        return list(session.scalars(select(Report.id).where(Report.geocode_status == "error").order_by(Report.id)))


def regeocode_failed(sessions: sessionmaker[Session], search: SearchFn,
                     locator: Locator | None = None) -> list[RegeocodeOutcome]:
    """Retry every report with status `error`, each saved in its own transaction (S002-6.1–6.3)."""
    locator = locator or Locator()
    results = []
    for report_id in failed_report_ids(sessions):
        with sessions() as session:                 # read, then let go: geocoding takes seconds
            report = session.get_one(Report, report_id)
            session.expunge(report)
        outcome = geocode_event(report, search)     # never raises; outside any transaction, as at ingest
        located = locator.locate(report, outcome)   # a no-op for an error: no fallback (S004-5.3)
        _save(sessions, report_id, located)
        where = ", ".join(p for p in [report.landmark, report.place, report.district, report.state] if p)
        results.append(RegeocodeOutcome(report_id, where or report.country, located.geocode))
    return results


def _save(sessions: sessionmaker[Session], report_id: int, located: Located) -> None:
    with sessions.begin() as session:
        report = session.get_one(Report, report_id)
        if located.geocode.status == "error":
            report.geocode_error = located.geocode.error
            return
        # Only fill an empty event location. Once spec 005 merges reports, an event's location
        # is chosen from all of them, and one repaired report must not overwrite it (design §5).
        apply_located(session, report, located, event_location="fill")
