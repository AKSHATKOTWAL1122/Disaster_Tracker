"""Database tables (spec 001, R4; design §2).

articles 1─* reports *─1 events, and reports/events *─1 locations.
A report is one event as one article describes it, so every number traces to one article.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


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
    """One OpenStreetMap object. Shared by every report that matched it (S001-4.4)."""

    __tablename__ = "locations"
    __table_args__ = (UniqueConstraint("geocoder", "osm_type", "osm_id", name="uq_locations_osm_object"),)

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


class PlaceAndFigures:
    """Columns shared by reports (as the article said) and events (headline values)."""

    landmark: Mapped[str | None] = mapped_column(Text)
    place: Mapped[str | None] = mapped_column(Text)
    district: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(String(10))
    event_date: Mapped[str | None] = mapped_column(String(10))     # YYYY-MM-DD or YYYY-MM
    # NULL = not reported. Never 0 unless the article said 0 (S001-4.5).
    deaths: Mapped[int | None] = mapped_column()
    displaced: Mapped[int | None] = mapped_column()
    shelters_damaged: Mapped[int | None] = mapped_column()
    is_current: Mapped[bool] = mapped_column()
    summary: Mapped[str] = mapped_column(Text)


class Event(PlaceAndFigures, Base):
    """The real-world disaster. One per report until spec 005 adds merging."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    hazard_code: Mapped[str] = mapped_column(ForeignKey("hazard_types.code"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    hazard: Mapped[HazardType] = relationship()
    location: Mapped[Location | None] = relationship()
    reports: Mapped[list[Report]] = relationship(back_populates="event", order_by="Report.id")


class Report(PlaceAndFigures, Base):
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

    article: Mapped[Article] = relationship(back_populates="reports")
    event: Mapped[Event] = relationship(back_populates="reports")
    location: Mapped[Location | None] = relationship()
    hazard: Mapped[HazardType] = relationship()
