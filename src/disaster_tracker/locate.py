"""Locate each event: gazetteer fallback, area codes, location checks, landmark lines (spec 004; design §6–§11).

    Locator.locate(event, geocode outcome)  ->  Located        before the transaction, like geocoding
    apply_located(session, report, located)                    save it on a stored report (locate, regeocode)
    locate_stored(sessions, search, locator)                   `dtrack locate`: every stored report again

A Locator without a gazetteer and without a geometry fetcher passes the outcome through unchanged,
so everything works as before spec 004 when no boundaries are loaded (S004-2.2).
Location checks only add flags: they never move a point or change a name (S004-3.5, rule 4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import shapely
from shapely.geometry import shape
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.checks import Flag, confidence, needs_review
from disaster_tracker.gazetteer import Area, Gazetteer, place_key
from disaster_tracker.geocode import GeocodeMatch, GeocodeOutcome, GeometryFn, Place, SearchFn, geocode_event
from disaster_tracker.models import Event, Location, Report
from disaster_tracker.retry import describe

TOLERANCE_KM = 2.0              # simplified boundaries: a border town may fall just outside (design D6)
LOCATION_CHECKS = frozenset({"outside_district", "outside_state", "district_unknown", "state_unknown"})
LINE_OSM_TYPES = ("way", "relation")
NOMINATIM = "nominatim"
REVIEWED = ("accepted", "rejected")


@dataclass(frozen=True)
class AdminPlace:
    """Where a point is, in one gazetteer source's codes (S004-2.1)."""

    source: str
    admin1_code: str | None
    admin1_name: str | None
    admin2_code: str | None
    admin2_name: str | None

    def describe(self) -> str:
        """For the ingest output, e.g. 'Morigaon (IND.4.21_1), Assam (IND.4_1) [gadm]' (S004-8.2)."""
        parts = [f"{name} ({code})" for name, code in ((self.admin2_name, self.admin2_code),
                                                       (self.admin1_name, self.admin1_code)) if code]
        return f"{', '.join(parts)} [{self.source}]"


@dataclass(frozen=True)
class Located:
    """One event after the locate step."""

    geocode: GeocodeOutcome
    admin: AdminPlace | None = None
    flags: tuple[Flag, ...] = ()
    geometry: bytes | None = None          # WKB line or area for the location, fetched now (S004-6.1)
    warnings: tuple[str, ...] = ()


def gazetteer_match(area: Area, query: str, precision: Literal["district", "region"]) -> GeocodeMatch:
    """A point placed from the gazetteer: the area's inside point (S004-5.1, 5.2)."""
    lon, lat = area.label
    where = ", ".join(p for p in (area.name, area.parent_name) if p)
    return GeocodeMatch(
        lat=lat, lon=lon, precision=precision, query=query, feature_class="gazetteer", feature_type=area.source,
        osm_type=None, osm_id=None, display_name=f"{where} ({area.source} {area.code})", place_rank=None,
        address_type="district" if area.level == 2 else "state", geocoder=area.source, admin_code=area.code,
    )


def _one_district(areas: list[Area]) -> bool:
    """One area, or parts of one district: all with the same known parent (GADM's IND and Z07 parts of Anjaw)."""
    if len(areas) == 1:
        return True
    parents = {place_key(a.parent_name) for a in areas}
    return len(parents) == 1 and "" not in parents


