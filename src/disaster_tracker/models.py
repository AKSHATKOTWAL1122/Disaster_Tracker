"""Database tables (spec 001, R4; design §2. Spec 002: llm_calls, geocode_cache. Spec 003: checks, review.
Spec 004: admin_areas, codes, ranks and line geometry. Spec 005: merge status, the event's range and highest figures.
Spec 006: feed_items and source_runs, for automatic fetching. Spec 007: map_events and map_landmarks, the map
layers as tables; LLM values as text of any length).

articles 1─* reports *─1 events, and reports/events *─1 locations.
A report is one event as one article describes it, so every number traces to one article.
Each report also points at the llm_calls row whose answer it came from.

A change here needs an Alembic migration (src/disaster_tracker/migrations/versions/).
tests/test_migrations.py fails until the migrations and these models agree.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Text of any length for values the LLM gives (S007-2.4). PostgreSQL enforces a VARCHAR's length and would refuse
# a longer value; SQLite never did, so there the column keeps its old declaration and no table is rebuilt.
LLM_TEXT = Text().with_variant(String(10), "sqlite")


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """SQLite gives back timestamps without their timezone. They were written as UTC (spec 002 §4)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class Base(DeclarativeBase):
    pass


class HazardType(Base):
    """Seeded from hazards.py: our code plus its GLIDE and EM-DAT codes."""

    __tablename__ = "hazard_types"

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    glide_code: Mapped[str] = mapped_column(String(2))
    emdat_key: Mapped[str | None] = mapped_column(String(20))
    emdat_group: Mapped[str | None] = mapped_column(Text)
    emdat_subgroup: Mapped[str | None] = mapped_column(Text)
    emdat_type: Mapped[str | None] = mapped_column(Text)
    emdat_subtype: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)


