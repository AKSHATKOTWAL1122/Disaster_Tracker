"""Geocode again the reports whose geocoding failed (spec 002, R6; design §5).

Only reports with geocode_status = 'error' are retried. A `not_found` report would get
the same answer from the same queries; better place matching is spec 004's job.
No LLM call is made.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.geocode import GeocodeOutcome, SearchFn, geocode_event
from disaster_tracker.models import Event, Report
from disaster_tracker.pipeline import location_for


@dataclass(frozen=True)
class RegeocodeOutcome:
    report_id: int
    where: str                     # the place names, for the printed line
    outcome: GeocodeOutcome


def failed_report_ids(sessions: sessionmaker[Session]) -> list[int]:
    with sessions() as session:
        return list(session.scalars(select(Report.id).where(Report.geocode_status == "error").order_by(Report.id)))


def regeocode_failed(sessions: sessionmaker[Session], search: SearchFn) -> list[RegeocodeOutcome]:
    """Retry every report with status `error`, each saved in its own transaction (S002-6.1–6.3)."""
    results = []
    for report_id in failed_report_ids(sessions):
        with sessions() as session:                 # read, then let go: geocoding takes seconds
            report = session.get_one(Report, report_id)
            session.expunge(report)
        outcome = geocode_event(report, search)     # never raises; outside any transaction, as at ingest
        _save(sessions, report_id, outcome)
        where = ", ".join(p for p in [report.landmark, report.place, report.district, report.state] if p)
        results.append(RegeocodeOutcome(report_id, where or report.country, outcome))
    return results


def _save(sessions: sessionmaker[Session], report_id: int, outcome: GeocodeOutcome) -> None:
    with sessions.begin() as session:
        report = session.get_one(Report, report_id)
        report.geocode_status = outcome.status
        report.geocode_error = outcome.error
        if outcome.match is None:
            return
        location = location_for(session, outcome.match)
        report.location = location
        report.geocode_precision = outcome.match.precision
        report.geocode_query = outcome.match.query
        # Only fill an empty event location. Once spec 005 merges reports, an event's location
        # is chosen from all of them, and one repaired report must not overwrite it (design §5).
        event = session.get_one(Event, report.event_id)
        if event.location_id is None:
            event.location = location
