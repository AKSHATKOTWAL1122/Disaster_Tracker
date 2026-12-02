"""Engine, table creation and hazard seeding (spec 001, R4 and R5.2)."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.hazards import HAZARDS
from disaster_tracker.models import Base, HazardType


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


def init_db(engine: Engine) -> None:
    """Create any missing tables and bring hazard_types in line with hazards.py. Safe to repeat."""
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        for h in HAZARDS.values():
            session.merge(HazardType(**asdict(h)))


def session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False: objects stay readable after the transaction ends,
    # e.g. for printing results.
    return sessionmaker(engine, expire_on_commit=False)
