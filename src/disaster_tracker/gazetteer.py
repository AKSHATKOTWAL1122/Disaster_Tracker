"""The gazetteer: official administrative boundaries in `admin_areas` (spec 004, R1, R2.3; design §2, §4, §5).

    read_boundary_file(path, country=None)  ->  BoundaryFile    read and check; BoundaryFileError if unusable
    load(sessions, boundary_file, replace)  ->  LoadResult      one transaction; one source per country
    loaded(sessions)                        ->  what is loaded, per source, country and level
    Gazetteer(sessions)                     ->  area containing a point, areas by name, distance

Two layouts are read: GADM (GID_n, NAME_n, VARNAME_n, ...) and geoBoundaries (shapeID, shapeName,
shapeGroup, shapeType). Neither is shipped with the code: GADM forbids redistribution, and
geoBoundaries' India districts are share-alike (design §2). Coordinates are longitude/latitude
(EPSG:4326); geometry is stored as WKB, which PostGIS reads directly (spec 007).
"""

from __future__ import annotations

import difflib
import json
import math
import re
import unicodedata
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pycountry
import shapely
from shapely import affinity
from shapely.geometry import MultiPolygon, Point, Polygon, shape
from shapely.geometry.base import BaseGeometry
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.models import AdminArea, utcnow

LEVELS = (1, 2)                 # state, district (S004-1.1)
MISSING = {"", "NA"}            # GADM writes NA for a missing value (S004-1.2)
FUZZY_MIN = 0.85                # how similar a name must be when none is equal (S004-2.3; design D5)
KM_PER_DEGREE_LAT = 110.574
KM_PER_DEGREE_LON = 111.320     # at the equator; times cos(latitude)
MAX_PROBLEMS_SHOWN = 10
_DROP_WORDS = frozenset({"district", "zila", "zilla", "jila"})
_WORD = re.compile(r"[^\W_]+")


class BoundaryFileError(ValueError):
    """The boundary file can't be used. Nothing was loaded. The message is written for the user."""


class GazetteerConflict(ValueError):
    """Another source already covers a country in the file, and --replace wasn't given (S004-1.5)."""


# --------------------------------------------------------------------------- names ----

def place_key(name: str | None) -> str:
    """A name reduced to what identifies it (S004-2.3; design §5).

    Accents dropped, case folded, `&` read as `and`, the words district / zila / zilla / jila dropped,
    then only letters and digits kept: `Kamrup Metropolitan`, `KamrupMetropolitan` and `kamrup
    metropolitan district` all give `kamrupmetropolitan`.
    """
    if not name:
        return ""
    text = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    words = _WORD.findall(text.casefold().replace("&", " and "))
    kept = [w for w in words if w not in _DROP_WORDS] or words
    return "".join(kept)


def best_match(key: str, candidates: Iterable[tuple[frozenset[str], Any]]) -> list[Any]:
    """The candidates whose keys contain `key`; else those with the most similar key, if ≥ FUZZY_MIN.

    Equally similar names of different areas: nothing, it's ambiguous (S004-2.3). Two names of the
    same area (a name and its variant) are not.
    """
    candidates = list(candidates)
    if not key:
        return []
    exact = [item for keys, item in candidates if key in keys]
    if exact:
        return exact
    scores: dict[str, float] = {}
    for keys, _item in candidates:
        for k in keys:
            if k not in scores:
                scores[k] = difflib.SequenceMatcher(None, key, k).ratio()
    best = max(scores.values(), default=0.0)
    if best < FUZZY_MIN:
        return []
    winners = {k for k, score in scores.items() if score == best}
    holders = {frozenset(i for i, (keys, _item) in enumerate(candidates) if k in keys) for k in winners}
    if len(holders) != 1:
        return []
    return [candidates[i][1] for i in sorted(holders.pop())]


# ------------------------------------------------------------------- reading a file ----

@dataclass(frozen=True)
class AreaRecord:
    """One area as read from a boundary file, checked."""

    code: str
    name: str
    variants: tuple[str, ...]
    parent_code: str | None
    parent_name: str | None
    alt_code: str | None
    country_code: str
    geometry: BaseGeometry


