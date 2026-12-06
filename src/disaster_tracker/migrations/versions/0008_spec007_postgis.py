"""Spec 007: the map layers as tables; LLM values as text of any length; PostGIS geometry columns on PostgreSQL.

On PostgreSQL the geometry columns are generated columns: the database computes them from lon/lat and the
stored WKB, so the application never writes them (S007-2.2). The statements are written out here, not
imported, so that this migration keeps doing what it did when later code changes.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

PROPERTIES = [
    ("id", sa.Integer()), ("event_type", sa.Text()), ("landmark", sa.Text()), ("place", sa.Text()),
    ("district", sa.Text()), ("state", sa.Text()), ("country", sa.Text()), ("country_code", sa.Text()),
    ("date", sa.Text()), ("deaths", sa.Integer()), ("displaced", sa.Integer()), ("shelters_damaged", sa.Integer()),
    ("is_current_event", sa.Integer()), ("summary", sa.Text()), ("geocoded_from", sa.Text()), ("precision", sa.Text()),
    ("glide_code", sa.Text()), ("emdat_key", sa.Text()), ("emdat_subgroup", sa.Text()), ("source_url", sa.Text()),
    ("article_id", sa.Integer()), ("report_count", sa.Integer()), ("confidence", sa.Text()),
    ("review_status", sa.Text()), ("admin_source", sa.Text()), ("admin1_code", sa.Text()), ("admin1_name", sa.Text()),
    ("admin2_code", sa.Text()), ("admin2_name", sa.Text()), ("end_date", sa.Text()), ("deaths_max", sa.Integer()),
    ("displaced_max", sa.Integer()), ("shelters_damaged_max", sa.Integer()), ("last_reported", sa.Text()),
    ("article_ids", sa.Text()),
]
REQUIRED = {"id", "event_type", "country", "is_current_event", "summary", "report_count", "article_ids"}

# (table, column, type, expression): PostgreSQL only.
GEOMETRY = [
    ("locations", "geom", "geometry(Point, 4326)", "ST_SetSRID(ST_MakePoint(lon, lat), 4326)"),
    ("locations", "landmark_geom", "geometry(Geometry, 4326)", "ST_GeomFromWKB(geometry, 4326)"),
    ("admin_areas", "geom", "geometry(MultiPolygon, 4326)", "ST_Multi(ST_GeomFromWKB(geometry, 4326))"),
    ("map_events", "geom", "geometry(Point, 4326)", "ST_SetSRID(ST_MakePoint(lon, lat), 4326)"),
    ("map_landmarks", "geom", "geometry(Geometry, 4326)", "ST_GeomFromWKB(shape, 4326)"),
]
# Columns the LLM fills (or that hold its country code): any length (S007-2.4).
# The LLM's values, and events.end_date, which the merge fills from them (merge._date_range).
WIDENED = [("reports", "country_code"), ("reports", "event_date"), ("events", "country_code"),
           ("events", "event_date"), ("events", "end_date"), ("geocode_cache", "country_code")]


def _properties() -> list[sa.Column]:
    return [sa.Column(name, type_, nullable=name not in REQUIRED, autoincrement=False if name == "id" else "auto")
            for name, type_ in PROPERTIES]


def upgrade() -> None:
    op.create_table("map_events", *_properties(),
                    sa.Column("lon", sa.Double(), nullable=False), sa.Column("lat", sa.Double(), nullable=False),
                    sa.PrimaryKeyConstraint("id"))
    op.create_table("map_landmarks", *_properties(), sa.Column("shape", sa.LargeBinary(), nullable=False),
                    sa.PrimaryKeyConstraint("id"))
    if op.get_bind().dialect.name != "postgresql":
        # SQLite never enforced a VARCHAR's length, so the columns stay as they are: changing a type there
        # means rebuilding the table, and `events` can't be dropped while reports point at it.
        return
    for table, column in WIDENED:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE text")
    for table, column, type_, expression in GEOMETRY:
        op.execute(f"ALTER TABLE {table} ADD COLUMN {column} {type_} GENERATED ALWAYS AS ({expression}) STORED")
        op.execute(f"CREATE INDEX ix_{table}_{column} ON {table} USING gist ({column})")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table, column, _type, _expression in reversed(GEOMETRY):
            op.execute(f"DROP INDEX ix_{table}_{column}")
            op.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        for table, column in WIDENED:          # fails if a longer value was stored since: then keep 0008
            op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE varchar(10)")
    op.drop_table("map_landmarks")
    op.drop_table("map_events")
