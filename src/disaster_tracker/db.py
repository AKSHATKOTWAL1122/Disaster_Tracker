"""Engine, schema creation and upgrades, hazard seeding (spec 001 R4/R5.2; spec 002 R8; spec 007 R1, R2;
spec 008 R2.4: read-only connections)."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, event, inspect
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from disaster_tracker import spatial
from disaster_tracker.hazards import HAZARDS
from disaster_tracker.models import Base, HazardType

MIGRATIONS = Path(__file__).parent / "migrations"
BASELINE_REVISION = "0001"          # the spec 001 schema, made by create_all before migrations existed


class DatabaseError(Exception):
    """The database can't be used as it is. The message is written for the user."""


SUPPORTED = "SQLite (sqlite:///path/to/file.db) or PostgreSQL with PostGIS (postgresql://host/database)"


def shown(database_url: str | URL) -> str:
    """A database URL as it may be printed: the password hidden (S007-1.5)."""
    try:
        return make_url(database_url).render_as_string(hide_password=True)
    except ArgumentError:
        return "(not a database URL)"


def make_engine(database_url: str, read_only: bool = False) -> Engine:
    """Create an engine. For a SQLite file, create its folder and turn on foreign keys. For PostgreSQL, use
    psycopg 3, UTC and no idle connections (S007-1.1, 1.6; design §4).

    `read_only`: every connection refuses writes (the dashboard, S008-2.4). The schema must already be current:
    such an engine can't run `init_db`.
    """
    try:
        url = make_url(database_url)
    except ArgumentError as err:
        raise DatabaseError(f"DT_DATABASE_URL is not a database URL. Use {SUPPORTED}.") from err
    backend = url.get_backend_name()
    if backend == "postgresql":
        if url.drivername not in ("postgresql", "postgresql+psycopg"):
            raise DatabaseError(f"{shown(url)}: write postgresql://… (this tool talks to PostgreSQL with psycopg 3).")
        # NullPool: a command keeps no idle connection open, so QGIS and scheduled runs share the server's limit.
        # TimeZone=UTC: a timestamp written without a zone is UTC, as on SQLite (S007-1.6).
        options = "-c TimeZone=UTC" + (" -c default_transaction_read_only=on" if read_only else "")
        return create_engine(url.set(drivername="postgresql+psycopg"), poolclass=NullPool,
                             connect_args={"options": options})
    if backend != "sqlite":
        raise DatabaseError(f"{shown(url)} is a {backend} database. This tool supports {SUPPORTED} (S007-1.2).")
    if url.database not in (None, "", ":memory:"):
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url)

    # SQLite ignores foreign keys unless asked, per connection. Without this, a report
    # could point at an event that doesn't exist.
    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        if read_only:
            cursor.execute("PRAGMA query_only=ON")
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

    - PostgreSQL:                        check the server and enable PostGIS first (S007-1.4)
    - no tables:                         SQLite: create them and record the latest revision (S002-8.3);
                                         PostgreSQL: run every migration, which alone define the
                                         geometry columns (S007-2.1)
    - tables, no alembic_version table:  made by spec 001; stamp the baseline, then upgrade (S002-8.1)
    - alembic_version present:           upgrade to the latest (nothing to do if already there)
    """
    try:
        _init_db(engine)
    except OperationalError as err:
        if not spatial.is_postgresql(engine):
            raise
        raise DatabaseError(spatial.connection_problem(engine.url, err)) from err
    except spatial.PostGISProblem as err:
        raise DatabaseError(str(err)) from err


def _init_db(engine: Engine) -> None:
    with engine.begin() as connection:
        postgresql = spatial.is_postgresql(connection)
        if postgresql:
            spatial.prepare(connection)
        tables = set(inspect(connection).get_table_names()) - spatial.POSTGIS_TABLES
        config = alembic_config(connection)
        if not tables and postgresql:
            command.upgrade(config, "head")
        elif not tables:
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