@dataclass(frozen=True)
class BoundaryFile:
    path: Path
    source: str                   # gadm / geoboundaries
    level: int
    areas: tuple[AreaRecord, ...]
    repaired: int                 # invalid polygons made valid (S004-1.4)

    @property
    def countries(self) -> set[str]:
        return {a.country_code for a in self.areas}


@dataclass(frozen=True)
class _Feature:
    """The fields of one feature, as the layout names them, before checking."""

    code: Any
    name: Any
    variants: list[Any]
    parent_code: Any
    parent_name: Any
    alt_code: Any
    alpha3: Any
    level: int | None


def _value(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return None if text in MISSING else text


def _split_variants(raw: Iterable[Any]) -> tuple[str, ...]:
    """GADM separates variant names with `|`, and sometimes with `,` (design §2)."""
    names: list[str] = []
    for value in raw:
        text = _value(value)
        if text:
            names += [n.strip() for n in re.split(r"[|,]", text) if _value(n)]
    return tuple(dict.fromkeys(names))


def _gadm(props: dict[str, Any]) -> _Feature:
    level = max((n for n in range(6) if f"GID_{n}" in props), default=None)
    if level is None or level < 1:
        return _Feature(None, None, [], None, None, None, props.get("GID_0"), level)
    parent = level - 1
    return _Feature(
        code=props.get(f"GID_{level}"), name=props.get(f"NAME_{level}"),
        variants=[props.get(f"VARNAME_{level}"), props.get(f"NL_NAME_{level}")],
        parent_code=props.get(f"GID_{parent}") if parent >= 1 else None,
        parent_name=props.get(f"NAME_{parent}") if parent >= 1 else None,
        alt_code=props.get(f"HASC_{level}"), alpha3=props.get("GID_0"), level=level,
    )


def _geoboundaries(props: dict[str, Any]) -> _Feature:
    match = re.fullmatch(r"ADM(\d)", str(props.get("shapeType") or ""))
    return _Feature(
        code=props.get("shapeID"), name=props.get("shapeName"), variants=[], parent_code=None, parent_name=None,
        alt_code=props.get("shapeISO"), alpha3=props.get("shapeGroup"), level=int(match[1]) if match else None,
    )


@dataclass(frozen=True)
class Layout:
    source: str
    marker: str                                    # a property only this layout has
    read: Callable[[dict[str, Any]], _Feature]
    parents_in_file: bool                          # False: parents come from level 1 (S004-1.6)


LAYOUTS = (
    Layout("gadm", "GID_0", _gadm, parents_in_file=True),
    Layout("geoboundaries", "shapeID", _geoboundaries, parents_in_file=False),
)
SOURCES = {layout.source: layout for layout in LAYOUTS}


def _read_json(path: Path) -> Any:
    try:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                names = [n for n in archive.namelist()
                         if n.lower().endswith((".json", ".geojson")) and not n.startswith("__MACOSX/")]
                if len(names) != 1:
                    raise BoundaryFileError(
                        f"{path.name}: a zip must hold exactly one .json or .geojson file (it holds {len(names)})")
                data = archive.read(names[0])
        else:
            data = path.read_bytes()
    except (OSError, zipfile.BadZipFile) as err:
        raise BoundaryFileError(f"{path.name}: can't be read ({err})") from err
    try:
        return json.loads(data)
    except ValueError as err:
        raise BoundaryFileError(f"{path.name}: not valid JSON ({err})") from err


def _crs_ok(collection: dict[str, Any]) -> bool:
    """No crs member (GeoJSON's default), or one naming longitude/latitude WGS 84."""
    crs = collection.get("crs")
    if crs is None:
        return True
    name = str((crs.get("properties") or {}).get("name", "")) if isinstance(crs, dict) else ""
    return "CRS84" in name or name.endswith(("4326", "EPSG::4326"))


def _polygonal(geometry: BaseGeometry) -> BaseGeometry | None:
    """The polygon parts of a repaired geometry (make_valid can add lines or points)."""
    if isinstance(geometry, Polygon | MultiPolygon):
        return geometry
    parts = [g for g in getattr(geometry, "geoms", []) if isinstance(g, Polygon | MultiPolygon)]
    return shapely.union_all(parts) if parts else None


def _alpha2(alpha3: str | None) -> str | None:
    if not alpha3:
        return None
    try:
        country = pycountry.countries.get(alpha_3=alpha3.upper())
    except (KeyError, LookupError):
        return None
    return country.alpha_2.lower() if country else None


def read_boundary_file(path: Path, *, country: str | None = None) -> BoundaryFile:
    """Read and check a whole boundary file (S004-1.1–1.4). Raises BoundaryFileError, naming every problem."""
    if country is not None:
        try:
            known = pycountry.countries.get(alpha_2=country.upper())
        except (KeyError, LookupError):
            known = None
        if known is None:
            raise BoundaryFileError(f"--country {country!r} is not a two-letter ISO country code (e.g. 'in')")
        country = country.lower()

    collection = _read_json(path)
    if not isinstance(collection, dict) or collection.get("type") != "FeatureCollection" or not isinstance(
            collection.get("features"), list):
        raise BoundaryFileError(f"{path.name}: not a GeoJSON FeatureCollection")
    features = collection["features"]
    if not features:
        raise BoundaryFileError(f"{path.name}: has no features")
    if not _crs_ok(collection):
        raise BoundaryFileError(f"{path.name}: its coordinates are not longitude/latitude (WGS 84); "
                                "export it as EPSG:4326 first")
    first = features[0].get("properties") or {} if isinstance(features[0], dict) else {}
    layout = next((lay for lay in LAYOUTS if lay.marker in first), None)
    if layout is None:
        raise BoundaryFileError(f"{path.name}: unknown layout. Expected GADM (GID_0, NAME_1, ...) or "
                                "geoBoundaries (shapeID, shapeName, ...) properties")

    problems: list[str] = []
    parsed: list[tuple[_Feature, BaseGeometry | None, str]] = []
    repaired = 0
    for number, feature in enumerate(features, start=1):
        props = (feature.get("properties") or {}) if isinstance(feature, dict) else {}
        f = layout.read(props)
        label = f"feature {number}" + (f" ({_value(f.name)})" if _value(f.name) else "")
        if not _value(f.code):
            problems.append(f"{label}: no code")
        if not _value(f.name):
            problems.append(f"{label}: no name")
        if f.level not in LEVELS:
            problems.append(f"{label}: level {f.level} (only 1, state, and 2, district, can be loaded)")
        geometry = None
        raw = feature.get("geometry") if isinstance(feature, dict) else None
        if not isinstance(raw, dict) or raw.get("type") not in ("Polygon", "MultiPolygon"):
            kind = raw.get("type") if isinstance(raw, dict) else "no geometry"
            problems.append(f"{label}: geometry is {kind}, not a Polygon or MultiPolygon")
        else:
            try:
                geometry = shape(raw)
            except Exception as err:   # malformed coordinates
                problems.append(f"{label}: unreadable geometry ({err})")
        if geometry is not None:
            min_lon, min_lat, max_lon, max_lat = geometry.bounds
            if geometry.is_empty:
                problems.append(f"{label}: empty geometry")
                geometry = None
            elif not (-180 <= min_lon <= max_lon <= 180 and -90 <= min_lat <= max_lat <= 90):
                problems.append(f"{label}: coordinates outside longitude -180..180 / latitude -90..90")
                geometry = None
            elif not geometry.is_valid:
                geometry = _polygonal(shapely.make_valid(geometry))
                if geometry is None or geometry.is_empty:
                    problems.append(f"{label}: invalid polygon that can't be repaired")
                    geometry = None
                else:
                    repaired += 1
        parsed.append((f, geometry, label))

    levels = {f.level for f, _g, _l in parsed if f.level in LEVELS}
    if len(levels) > 1:
        problems.append(f"the features are of different levels ({', '.join(map(str, sorted(levels)))}); "
                        "load one level per file")
    seen: dict[str, str] = {}
    for f, _g, label in parsed:
        code = _value(f.code)
        if code and code in seen:
            problems.append(f"{label}: code {code} also used by {seen[code]}")
        elif code:
            seen[code] = label

    iso = {_alpha2(_value(f.alpha3)) for f, _g, _l in parsed} - {None}
    fallback = country or (next(iter(iso)) if len(iso) == 1 else None)
    records: list[AreaRecord] = []
    for f, geometry, label in parsed:
        alpha2 = _alpha2(_value(f.alpha3)) or fallback      # GADM's Z01, Z07... take the file's country (S004-1.3)
        if alpha2 is None:
            problems.append(f"{label}: {_value(f.alpha3) or 'no'} country code, which is not an ISO country; "
                            "give the country with --country")
            continue
        if geometry is None or not _value(f.code) or not _value(f.name) or f.level not in LEVELS:
            continue
        records.append(AreaRecord(
            code=str(_value(f.code)), name=str(_value(f.name)), variants=_split_variants(f.variants),
            parent_code=_value(f.parent_code), parent_name=_value(f.parent_name), alt_code=_value(f.alt_code),
            country_code=alpha2, geometry=geometry,
        ))

    if problems:
        shown = problems[:MAX_PROBLEMS_SHOWN]
        more = f"\n  ... and {len(problems) - len(shown)} more" if len(problems) > len(shown) else ""
        raise BoundaryFileError(f"{path.name} was not loaded, nothing changed:\n  " + "\n  ".join(shown) + more)
    return BoundaryFile(path=path, source=layout.source, level=levels.pop(), areas=tuple(records), repaired=repaired)


# ------------------------------------------------------------------------ geometry ----

def _scale(lat: float) -> tuple[float, float]:
    """km per degree of longitude and of latitude around `lat` (a local flat projection; design §5)."""
    return KM_PER_DEGREE_LON * math.cos(math.radians(lat)), KM_PER_DEGREE_LAT


def local_distance_km(geometry: BaseGeometry, lon: float, lat: float) -> float:
    """km from the point to the geometry, in a flat projection around the point; 0 if the geometry covers it."""
    if geometry.covers(Point(lon, lat)):
        return 0.0
    kx, ky = _scale(lat)
    projected = affinity.scale(geometry, xfact=kx, yfact=ky, origin=(0, 0))
    return projected.distance(Point(lon * kx, lat * ky))


def area_km2(geometry: BaseGeometry) -> float:
    kx, ky = _scale(geometry.centroid.y)
    return affinity.scale(geometry, xfact=kx, yfact=ky, origin=(0, 0)).area


def label_point(geometry: BaseGeometry) -> Point:
    """A point inside the area: its centroid when that is inside, otherwise a point on its surface."""
    centroid = geometry.centroid
    return centroid if geometry.contains(centroid) else geometry.point_on_surface()


# ------------------------------------------------------------------------- loading ----

@dataclass(frozen=True)
class LoadResult:
    source: str
    level: int
    count: int
    countries: tuple[str, ...]
    repaired: int
    removed_other_sources: int       # areas of other sources removed with --replace
    parents_filled: int              # level-2 areas given their state from level 1 (S004-1.6)


def _row(record: AreaRecord, bf: BoundaryFile, timestamp: datetime) -> AdminArea:
    g = record.geometry
    label = label_point(g)
    min_lon, min_lat, max_lon, max_lat = g.bounds
    return AdminArea(
        source=bf.source, level=bf.level, code=record.code, name=record.name, variant_names=list(record.variants),
        country_code=record.country_code, parent_code=record.parent_code, parent_name=record.parent_name,
        alt_code=record.alt_code, min_lon=min_lon, min_lat=min_lat, max_lon=max_lon, max_lat=max_lat,
        label_lon=label.x, label_lat=label.y, area_km2=area_km2(g), geometry=shapely.to_wkb(g),
        source_file=bf.path.name, loaded_at=timestamp,
    )


def _fill_parents(session: Session, source: str, countries: set[str]) -> int:
    """Give each level-2 area whose file has no parents the level-1 area containing its label point (S004-1.6).

    Recomputed after every load, so reloading either level keeps the two in step.
    """
    if SOURCES[source].parents_in_file:
        return 0
    states = session.scalars(select(AdminArea).where(
        AdminArea.source == source, AdminArea.level == 1, AdminArea.country_code.in_(countries))).all()
    shapes = [(s, shapely.from_wkb(s.geometry)) for s in states]
    filled = 0
    for district in session.scalars(select(AdminArea).where(
            AdminArea.source == source, AdminArea.level == 2, AdminArea.country_code.in_(countries))):
        point = Point(district.label_lon, district.label_lat)
        parent = next((s for s, g in shapes if s.country_code == district.country_code
                       and s.min_lon <= point.x <= s.max_lon and s.min_lat <= point.y <= s.max_lat
                       and g.covers(point)), None)
        district.parent_code = parent.code if parent else None
        district.parent_name = parent.name if parent else None
        filled += parent is not None
    return filled


def load(sessions: sessionmaker[Session], bf: BoundaryFile, *, replace: bool = False,
         now: Callable[[], datetime] = utcnow) -> LoadResult:
    """Store a checked boundary file in one transaction (S004-1.5, 1.6)."""
    countries = bf.countries
    with sessions.begin() as session:
        others = session.execute(
            select(AdminArea.source, AdminArea.country_code, func.count())
            .where(AdminArea.country_code.in_(countries), AdminArea.source != bf.source)
            .group_by(AdminArea.source, AdminArea.country_code)).all()
        if others and not replace:
            found = ", ".join(f"{src} for {cc.upper()} ({n} areas)" for src, cc, n in others)
            raise GazetteerConflict(
                f"the gazetteer already has {found}. One source per country keeps every point's codes from one "
                f"dataset. Load with --replace to remove them and use {bf.source} instead.")
        removed = 0
        if others:
            removed = session.execute(delete(AdminArea).where(
                AdminArea.country_code.in_(countries), AdminArea.source != bf.source)).rowcount
        session.execute(delete(AdminArea).where(
            AdminArea.source == bf.source, AdminArea.level == bf.level, AdminArea.country_code.in_(countries)))
        timestamp = now()
        session.add_all(_row(r, bf, timestamp) for r in bf.areas)
        session.flush()
        filled = _fill_parents(session, bf.source, countries)
    return LoadResult(bf.source, bf.level, len(bf.areas), tuple(sorted(countries)), bf.repaired, removed or 0, filled)


@dataclass(frozen=True)
class Loaded:
    source: str
    country_code: str
    level: int
    count: int
    source_file: str
    loaded_at: datetime


def loaded(sessions: sessionmaker[Session]) -> list[Loaded]:
    """What the gazetteer holds, per source, country and level (S004-1.7)."""
    with sessions() as session:
        rows = session.execute(
            select(AdminArea.source, AdminArea.country_code, AdminArea.level, func.count(),
                   func.max(AdminArea.source_file), func.max(AdminArea.loaded_at))
            .group_by(AdminArea.source, AdminArea.country_code, AdminArea.level)
            .order_by(AdminArea.country_code, AdminArea.source, AdminArea.level)).all()
    return [Loaded(*row) for row in rows]


# ------------------------------------------------------------------------- lookups ----

@dataclass(frozen=True)
class Area:
    """An area without its geometry: what lookups need to choose (design §5)."""

    id: int
    source: str
    level: int
    code: str
    name: str
    keys: frozenset[str]
    country_code: str
    parent_code: str | None
    parent_name: str | None
    bbox: tuple[float, float, float, float]
    label: tuple[float, float]           # (lon, lat), inside the area
    area_km2: float

    def holds(self, lon: float, lat: float) -> bool:
        min_lon, min_lat, max_lon, max_lat = self.bbox
        return min_lon <= lon <= max_lon and min_lat <= lat <= max_lat


@dataclass
class Gazetteer:
    """Lookups in `admin_areas` for one command run: the list is read once, each geometry when first needed."""

    sessions: sessionmaker[Session]
    _areas: list[Area] | None = field(default=None, init=False, repr=False)
    _shapes: dict[int, BaseGeometry] = field(default_factory=dict, init=False, repr=False)

    @property
    def areas(self) -> list[Area]:
        if self._areas is None:
            with self.sessions() as session:
                rows = session.execute(select(
                    AdminArea.id, AdminArea.source, AdminArea.level, AdminArea.code, AdminArea.name,
                    AdminArea.variant_names, AdminArea.country_code, AdminArea.parent_code, AdminArea.parent_name,
                    AdminArea.min_lon, AdminArea.min_lat, AdminArea.max_lon, AdminArea.max_lat,
                    AdminArea.label_lon, AdminArea.label_lat, AdminArea.area_km2).order_by(AdminArea.id)).all()
            self._areas = [
                Area(id=r.id, source=r.source, level=r.level, code=r.code, name=r.name,
                     keys=frozenset(k for k in map(place_key, [r.name, *(r.variant_names or [])]) if k),
                     country_code=r.country_code, parent_code=r.parent_code, parent_name=r.parent_name,
                     bbox=(r.min_lon, r.min_lat, r.max_lon, r.max_lat), label=(r.label_lon, r.label_lat),
                     area_km2=r.area_km2)
                for r in rows]
        return self._areas

    def shape(self, area: Area) -> BaseGeometry:
        if area.id not in self._shapes:
            with self.sessions() as session:
                self._shapes[area.id] = shapely.from_wkb(session.get_one(AdminArea, area.id).geometry)
        return self._shapes[area.id]

    def covers(self, country: str | None, level: int) -> bool:
        """Whether the gazetteer has areas of this level in this country."""
        return bool(country) and any(a.country_code == country and a.level == level for a in self.areas)

    def has_states(self, country: str | None) -> bool:
        """Whether state names can be looked up: level-1 areas, or districts that name their state."""
        return bool(country) and any(
            a.country_code == country and (a.level == 1 or a.parent_name) for a in self.areas)

    def find(self, source: str, level: int, code: str) -> Area | None:
        return next((a for a in self.areas if (a.source, a.level, a.code) == (source, level, code)), None)

    def containing(self, lon: float, lat: float, level: int) -> Area | None:
        """The area of this level that contains the point; the smallest if two overlap (S004-2.1)."""
        point = Point(lon, lat)
        found = [a for a in self.areas if a.level == level and a.holds(lon, lat) and self.shape(a).covers(point)]
        return min(found, key=lambda a: a.area_km2) if found else None

    def named(self, name: str | None, country: str, level: int, parents: set[str] | None = None) -> list[Area]:
        """Areas of this level and country called `name` (S004-2.3). `parents`: only within these states."""
        pool = [a for a in self.areas if a.country_code == country and a.level == level
                and (parents is None or a.parent_code in parents)]
        return best_match(place_key(name), [(a.keys, a) for a in pool])

    def districts(self, district: str | None, state: str | None, country: str) -> list[Area]:
        """The districts an article names: first in the named state, then in the whole country (S004-2.3)."""
        codes = self.state_codes(state, country) if state else set()
        if codes and (found := self.named(district, country, 2, parents=codes)):
            return found
        return self.named(district, country, 2)

    def state_codes(self, state: str | None, country: str) -> set[str]:
        """Level-1 codes for a state name: from level-1 areas, or the parents districts name (design §5)."""
        key = place_key(state)
        level1 = self.named(state, country, 1)
        parents = {(a.parent_code, a.parent_name) for a in self.areas
                   if a.country_code == country and a.level == 2 and a.parent_code and a.parent_name}
        from_districts = best_match(key, [(frozenset({place_key(name)}), code) for code, name in parents])
        return {a.code for a in level1} | set(from_districts)

    def states(self, codes: set[str], country: str) -> list[Area]:
        """The areas that make up these states: their level-1 areas, or else their districts."""
        level1 = [a for a in self.areas if a.country_code == country and a.level == 1 and a.code in codes]
        return level1 or [a for a in self.areas if a.country_code == country and a.level == 2
                          and a.parent_code in codes]

    def distance_km(self, areas: Iterable[Area], lon: float, lat: float) -> float:
        """0 inside any of the areas; else the shortest distance to one, in km (design §5)."""
        best = math.inf
        for area in areas:
            best = min(best, local_distance_km(self.shape(area), lon, lat))
            if best == 0.0:
                break
        return best
