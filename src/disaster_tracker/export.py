"""GeoJSON point layer for QGIS (spec 001, R7; design §8).

Rebuilt from the whole database on every run. Only CURRENT events with coordinates go
on the map, and not events whose every report a reviewer rejected (S003-6.5). The rest stay in
the database.
QGIS: drag the file in, or Layer > Add Layer > Add Vector Layer.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from disaster_tracker.models import Event, Report

# Property names the legacy export used. Kept so existing QGIS styles keep working (S001-7.2).
LEGACY_PROPERTIES = (
    "id", "event_type", "landmark", "place", "district", "state", "country", "country_code", "date",
    "deaths", "displaced", "shelters_damaged", "is_current_event", "summary", "geocoded_from", "precision",
)
NEW_PROPERTIES = ("glide_code", "emdat_key", "emdat_subgroup", "source_url", "article_id", "report_count",
                  "confidence", "review_status")
REJECTED = "rejected"


def _feature(event: Event) -> dict[str, Any]:
    location = event.location
    assert location is not None  # the query only selects events with a location
    first: Report | None = event.reports[0] if event.reports else None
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
        "geocoded_from": (f"{first.geocode_query} -> {location.feature_class}/{location.feature_type}"
                          if first else None),
        "precision": first.geocode_precision if first else None,
        "glide_code": event.hazard.glide_code,
        "emdat_key": event.hazard.emdat_key,
        "emdat_subgroup": event.hazard.emdat_subgroup,
        "source_url": first.article.url if first else None,
        "article_id": first.article_id if first else None,
        "report_count": len(event.reports),
        "confidence": event.confidence,               # high / medium / low; null = not checked (S003-6.5)
        "review_status": first.review_status if first else None,
    }
    return {
        "type": "Feature",
        # GeoJSON order is [lon, lat] (x, y). Easy to get backwards!
        "geometry": {"type": "Point", "coordinates": [location.lon, location.lat]},
        "properties": properties,
    }


def build_feature_collection(sessions: sessionmaker[Session]) -> dict[str, Any]:
    with sessions() as session:
        events = session.scalars(
            select(Event)
            .where(Event.location_id.is_not(None), Event.is_current.is_(True),
                   # at least one report a reviewer hasn't rejected (S003-6.5)
                   Event.reports.any(or_(Report.review_status.is_(None), Report.review_status != REJECTED)))
            .options(
                joinedload(Event.location),
                joinedload(Event.hazard),
                selectinload(Event.reports).joinedload(Report.article),
            )
            .order_by(Event.id)
        ).all()
        features = [_feature(e) for e in events]
    return {"type": "FeatureCollection", "features": features}


def write_atomically(path: Path, content: str) -> None:
    """Write to a temporary file, then rename it into place (S001-7.3).

    os.replace is atomic on one filesystem, so QGIS sees either the old file or the
    new one, never half of one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def export_geojson(sessions: sessionmaker[Session], path: Path) -> int:
    """Write the map layer and return the number of features."""
    collection = build_feature_collection(sessions)
    write_atomically(path, json.dumps(collection, indent=2, ensure_ascii=False))
    return len(collection["features"])
