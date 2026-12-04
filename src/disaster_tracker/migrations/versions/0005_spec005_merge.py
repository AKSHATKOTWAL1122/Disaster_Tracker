"""Spec 005: merge status on reports; date range, highest figures and last reported date on events.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

EVENT_COLUMNS = ("end_date", "deaths_max", "displaced_max", "shelters_damaged_max", "last_reported_on")


def upgrade() -> None:
    # All nullable: rows saved before spec 005 get values from `dtrack merge` (S005-7.1).
    with op.batch_alter_table("reports") as batch_op:
        batch_op.add_column(sa.Column("merge_status", sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column("merge_note", sa.Text(), nullable=True))
    with op.batch_alter_table("events") as batch_op:
        batch_op.add_column(sa.Column("end_date", sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column("deaths_max", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("displaced_max", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("shelters_damaged_max", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("last_reported_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("events") as batch_op:
        for column in reversed(EVENT_COLUMNS):
            batch_op.drop_column(column)
    with op.batch_alter_table("reports") as batch_op:
        batch_op.drop_column("merge_note")
        batch_op.drop_column("merge_status")