class Article(Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(Text)                        # verbatim, never edited
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    url: Mapped[str | None] = mapped_column(Text)
    url_normalized: Mapped[str | None] = mapped_column(Text, index=True)
    title: Mapped[str | None] = mapped_column(Text)
    outlet: Mapped[str | None] = mapped_column(Text)
    published_on: Mapped[date | None] = mapped_column(Date)
    language: Mapped[str | None] = mapped_column(String(8))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    reports: Mapped[list[Report]] = relationship(back_populates="article")


class Location(Base):
    """One OpenStreetMap object, or one gazetteer area (spec 004). Shared by every report that matched it (S001-4.4)."""

    __tablename__ = "locations"
    __table_args__ = (
        UniqueConstraint("geocoder", "osm_type", "osm_id", name="uq_locations_osm_object"),
        # A point placed from the gazetteer: one row per area (S004-5.3). NULL admin_code never collides.
        Index("ix_locations_gazetteer_area", "geocoder", "admin_code", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    geocoder: Mapped[str] = mapped_column(String(20))
    osm_type: Mapped[str | None] = mapped_column(String(10))       # node / way / relation
    osm_id: Mapped[int | None] = mapped_column(BigInteger)
    lat: Mapped[float]
    lon: Mapped[float]
    feature_class: Mapped[str | None] = mapped_column(Text)        # Nominatim "class", e.g. boundary
    feature_type: Mapped[str | None] = mapped_column(Text)         # Nominatim "type", e.g. administrative
    display_name: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Spec 004. NULL on rows saved before it, until `dtrack locate`.
    place_rank: Mapped[int | None] = mapped_column()               # Nominatim place_rank (S004-4.4)
    address_type: Mapped[str | None] = mapped_column(Text)         # Nominatim addresstype, e.g. state_district
    admin_code: Mapped[str | None] = mapped_column(Text)           # gazetteer area code, for a gazetteer point
    geometry: Mapped[bytes | None] = mapped_column(LargeBinary)    # WKB line or area of a landmark (S004-6.1)


class AdminCodes:
    """Where a point is, in the gazetteer's codes (S004-2.1). Text, not foreign keys (spec 004 D2)."""

    admin_source: Mapped[str | None] = mapped_column(String(20))
    admin1_code: Mapped[str | None] = mapped_column(Text)          # state
    admin2_code: Mapped[str | None] = mapped_column(Text)          # district; NULL at region precision


class PlaceAndFigures:
    """Columns shared by reports (as the article said) and events (headline values)."""

    landmark: Mapped[str | None] = mapped_column(Text)
    place: Mapped[str | None] = mapped_column(Text)
    district: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str] = mapped_column(Text)
    # Any length, as the LLM gave them (LLM_TEXT). checks.py flags a date that is not YYYY-MM-DD or YYYY-MM.
    country_code: Mapped[str | None] = mapped_column(LLM_TEXT)
    event_date: Mapped[str | None] = mapped_column(LLM_TEXT)       # YYYY-MM-DD or YYYY-MM
    # NULL = not reported. Never 0 unless the article said 0 (S001-4.5).
    deaths: Mapped[int | None] = mapped_column()
    displaced: Mapped[int | None] = mapped_column()
    shelters_damaged: Mapped[int | None] = mapped_column()
    is_current: Mapped[bool] = mapped_column()
    summary: Mapped[str] = mapped_column(Text)


class Event(PlaceAndFigures, AdminCodes, Base):
    """The real-world disaster: one or more reports of it, merged (spec 005).

    Every value is computed from its reports (merge.refresh, S005-3): deaths, displaced and
    shelters_damaged hold the latest stated figure, *_max the highest.
    """

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    hazard_code: Mapped[str] = mapped_column(ForeignKey("hazard_types.code"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    # The lowest confidence of its counted reports. NULL = none was checked (S005-3.5).
    confidence: Mapped[str | None] = mapped_column(String(6))
    # Spec 005. NULL on events saved before it, until `dtrack merge` (S005-7.1).
    end_date: Mapped[str | None] = mapped_column(LLM_TEXT)            # latest date; event_date is the earliest
    deaths_max: Mapped[int | None] = mapped_column()                  # highest stated (S005-3.2)
    displaced_max: Mapped[int | None] = mapped_column()
    shelters_damaged_max: Mapped[int | None] = mapped_column()
    last_reported_on: Mapped[date | None] = mapped_column(Date)       # latest article date of its reports
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    hazard: Mapped[HazardType] = relationship()
    location: Mapped[Location | None] = relationship()
    reports: Mapped[list[Report]] = relationship(back_populates="event", order_by="Report.id")


class Report(PlaceAndFigures, AdminCodes, Base):
    """One event as one article describes it, with its own numbers (S001-4.2)."""

    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id"))
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    hazard_code: Mapped[str] = mapped_column(ForeignKey("hazard_types.code"))
    search_names: Mapped[list[str]] = mapped_column(JSON, default=list)

    geocode_status: Mapped[str] = mapped_column(String(10))       # matched / not_found / error
    geocode_precision: Mapped[str | None] = mapped_column(String(10))
    geocode_query: Mapped[str | None] = mapped_column(Text)
    geocode_error: Mapped[str | None] = mapped_column(Text)

    llm_model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(String(20))
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # The LLM answer this report came from (S002-2.3). NULL for spec 001 reports. No database
    # foreign key: adding one to an existing SQLite table means rebuilding it (spec 002 D6).
    llm_call_id: Mapped[int | None] = mapped_column()

    # Sanity checks (spec 003, R5, R6). NULL confidence = saved before spec 003, not checked.
    confidence: Mapped[str | None] = mapped_column(String(6))       # high / medium / low
    flags: Mapped[list | None] = mapped_column(JSON)                 # [{"check", "field", "message"}]
    review_status: Mapped[str | None] = mapped_column(String(10))    # pending / accepted / rejected
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # How the report got its event (S005-1.3). NULL = saved before spec 005, read as "new".
    merge_status: Mapped[str | None] = mapped_column(String(10))     # new / merged / manual
    merge_note: Mapped[str | None] = mapped_column(Text)             # why, for a person

    article: Mapped[Article] = relationship(back_populates="reports")
    event: Mapped[Event] = relationship(back_populates="reports")
    location: Mapped[Location | None] = relationship()
    hazard: Mapped[HazardType] = relationship()


class LLMCall(Base):
    """One request to the LLM, retries included, saved as soon as it ends (S002-2.1, 2.2).

    An `ok` row is also the stored answer for (fingerprint, publication date, requested model, prompt
    version), so the same request is never paid for twice (S002-3.1, S010-1.3).
    """

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_stored_answer", "article_fingerprint", "requested_model", "prompt_version", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Not a foreign key: the call is logged before the article exists, and kept if it never does.
    article_fingerprint: Mapped[str] = mapped_column(String(64))
    requested_model: Mapped[str] = mapped_column(Text)
    served_model: Mapped[str | None] = mapped_column(Text)
    # The listed version of the served model, e.g. 3.1-flash-lite-05-2026 (S003-1.1).
    model_version: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(String(20))
    attempt: Mapped[int] = mapped_column()
    status: Mapped[str] = mapped_column(String(10))               # ok / error / invalid
    input_text: Mapped[str] = mapped_column(Text)                 # the message sent (S010-1.3)
    # The article's publication date, sent on a line before its text; NULL if none was (S010-1.1).
    published_on: Mapped[date | None] = mapped_column(Date)
    raw_output: Mapped[dict | None] = mapped_column(JSON)
    events: Mapped[list | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column()
    output_tokens: Mapped[int | None] = mapped_column()
    duration_ms: Mapped[int] = mapped_column()
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GeocodeCacheEntry(Base):
    """Nominatim's whole answer to one query, empty answers included (S002-5.1)."""

    __tablename__ = "geocode_cache"
    # country_code is "" (not NULL) for "no country": NULL never equals NULL, so a unique
    # constraint would let duplicate rows in (spec 002 design §4).
    __table_args__ = (UniqueConstraint("geocoder", "query_key", "country_code", name="uq_geocode_cache_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    geocoder: Mapped[str] = mapped_column(String(20))
    query: Mapped[str] = mapped_column(Text)                       # as first sent
    query_key: Mapped[str] = mapped_column(Text)                   # normalize_text(query)
    country_code: Mapped[str] = mapped_column(LLM_TEXT)            # the LLM's, lower-cased (S007-2.4)
    hits: Mapped[list] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdminArea(Base):
    """One administrative area of one boundary dataset: the gazetteer (spec 004, R1; design §3)."""

    __tablename__ = "admin_areas"
    __table_args__ = (
        UniqueConstraint("source", "level", "code", name="uq_admin_areas_code"),
        Index("ix_admin_areas_country_level", "country_code", "level"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(20))                # gadm / geoboundaries
    level: Mapped[int] = mapped_column()                           # 1 state, 2 district
    code: Mapped[str] = mapped_column(Text)                        # GID_2, shapeID, ...
    name: Mapped[str] = mapped_column(Text)
    variant_names: Mapped[list[str]] = mapped_column(JSON, default=list)
    country_code: Mapped[str] = mapped_column(String(2))           # ISO alpha-2, lower case
    parent_code: Mapped[str | None] = mapped_column(Text)
    parent_name: Mapped[str | None] = mapped_column(Text)
    alt_code: Mapped[str | None] = mapped_column(Text)        # GADM HASC_n, or geoBoundaries shapeISO (ISO 3166-2)
    min_lon: Mapped[float]
    min_lat: Mapped[float]
    max_lon: Mapped[float]
    max_lat: Mapped[float]
    label_lon: Mapped[float]                                       # a point inside the area
    label_lat: Mapped[float]
    area_km2: Mapped[float]
    geometry: Mapped[bytes] = mapped_column(LargeBinary)           # WKB, lon/lat (EPSG:4326)
    source_file: Mapped[str] = mapped_column(Text)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FeedItem(Base):
    """One page a news source listed, and what became of it (spec 006, design §3).

    Recorded once per normalised URL (S006-2.5), so a page is never downloaded twice once it has a
    final status: everything but `pending` and `failed`.
    """

    __tablename__ = "feed_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(Text)                         # as the source gave it
    url_normalized: Mapped[str] = mapped_column(Text, unique=True)
    source: Mapped[str] = mapped_column(Text)                      # the source that listed it first
    source_kind: Mapped[str] = mapped_column(String(10))           # rss / gdelt / reliefweb
    title: Mapped[str | None] = mapped_column(Text)
    outlet: Mapped[str | None] = mapped_column(Text)
    published_on: Mapped[date | None] = mapped_column(Date)
    listed_text: Mapped[str | None] = mapped_column(Text)          # a ReliefWeb report's body
    status: Mapped[str] = mapped_column(String(12), index=True)
    detail: Mapped[str | None] = mapped_column(Text)               # why, for a person
    language: Mapped[str | None] = mapped_column(String(8))        # detected from the page's text
    attempts: Mapped[int] = mapped_column(default=0)               # failed attempts (S006-7.3)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id"))

    article: Mapped[Article | None] = relationship()


class SourceRun(Base):
    """One listing of one source by `dtrack fetch` (S006-2.6)."""

    __tablename__ = "source_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(Text, index=True)
    source_kind: Mapped[str] = mapped_column(String(10))
    listed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(10))                # ok / failed / skipped
    items: Mapped[int] = mapped_column(default=0)
    new_items: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)


class MapProperties:
    """The properties of a map feature, one column each, named and ordered as in the GeoJSON layers (S007-3.1).

    `id` is the event's ID. No autoincrement: the rows are copies of the export, rebuilt on every run.
    """

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    event_type: Mapped[str] = mapped_column(Text)
    landmark: Mapped[str | None] = mapped_column(Text)
    place: Mapped[str | None] = mapped_column(Text)
    district: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(Text)
    date: Mapped[str | None] = mapped_column(Text)
    deaths: Mapped[int | None] = mapped_column(Integer)
    displaced: Mapped[int | None] = mapped_column(Integer)
    shelters_damaged: Mapped[int | None] = mapped_column(Integer)
    is_current_event: Mapped[int] = mapped_column(Integer)
    summary: Mapped[str] = mapped_column(Text)
    geocoded_from: Mapped[str | None] = mapped_column(Text)
    precision: Mapped[str | None] = mapped_column(Text)
    glide_code: Mapped[str | None] = mapped_column(Text)
    emdat_key: Mapped[str | None] = mapped_column(Text)
    emdat_subgroup: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    article_id: Mapped[int | None] = mapped_column(Integer)
    report_count: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[str | None] = mapped_column(Text)
    review_status: Mapped[str | None] = mapped_column(Text)
    admin_source: Mapped[str | None] = mapped_column(Text)
    admin1_code: Mapped[str | None] = mapped_column(Text)
    admin1_name: Mapped[str | None] = mapped_column(Text)
    admin2_code: Mapped[str | None] = mapped_column(Text)
    admin2_name: Mapped[str | None] = mapped_column(Text)
    end_date: Mapped[str | None] = mapped_column(Text)
    deaths_max: Mapped[int | None] = mapped_column(Integer)
    displaced_max: Mapped[int | None] = mapped_column(Integer)
    shelters_damaged_max: Mapped[int | None] = mapped_column(Integer)
    last_reported: Mapped[str | None] = mapped_column(Text)
    article_ids: Mapped[str] = mapped_column(Text)


class MapEvent(MapProperties, Base):
    """One point of disaster_events.geojson (S007-3.1). On PostgreSQL also `geom`, computed from lon/lat (S007-2.2)."""

    __tablename__ = "map_events"

    lon: Mapped[float] = mapped_column(Double, sort_order=1)      # after the properties
    lat: Mapped[float] = mapped_column(Double, sort_order=1)


class MapLandmark(MapProperties, Base):
    """One line or area of disaster_landmarks.geojson (S007-3.1). On PostgreSQL also `geom`, from `shape` (S007-2.2)."""

    __tablename__ = "map_landmarks"

    shape: Mapped[bytes] = mapped_column(LargeBinary, sort_order=1)  # WKB, lon/lat (EPSG:4326), as in locations
