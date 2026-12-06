"""GeoJSON layers for QGIS (spec 001, R7; design §8. Spec 004: area codes, the landmarks layer.
Spec 005: one feature per merged event, with its latest and highest figures).

Rebuilt from the whole database on every run. Only CURRENT events with coordinates go
on the map, and not events whose every report a reviewer rejected (S003-6.5). The rest stay in
the database.

    disaster_events.geojson       one Point per mapped event
    disaster_landmarks.geojson    the same events whose road, river or site has a line or area (S004-6.3)

QGIS: drag the file in, or Layer > Add Layer > Add Vector Layer.

Spec 007: the same features also go into the tables map_events and map_landmarks, in one transaction. On
PostgreSQL QGIS reads them through a database connection, so a run's changes show without reloading a file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import shapely
from sqlalchemy import delete, insert, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from disaster_tracker.merge import counted, point_report, review_status
from disaster_tracker.models import AdminArea, Event, MapEvent, MapLandmark, Report

# Property names the legacy export used. Kept so existing QGIS styles keep working (S001-7.2).
LEGACY_PROPERTIES = (
    "id", "event_type", "landmark", "place", "district", "state", "country", "country_code", "date",
    "deaths", "displaced", "shelters_damaged", "is_current_event", "summary", "geocoded_from", "precision",
)
NEW_PROPERTIES = ("glide_code", "emdat_key", "emdat_subgroup", "source_url", "article_id", "report_count",
                  "confidence", "review_status",
                  "admin_source", "admin1_code", "admin1_name", "admin2_code", "admin2_name",    # spec 004
                  "end_date", "deaths_max", "displaced_max", "shelters_damaged_max", "last_reported",
                  "article_ids")                                                                 # spec 005
REJECTED = "rejected"

class AreaNames:
    """Area names as the gazetteer spells them, by (source, level, code) (S004-8.1).

    A state with no level-1 row (GADM level 2 loaded alone) is named by its districts' parent name.
    """

    def __init__(self, session: Session):
        self._names = {(src, level, code): name for src, level, code, name in session.execute(
            select(AdminArea.source, AdminArea.level, AdminArea.code, AdminArea.name))}
        for src, code, name in session.execute(
                select(AdminArea.source, AdminArea.parent_code, AdminArea.parent_name)
                .where(AdminArea.level == 2, AdminArea.parent_code.is_not(None)).distinct()):
            self._names.setdefault((src, 1, code), name)

    def get(self, source: str | None, level: int, code: str | None) -> str | None:
        return self._names.get((source, level, code)) if source and code else None


def _properties(event: Event, names: AreaNames) -> dict[str, Any]:
    location = event.location
    assert location is not None  # the query only selects events with a location
    first: Report | None = event.reports[0] if event.reports else None
    # The report that gives the event its point describes how it was found (S005-6.4).
    point = point_report(counted(event.reports)) or first
    articles = list(dict.fromkeys(r.article_id for r in event.reports))
    properties = {
        "id": event.id,
        "event_type": event.hazard_code,
        "landmark": event.landmark,
        "place": event.place,
        "district": event.district,
        "state": event.state,
        "country": event.country,
        "country_code": event.country_code,
        "date": event.event_date,
        "deaths": event.deaths,                       # None -> null: not reported is not zero
        "displaced": event.displaced,
        "shelters_damaged": event.shelters_damaged,
        "is_current_event": int(event.is_current),    # integer, as before, so old filters still work
        "summary": event.summary,
        "geocoded_from": (f"{point.geocode_query} -> {location.feature_class}/{location.feature_type}"
                          if point else None),
        "precision": point.geocode_precision if point else None,
        "glide_code": event.hazard.glide_code,
        "emdat_key": event.hazard.emdat_key,
        "emdat_subgroup": event.hazard.emdat_subgroup,
        "source_url": first.article.url if first else None,
        "article_id": first.article_id if first else None,
        "report_count": len(event.reports),
        "confidence": event.confidence,               # high / medium / low; null = not checked (S003-6.5)
        "review_status": review_status(event.reports),     # pending, else accepted, else null (S005-6.4)
        # Where the point is, in official codes (S004-8.1). Names as the gazetteer spells them.
        "admin_source": event.admin_source,
        "admin1_code": event.admin1_code,
        "admin1_name": names.get(event.admin_source, 1, event.admin1_code),
        "admin2_code": event.admin2_code,
        "admin2_name": names.get(event.admin_source, 2, event.admin2_code),
        # Spec 005: the event's range, its highest figures and every article behind it (S005-6.4).
        "end_date": event.end_date,
        "deaths_max": event.deaths_max,
        "displaced_max": event.displaced_max,
        "shelters_damaged_max": event.shelters_damaged_max,
        "last_reported": event.last_reported_on.isoformat() if event.last_reported_on else None,
        "article_ids": ",".join(map(str, articles)),
    }
    return properties


def _feature(event: Event, names: AreaNames) -> dict[str, Any]:
    location = event.location
    assert location is not None  # the query only selects events with a location
    return {
        "type": "Feature",
        # GeoJSON order is [lon, lat] (x, y). Easy to get backwards!
        "geometry": {"type": "Point", "coordinates": [location.lon, location.lat]},
        "properties": _properties(event, names),
    }


def _landmark_feature(event: Event, names: AreaNames) -> dict[str, Any] | None:
    """The event's road, river or site as a line or area, if its location has one (S004-6.3)."""
    location = event.location
    if location is None or location.geometry is None:
        return None
    geometry = json.loads(shapely.to_geojson(shapely.from_wkb(location.geometry)))
    return {"type": "Feature", "geometry": geometry, "properties": _properties(event, names)}


