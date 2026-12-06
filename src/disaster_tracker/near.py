"""`dtrack events near`: events within N km of a point, an event, or a road, river or site (spec 007, R5; design §7).

The same Python on SQLite and PostgreSQL, so both give the same answer. Distances are measured as the gazetteer
measures them (a flat projection around each event's point, spec 004 design §5). On PostgreSQL the README's
spatial SQL gives the same events, measured on the ellipsoid; the two agree within 1% (S007-5.4).
"""

from __future__ import annotations

from dataclasses import dataclass

import shapely
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from disaster_tracker.export import REJECTED
from disaster_tracker.gazetteer import local_distance_km
from disaster_tracker.models import Event, Location, Report


class NearError(Exception):
    """The question can't be answered as asked (exit status 2). The message is written for the user."""


@dataclass(frozen=True)
class Target:
    geometry: BaseGeometry
    description: str                 # what the distance is measured to, for the user
    matched: tuple[str, ...] = ()    # the landmarks that matched --landmark (S007-5.2)
    exclude: int | None = None       # --event: the event itself is not listed


@dataclass(frozen=True)
class Nearby:
    km: float
    event_id: int
    hazard: str
    where: str
    date: str | None
    is_current: bool


def parse_point(text: str) -> tuple[float, float]:
    """`LAT,LON` -> (lat, lon); NearError if it isn't a latitude and longitude (S007-5.3)."""
    try:
        lat, lon = (float(part) for part in text.split(","))
    except ValueError:
        raise NearError(f"--point {text!r}: write the latitude and longitude, e.g. --point 26.14,91.74") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise NearError(f"--point {text!r}: a latitude is between -90 and 90 and a longitude between -180 and 180")
    return lat, lon


def point_target(lat: float, lon: float) -> Target:
    return Target(Point(lon, lat), f"{lat:g}, {lon:g}")


def event_target(sessions: sessionmaker[Session], event_id: int) -> Target:
    """The event's line or area if it has one, else its point (S007-5.2)."""
    with sessions() as session:
        event = session.get(Event, event_id, options=[joinedload(Event.location)])
        if event is None:
            raise NearError(f"no event with ID {event_id}")
        location = event.location
        if location is None:
            raise NearError(f"event #{event_id} has no point on the map (its place wasn't found)")
        if location.geometry is not None:
            return Target(shapely.from_wkb(location.geometry), f"event #{event_id}'s {_osm(location)}",
                          exclude=event_id)
        return Target(Point(location.lon, location.lat), f"event #{event_id}", exclude=event_id)


def landmark_target(sessions: sessionmaker[Session], text: str) -> Target:
    """Every road, river or site with a line or area whose name contains `text`, in any case (S007-5.2).

    Matched in Python, not with SQL LIKE: SQLite's LIKE ignores case only for ASCII letters.
    """
    wanted = text.casefold().strip()
    if not wanted:
        raise NearError("--landmark needs a name, e.g. --landmark Brahmaputra")
    with sessions() as session:
        found = [loc for loc in session.scalars(
            select(Location).where(Location.geometry.is_not(None)).order_by(Location.id))
                 if wanted in (loc.display_name or "").casefold()]
    if not found:
        raise NearError(f"no road, river or site with a line or area is called {text!r}. Landmark lines are stored "
                        f"when an event names one (the landmarks layer shows them).")
    shapes = shapely.union_all([shapely.from_wkb(loc.geometry) for loc in found])
    return Target(shapes, repr(text), matched=tuple(f"{_osm(loc)}: {loc.display_name}" for loc in found))


def _osm(location: Location) -> str:
    return f"{location.osm_type} {location.osm_id}" if location.osm_type else f"location #{location.id}"


def _where(event: Event) -> str:
    return ", ".join(p for p in (event.landmark, event.place, event.district, event.state, event.country) if p)


def events_near(sessions: sessionmaker[Session], target: Target, km: float) -> list[Nearby]:
    """Every event with a point within `km` of the target, nearest first (S007-5.1). Events whose every report a
    reviewer rejected are left out, as on the map (S003-6.5)."""
    if not km > 0 or km == float("inf"):
        raise NearError(f"--km {km:g}: give a distance in kilometres above 0, e.g. --km 50")
    with sessions() as session:
        events = session.scalars(
            select(Event)
            .where(Event.location_id.is_not(None),
                   Event.reports.any(or_(Report.review_status.is_(None), Report.review_status != REJECTED)))
            .options(joinedload(Event.location))
            .order_by(Event.id)).all()
        found = []
        for event in events:
            if event.id == target.exclude:
                continue
            location = event.location
            distance = local_distance_km(target.geometry, location.lon, location.lat)
            if distance <= km:
                found.append(Nearby(distance, event.id, event.hazard_code, _where(event), event.event_date,
                                    event.is_current))
    return sorted(found, key=lambda n: (n.km, n.event_id))