@dataclass
class Locator:
    gazetteer: Gazetteer | None = None
    fetch_geometry: GeometryFn | None = None
    sessions: sessionmaker[Session] | None = None          # to see whether a location already has its line
    _fetched: dict[tuple[str, int], bytes | None] = field(default_factory=dict, init=False, repr=False)

    def locate(self, e: Place, outcome: GeocodeOutcome) -> Located:
        outcome = self._fallback(e, outcome)
        admin = self._admin(outcome.match)
        flags = self._flags(e, outcome.match, admin)
        geometry, warnings = self._geometry(outcome.match)
        return Located(outcome, admin, tuple(flags), geometry, warnings)

    # ------------------------------------------------------------------ R5 ----
    def _fallback(self, e: Place, outcome: GeocodeOutcome) -> GeocodeOutcome:
        """Only for not_found or a state-level match; never for an error (S004-5.1–5.3; design §9)."""
        g, country = self.gazetteer, (e.country_code or "").lower()
        if g is None or not country or outcome.status == "error":
            return outcome
        if outcome.match is not None and outcome.match.precision != "region":
            return outcome
        if e.district:
            areas = g.districts(e.district, e.state, country)
            if areas and _one_district(areas):
                largest = max(areas, key=lambda a: a.area_km2)
                return GeocodeOutcome("matched", match=gazetteer_match(largest, e.district, "district"))
        if outcome.status == "not_found" and e.state:
            states = g.named(e.state, country, 1)
            if len({a.code for a in states}) == 1:
                largest = max(states, key=lambda a: a.area_km2)
                return GeocodeOutcome("matched", match=gazetteer_match(largest, e.state, "region"))
        return outcome

    # ------------------------------------------------------------------ R2 ----
    def _admin(self, match: GeocodeMatch | None) -> AdminPlace | None:
        g = self.gazetteer
        if g is None or match is None:
            return None
        in_district = g.containing(match.lon, match.lat, 2)
        state = g.containing(match.lon, match.lat, 1)
        state_code, state_name = ((state.code, state.name) if state
                                  else (in_district.parent_code, in_district.parent_name) if in_district
                                  else (None, None))
        # A state's centre is in some district by accident, so a region point gets no district (design D12).
        district = in_district if match.precision != "region" else None
        found = in_district or state
        if found is None or (district is None and state_code is None):
            return None
        return AdminPlace(found.source, state_code, state_name,
                          district.code if district else None, district.name if district else None)

    # ------------------------------------------------------------------ R3 ----
    def _flags(self, e: Place, match: GeocodeMatch | None, admin: AdminPlace | None) -> list[Flag]:
        g, country = self.gazetteer, (e.country_code or "").lower()
        if g is None or not country:
            return []
        flags: list[Flag] = []
        source = next((a.source for a in g.areas if a.country_code == country), "")

        state_codes: set[str] = set()
        if e.state and g.has_states(country):
            state_codes = g.state_codes(e.state, country)
            if not state_codes:
                flags.append(Flag("state_unknown", "state",
                                  f"{e.state!r} is not a state in the {source} boundaries of {country.upper()}"))
        districts: list[Area] = []
        if e.district and g.covers(country, 2):
            districts = g.districts(e.district, e.state, country)
            if not districts:
                flags.append(Flag("district_unknown", "district",
                                  f"{e.district!r} is not a district in the {source} boundaries of "
                                  f"{country.upper()} (it may be newer than the boundary file)"))
        if match is None:
            return flags

        if districts and match.precision != "region":
            km = g.distance_km(districts, match.lon, match.lat)
            if km > TOLERANCE_KM:
                codes = ", ".join(sorted({a.code for a in districts}))
                inside = (f"it is in {admin.admin2_name} ({admin.admin2_code})" if admin and admin.admin2_code
                          else "it is in no district of the boundary file")
                flags.append(Flag("outside_district", "district",
                                  f"the point is {km:.0f} km outside {e.district} ({source} {codes}); {inside}"))
        if state_codes:
            km = g.distance_km(g.states(state_codes, country), match.lon, match.lat)
            if km > TOLERANCE_KM:
                inside = (f"it is in {admin.admin1_name} ({admin.admin1_code})" if admin and admin.admin1_code
                          else "it is in no state of the boundary file")
                flags.append(Flag("outside_state", "state",
                                  f"the point is {km:.0f} km outside {e.state} ({source} "
                                  f"{', '.join(sorted(state_codes))}); {inside}"))
        return flags

    # ------------------------------------------------------------------ R6 ----
    def _geometry(self, match: GeocodeMatch | None) -> tuple[bytes | None, tuple[str, ...]]:
        """The line or area of a landmark way or relation, once per OSM object (S004-6.1, 6.2)."""
        if (self.fetch_geometry is None or match is None or match.precision != "landmark"
                or match.osm_type not in LINE_OSM_TYPES or match.osm_id is None):
            return None, ()
        key = (match.osm_type, match.osm_id)
        if key in self._fetched:
            return self._fetched[key], ()
        if self._stored(key):
            return None, ()
        try:
            answer = self.fetch_geometry(*key)
        except Exception as err:     # keep the point; `dtrack locate` tries again (S004-6.2)
            return None, (f"the line of {match.query!r} could not be fetched; the point is kept "
                          f"({describe(err)}). `dtrack locate` will try again.",)
        wkb = None
        if answer:
            try:
                geometry = shape(answer)
                if not geometry.is_empty and geometry.geom_type != "Point":
                    wkb = shapely.to_wkb(geometry)
            except Exception:        # an answer we can't read is no line
                wkb = None
        self._fetched[key] = wkb
        return wkb, ()

    def _stored(self, key: tuple[str, int]) -> bool:
        if self.sessions is None:
            return False
        with self.sessions() as session:
            return session.scalar(select(Location.id).where(
                Location.geocoder == NOMINATIM, Location.osm_type == key[0], Location.osm_id == key[1],
                Location.geometry.is_not(None))) is not None


# ----------------------------------------------------------- saving on a report ----

