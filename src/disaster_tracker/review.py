"""The review queue: doubtful reports for a person to accept or reject (spec 003, R6; design §6).

A report is `pending` when its checks gave less than high confidence or found a large figure.
Accepting keeps it on the map; rejecting keeps it in the database and takes it off the map.
Nothing here edits a figure: a hand correction needs an audit trail (design D10).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from disaster_tracker.checks import numbers_in
from disaster_tracker.merge import refresh_events
from disaster_tracker.models import Report, utcnow
from disaster_tracker.scoring import name_key

PENDING, ACCEPTED, REJECTED = "pending", "accepted", "rejected"
MAX_SENTENCES = 2


class UnknownReports(ValueError):
    """Some IDs given to accept or reject are not reports. Nothing was changed."""

    def __init__(self, ids: list[int]):
        super().__init__(f"no report with ID {', '.join(map(str, ids))}. Nothing was changed.")
        self.ids = ids


@dataclass(frozen=True)
class QueueItem:
    report_id: int
    article_id: int
    url: str | None
    hazard: str
    where: str
    date: str | None
    figures: dict[str, int | None]
    confidence: str | None
    messages: tuple[str, ...]
    sentences: tuple[str, ...]          # the article's sentences that name the place


# A sentence ends at . ! ? and at the danda, which Hindi, Bengali and Assamese use (S006-6.4).
_SENTENCE_END = re.compile(r"(?<=[.!?\u0964\u0965])\s+")


def sentences_naming(text: str, names: list[str | None], figures: list[int | None] | None = None) -> tuple[str, ...]:
    """Up to MAX_SENTENCES sentences of `text` that contain one of `names` (whole words, any case).

    If none does, the sentences that state one of `figures`. The LLM gives place names in Latin script,
    so a Hindi or Hebrew article never contains them (spec 006 design §9), but its figures it does.
    """
    keys = [name_key(n) for n in names if n and name_key(n)]
    sentences = _SENTENCE_END.split(" ".join(text.split()))
    found = [s for s in sentences if any(f" {k} " in f" {name_key(s)} " for k in keys)]
    if not found and (wanted := {f for f in figures or [] if f}):
        found = [s for s in sentences if wanted & numbers_in(s)]
    return tuple(found[:MAX_SENTENCES])


def pending_reports(sessions: sessionmaker[Session]) -> list[QueueItem]:
    """The queue, oldest first (S003-6.3)."""
    with sessions() as session:
        reports = session.scalars(
            select(Report).where(Report.review_status == PENDING).options(joinedload(Report.article))
            .order_by(Report.id)
        ).all()
        return [
            QueueItem(
                report_id=r.id, article_id=r.article_id, url=r.article.url, hazard=r.hazard_code,
                where=", ".join(p for p in (r.landmark, r.place, r.district, r.state, r.country) if p),
                date=r.event_date,
                figures={"deaths": r.deaths, "displaced": r.displaced, "shelters damaged": r.shelters_damaged},
                confidence=r.confidence,
                messages=tuple(f["message"] for f in r.flags or []),
                sentences=sentences_naming(r.article.text, [r.landmark, r.place, r.district],
                                           [r.deaths, r.displaced, r.shelters_damaged]),
            )
            for r in reports
        ]


def decide(sessions: sessionmaker[Session], decisions: dict[int, str],
           now: Callable[[], datetime] = utcnow) -> None:
    """Accept or reject reports ({report ID: accepted / rejected}), in one transaction.

    All IDs are checked first: one unknown ID changes nothing (S003-6.4).
    """
    if bad := sorted({s for s in decisions.values() if s not in (ACCEPTED, REJECTED)}):
        raise ValueError(f"unknown review decision {', '.join(bad)}")
    with sessions.begin() as session:
        reports = {r.id: r for r in session.scalars(select(Report).where(Report.id.in_(list(decisions))))}
        if missing := sorted(set(decisions) - set(reports)):
            raise UnknownReports(missing)
        timestamp = now()
        for report_id, status in decisions.items():
            reports[report_id].review_status = status
            reports[report_id].reviewed_at = timestamp
        # A rejected report's figures stop counting for its event (S005-4.7).
        refresh_events(session, {r.event_id for r in reports.values()})
