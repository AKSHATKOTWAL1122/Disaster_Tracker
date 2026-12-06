"""Alembic environment (spec 002, R8; design §7).

Two ways in:
- `init_db()` passes its open connection in `config.attributes["connection"]`.
- A developer runs `uv run alembic ...` from the project folder (alembic.ini). The database is
  then the one the app would use: DT_DATABASE_URL, or ./data/disaster_tracker.db.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

from disaster_tracker.models import Base
from disaster_tracker.spatial import include_object

target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    # render_as_batch: SQLite can't ALTER most things in place; batch mode copies the table
    # when it has to. On PostgreSQL the same scripts become plain ALTER TABLE (rule 12).
    # include_object: on PostgreSQL, autogenerate leaves PostGIS's own table and our generated geometry
    # columns alone; the models don't define them (spec 007 design §3).
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True,
                      include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return

    from disaster_tracker.config import load_settings
    from disaster_tracker.db import make_engine

    engine = make_engine(load_settings().database_url)
    with engine.connect() as conn:
        _run(conn)
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (SQL script) migrations are not set up for this project.")
run_migrations_online()