def location_for(session: Session, match: GeocodeMatch, geometry: bytes | None = None) -> Location:
    """Reuse the row for this OSM object or gazetteer area if there is one (S001-4.4, S004-5.3), else create it.

    A line fetched now is stored on the row if it has none (S004-6.1). Rank and type are refreshed.
    """
    if match.admin_code is not None:
        where = (Location.geocoder == match.geocoder, Location.admin_code == match.admin_code)
    elif match.osm_type is not None and match.osm_id is not None:
        where = (Location.geocoder == match.geocoder, Location.osm_type == match.osm_type,
                 Location.osm_id == match.osm_id)
    else:
        where = None
    existing = session.scalars(select(Location).where(*where)).first() if where is not None else None
    if existing is None:
        existing = Location(
            geocoder=match.geocoder, osm_type=match.osm_type, osm_id=match.osm_id, lat=match.lat, lon=match.lon,
            feature_class=match.feature_class, feature_type=match.feature_type, display_name=match.display_name,
            admin_code=match.admin_code,
        )
        session.add(existing)
    if match.place_rank is not None:
        existing.place_rank = match.place_rank
    if match.address_type is not None:
        existing.address_type = match.address_type
    if geometry is not None and existing.geometry is None:
        existing.geometry = geometry
    return existing


def admin_columns(admin: AdminPlace | None) -> dict[str, str | None]:
    return dict(admin_source=admin.source if admin else None,
                admin1_code=admin.admin1_code if admin else None,
                admin2_code=admin.admin2_code if admin else None)


def apply_located(session: Session, report: Report, located: Located, *,
                  event_location: Literal["follow", "fill"] = "follow") -> None:
    """Save a new location on a stored report and its event (S004-7.1, 7.2; S002-6.2).

    Figure and date flags stay; location flags are replaced; confidence is recomputed. A reviewer's
    accept or reject stays. A report never checked (saved before spec 003) gets no flags: `dtrack
    reextract` checks it. `event_location`: "follow" gives a one-report event the report's location;
    "fill" (regeocode) only fills an empty one.
    """
    geo = located.geocode
    report.geocode_status = geo.status
    report.geocode_error = geo.error
    match = geo.match
    report.location = location_for(session, match, located.geometry) if match else None
    report.geocode_precision = match.precision if match else None
    report.geocode_query = match.query if match else None
    for name, value in admin_columns(located.admin).items():
        setattr(report, name, value)

    if report.flags is not None:
        kept = [f for f in report.flags if f.get("check") not in LOCATION_CHECKS]
        report.flags = kept + [f.as_dict() for f in located.flags]
        flags = [Flag(**f) for f in report.flags]
        report.confidence = confidence(flags)
        if report.review_status not in REVIEWED:
            report.review_status = "pending" if needs_review(flags) else None

    event = session.get_one(Event, report.event_id)
    if event_location == "follow" and [r.id for r in event.reports] == [report.id]:
        event.location = report.location
        event.confidence = report.confidence
        for name, value in admin_columns(located.admin).items():
            setattr(event, name, value)
    elif event.location_id is None and report.location is not None:
        event.location = report.location
        if event.admin_source is None:
            for name, value in admin_columns(located.admin).items():
                setattr(event, name, value)


# ------------------------------------------------------------- `dtrack locate` ----

@dataclass(frozen=True)
class Relocated:
    report_id: int
    where: str
    status: Literal["changed", "same", "failed"]
    changes: tuple[str, ...] = ()
    error: str | None = None


def _state(report: Report) -> dict[str, object]:
    """What `dtrack locate` compares before and after (S004-7.3)."""
    loc = report.location
    return {
        "status": report.geocode_status,
        "point": (round(loc.lat, 5), round(loc.lon, 5)) if loc else None,
        "precision": report.geocode_precision,
        "district code": report.admin2_code,
        "state code": report.admin1_code,
        "location flags": sorted(f["check"] for f in report.flags or [] if f.get("check") in LOCATION_CHECKS),
        "line": bool(loc and loc.geometry),
    }


def _where(report: Report) -> str:
    return ", ".join(p for p in [report.landmark, report.place, report.district, report.state] if p) or report.country


def locate_stored(sessions: sessionmaker[Session], search: SearchFn, locator: Locator) -> list[Relocated]:
    """Geocode and locate every stored report again, each in its own transaction (S004-7.1–7.3)."""
    with sessions() as session:
        ids = list(session.scalars(select(Report.id).order_by(Report.id)))
    results = []
    for report_id in ids:
        with sessions() as session:                   # read, then let go: geocoding can take seconds
            report = session.get_one(Report, report_id)
            before = _state(report)
            session.expunge(report)
        outcome = geocode_event(report, search)       # through the cache: free unless missing or expired
        if outcome.status == "error":                 # Nominatim down: keep what the report has (S004-7.3)
            results.append(Relocated(report_id, _where(report), "failed", error=outcome.error))
            continue
        located = locator.locate(report, outcome)
        with sessions.begin() as session:
            stored = session.get_one(Report, report_id)
            apply_located(session, stored, located)
            session.flush()
            after = _state(stored)
        diffs = tuple(f"{k}: {before[k]} → {after[k]}" for k in before if before[k] != after[k])
        results.append(Relocated(report_id, _where(report), "changed" if diffs else "same", diffs))
    return results
