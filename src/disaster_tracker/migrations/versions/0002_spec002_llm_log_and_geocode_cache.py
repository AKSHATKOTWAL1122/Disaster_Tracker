"""Spec 002: LLM call log, geocode cache, reports.llm_call_id.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "geocode_cache",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("geocoder", sa.String(length=20), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("query_key", sa.Text(), nullable=False),
        sa.Column("country_code", sa.String(length=10), nullable=False),
        sa.Column("hits", sa.JSON(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("geocoder", "query_key", "country_code", name="uq_geocode_cache_key"),
    )
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("requested_model", sa.Text(), nullable=False),
        sa.Column("served_model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.String(length=20), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("raw_output", sa.JSON(), nullable=True),
        sa.Column("events", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.create_index(
            "ix_llm_calls_stored_answer",
            ["article_fingerprint", "requested_model", "prompt_version", "status"],
            unique=False,
        )
    # Nullable, no foreign key: spec 001 reports have no call to point to, and a foreign key
    # would make SQLite rebuild the whole table (design D6).
    with op.batch_alter_table("reports") as batch_op:
        batch_op.add_column(sa.Column("llm_call_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("reports") as batch_op:
        batch_op.drop_column("llm_call_id")
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.drop_index("ix_llm_calls_stored_answer")
    op.drop_table("llm_calls")
    op.drop_table("geocode_cache")
