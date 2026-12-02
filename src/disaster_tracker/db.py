"""Engine, schema creation and upgrades, hazard seeding (spec 001 R4/R5.2; spec 002 R8)."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, event, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.hazards import HAZARDS
from disaster_tracker.models import Base, HazardType

MIGRATIONS = Path(__file__).parent / "migrations"
BASELINE_REVISION = "0001"          # the spec 001 schema, made by create_all before migrations existed


class DatabaseError(Exception):
    """The database can't be used as it is. The message is written for the user."""


def make_engine(database_url: str) -> Engine:
    """Create an engine. For a SQLite file, create its folder and turn on foreign keys."""
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url)

    if url.get_backend_name() == "sqlite":
        # SQLite ignores foreign keys unless asked, per connection. Without this, a report
        # could point at an event that doesn't exist.
        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def alembic_config(connection: Connection | None = None) -> Config:
    """Alembic settings built in code, so an installed `dtrack` needs no alembic.ini."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def init_db(engine: Engine) -> None:
    """Bring the database to the current schema, then re-seed hazard_types. Safe to repeat.

    - no tables:                         create them and record the latest revision (S002-8.3)
    - tables, no alembic_version table:  made by spec 001; stamp the baseline, then upgrade (S002-8.1)
    - alembic_version present:           upgrade to the latest (nothing to do if already there)
    """
    with engine.begin() as connection:
        tables = set(inspect(connection).get_table_names())
        config = alembic_config(connection)
        if not tables:
            Base.metadata.create_all(connection)
            command.stamp(config, "head")
        elif "alembic_version" not in tables:
            if "articles" not in tables:
                raise DatabaseError(
                    f"the database has tables ({', '.join(sorted(tables))}) but none of ours. "
                    "Point DT_DATABASE_URL at a new file or at a disaster tracker database."
                )
            command.stamp(config, BASELINE_REVISION)
            command.upgrade(config, "head")
        else:
            command.upgrade(config, "head")

    with Session(engine) as session, session.begin():
        for h in HAZARDS.values():
            session.merge(HazardType(**asdict(h)))


def session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False: objects stay readable after the transaction ends,
    # e.g. for printing results.
    return sessionmaker(engine, expire_on_commit=False)
