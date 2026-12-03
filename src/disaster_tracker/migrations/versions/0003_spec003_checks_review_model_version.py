"""Spec 003: model version on llm_calls; confidence, flags and review status on reports and events.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # All nullable: rows saved before spec 003 are "not checked" and have no version (S003-9.1).
    # Adding nullable columns needs no table rebuild in SQLite.
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.add_column(sa.Column("model_version", sa.Text(), nullable=True))
    with op.batch_alter_table("reports") as batch_op:
        batch_op.add_column(sa.Column("confidence", sa.String(length=6), nullable=True))
        batch_op.add_column(sa.Column("flags", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("review_status", sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("events") as batch_op:
        batch_op.add_column(sa.Column("confidence", sa.String(length=6), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("events") as batch_op:
        batch_op.drop_column("confidence")
    with op.batch_alter_table("reports") as batch_op:
        batch_op.drop_column("reviewed_at")
        batch_op.drop_column("review_status")
        batch_op.drop_column("flags")
        batch_op.drop_column("confidence")
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.drop_column("model_version")