def _mapped_events(session: Session) -> list[Event]:
    return list(session.scalars(
            select(Event)
            .where(Event.location_id.is_not(None), Event.is_current.is_(True),
                   # at least one report a reviewer hasn't rejected (S003-6.5)
                   Event.reports.any(or_(Report.review_status.is_(None), Report.review_status != REJECTED)))
            .options(
                joinedload(Event.location),
                joinedload(Event.hazard),
                selectinload(Event.reports).joinedload(Report.article),
                selectinload(Event.reports).joinedload(Report.location),
            )
            .order_by(Event.id)
        ).all())


def _layers(session: Session) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict], list[dict]]:
    """Both layers from one read: GeoJSON features, and the same properties as rows of the map tables."""
    names = AreaNames(session)
    points, lines, point_rows, line_rows = [], [], [], []
    for event in _mapped_events(session):
        properties = _properties(event, names)
        location = event.location
        assert location is not None  # the query only selects events with a location
        points.append(_feature(event, names))
        point_rows.append({**properties, "lon": location.lon, "lat": location.lat})
        if (line := _landmark_feature(event, names)) is not None:
            lines.append(line)
            line_rows.append({**properties, "shape": location.geometry})
    return points, lines, point_rows, line_rows


def map_layers(session: Session) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The two layers' features as the export writes them: points, and lines and areas. The dashboard draws these
    (S008-3.1), so its map and the files can't disagree."""
    points, lines, _, _ = _layers(session)
    return points, lines


def build_feature_collection(sessions: sessionmaker[Session]) -> dict[str, Any]:
    with sessions() as session:
        points = _layers(session)[0]
    return {"type": "FeatureCollection", "features": points}


def build_landmark_collection(sessions: sessionmaker[Session]) -> dict[str, Any]:
    with sessions() as session:
        lines = _layers(session)[1]
    return {"type": "FeatureCollection", "features": lines}


def write_atomically(path: Path, content: str) -> None:
    """Write to a temporary file, then rename it into place (S001-7.3).

    os.replace is atomic on one filesystem, so QGIS sees either the old file or the
    new one, never half of one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def export_geojson(sessions: sessionmaker[Session], path: Path, landmarks_path: Path | None = None) -> int:
    """Write the map: the tables map_events and map_landmarks (S007-3.1), the point layer, and the landmarks layer
    if a path is given. Returns the number of points.

    The tables are read and replaced in one transaction, so a reader sees the old layers or the new ones.
    """
    with sessions.begin() as session:
        points, lines, point_rows, line_rows = _layers(session)
        session.execute(delete(MapEvent))
        session.execute(delete(MapLandmark))
        if point_rows:
            session.execute(insert(MapEvent), point_rows)
        if line_rows:
            session.execute(insert(MapLandmark), line_rows)
    write_atomically(path, json.dumps({"type": "FeatureCollection", "features": points}, indent=2, ensure_ascii=False))
    if landmarks_path is not None:
        collection = {"type": "FeatureCollection", "features": lines}
        write_atomically(landmarks_path, json.dumps(collection, indent=2, ensure_ascii=False))
    return len(points)
