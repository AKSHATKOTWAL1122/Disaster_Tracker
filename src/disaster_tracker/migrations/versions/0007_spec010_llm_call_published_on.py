"""Spec 010: llm_calls.published_on, the publication date sent with the article (part of the stored-answer key).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A new nullable column: rows logged before spec 010 sent no date, so NULL is right for them (S010-5.2).
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.add_column(sa.Column("published_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.drop_column("published_on")
