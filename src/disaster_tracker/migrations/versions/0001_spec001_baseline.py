"""Spec 001 baseline: the schema `create_all` made before migrations existed.

A database with these tables but no `alembic_version` table is stamped at this revision and
then upgraded (spec 002, S002-8.1). Checked against spec 001's models.py (commit 4ca9950).

Revision ID: 0001
Revises:
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "articles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("url_normalized", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("outlet", sa.Text(), nullable=True),
        sa.Column("published_on", sa.Date(), nullable=True),
        sa.Column("language", sa.String(length=8), nullable=True),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fingerprint"),
    )
    with op.batch_alter_table("articles") as batch_op:
        batch_op.create_index(batch_op.f("ix_articles_url_normalized"), ["url_normalized"], unique=False)

    op.create_table(
        "hazard_types",
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("glide_code", sa.String(length=2), nullable=False),
        sa.Column("emdat_key", sa.String(length=20), nullable=True),
        sa.Column("emdat_group", sa.Text(), nullable=True),
        sa.Column("emdat_subgroup", sa.Text(), nullable=True),
        sa.Column("emdat_type", sa.Text(), nullable=True),
        sa.Column("emdat_subtype", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("code"),
    )
    op.create_table(
        "locations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("geocoder", sa.String(length=20), nullable=False),
        sa.Column("osm_type", sa.String(length=10), nullable=True),
        sa.Column("osm_id", sa.BigInteger(), nullable=True),
        sa.Column("lat", sa.Double(), nullable=False),
        sa.Column("lon", sa.Double(), nullable=False),
        sa.Column("feature_class", sa.Text(), nullable=True),
        sa.Column("feature_type", sa.Text(), nullable=True),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("geocoder", "osm_type", "osm_id", name="uq_locations_osm_object"),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hazard_code", sa.String(length=40), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        *_place_and_figures(),
        sa.ForeignKeyConstraint(["hazard_code"], ["hazard_types.code"]),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("hazard_code", sa.String(length=40), nullable=False),
        sa.Column("search_names", sa.JSON(), nullable=False),
        sa.Column("geocode_status", sa.String(length=10), nullable=False),
        sa.Column("geocode_precision", sa.String(length=10), nullable=True),
        sa.Column("geocode_query", sa.Text(), nullable=True),
        sa.Column("geocode_error", sa.Text(), nullable=True),
        sa.Column("llm_model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.String(length=20), nullable=False),
        sa.Column("extracted_at", sa.DateTime(timezone=True), nullable=False),
        *_place_and_figures(),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"]),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"]),
        sa.ForeignKeyConstraint(["hazard_code"], ["hazard_types.code"]),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"]),
        sa.PrimaryKeyConstraint("id"),
    )


def _place_and_figures() -> list[sa.Column]:
    """models.PlaceAndFigures: the columns reports and events share."""
    return [
        sa.Column("landmark", sa.Text(), nullable=True),
        sa.Column("place", sa.Text(), nullable=True),
        sa.Column("district", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=True),
        sa.Column("country", sa.Text(), nullable=False),
        sa.Column("country_code", sa.String(length=10), nullable=True),
        sa.Column("event_date", sa.String(length=10), nullable=True),
        sa.Column("deaths", sa.Integer(), nullable=True),
        sa.Column("displaced", sa.Integer(), nullable=True),
        sa.Column("shelters_damaged", sa.Integer(), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
    ]


def downgrade() -> None:
    op.drop_table("reports")
    op.drop_table("events")
    op.drop_table("locations")
    op.drop_table("hazard_types")
    with op.batch_alter_table("articles") as batch_op:
        batch_op.drop_index(batch_op.f("ix_articles_url_normalized"))
    op.drop_table("articles")
