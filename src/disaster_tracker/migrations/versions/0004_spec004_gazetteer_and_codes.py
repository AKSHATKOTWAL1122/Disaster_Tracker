"""Spec 004: the admin_areas gazetteer; area codes on reports and events; rank, type, area and line on locations.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

CODES = ("admin_source", "admin1_code", "admin2_code")


def upgrade() -> None:
    op.create_table(
        "admin_areas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("variant_names", sa.JSON(), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False),
        sa.Column("parent_code", sa.Text(), nullable=True),
        sa.Column("parent_name", sa.Text(), nullable=True),
        sa.Column("alt_code", sa.Text(), nullable=True),
        sa.Column("min_lon", sa.Double(), nullable=False),
        sa.Column("min_lat", sa.Double(), nullable=False),
        sa.Column("max_lon", sa.Double(), nullable=False),
        sa.Column("max_lat", sa.Double(), nullable=False),
        sa.Column("label_lon", sa.Double(), nullable=False),
        sa.Column("label_lat", sa.Double(), nullable=False),
        sa.Column("area_km2", sa.Double(), nullable=False),
        sa.Column("geometry", sa.LargeBinary(), nullable=False),
        sa.Column("source_file", sa.Text(), nullable=False),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source", "level", "code", name="uq_admin_areas_code"),
    )
    op.create_index("ix_admin_areas_country_level", "admin_areas", ["country_code", "level"])

    # All nullable: rows saved before spec 004 have no codes until `dtrack locate` (S004-9.1).
    # Adding nullable columns needs no table rebuild in SQLite.
    for table in ("reports", "events"):
        with op.batch_alter_table(table) as batch_op:
            batch_op.add_column(sa.Column("admin_source", sa.String(length=20), nullable=True))
            batch_op.add_column(sa.Column("admin1_code", sa.Text(), nullable=True))
            batch_op.add_column(sa.Column("admin2_code", sa.Text(), nullable=True))
    with op.batch_alter_table("locations") as batch_op:
        batch_op.add_column(sa.Column("place_rank", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("address_type", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("admin_code", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("geometry", sa.LargeBinary(), nullable=True))
    # A unique index, not a constraint: SQLite can add an index without rebuilding the table.
    op.create_index("ix_locations_gazetteer_area", "locations", ["geocoder", "admin_code"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_locations_gazetteer_area", table_name="locations")
    with op.batch_alter_table("locations") as batch_op:
        for column in ("geometry", "admin_code", "address_type", "place_rank"):
            batch_op.drop_column(column)
    for table in ("events", "reports"):
        with op.batch_alter_table(table) as batch_op:
            for column in reversed(CODES):
                batch_op.drop_column(column)
    op.drop_index("ix_admin_areas_country_level", table_name="admin_areas")
    op.drop_table("admin_areas")
