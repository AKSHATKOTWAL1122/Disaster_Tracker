"""PostgreSQL and PostGIS (spec 007; design §3–§5). The only module with PostgreSQL-only SQL (rule 12, amendment C5).

Everything else runs unchanged on SQLite and PostgreSQL. The PostGIS geometry columns are made by
migration 0008 as generated columns: the database computes them from `lon`/`lat` and the stored WKB, so
the application never writes them and no code path can leave them out of date (S007-2.2).
"""

from __future__ import annotations

from sqlalchemy import Connection, Engine, text
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.types import UserDefinedType

MIN_SERVER_VERSION = 130000              # PostgreSQL 13 (S007-1.4); generated columns need 12
POSTGIS_TABLES = frozenset({"spatial_ref_sys"})    # PostGIS's own table in the public schema
# (table, column): made by migration 0008 on PostgreSQL only, never by the models (design §3).
GEOMETRY_COLUMNS = frozenset({
    ("locations", "geom"), ("locations", "landmark_geom"), ("admin_areas", "geom"),
    ("map_events", "geom"), ("map_landmarks", "geom"),
})
GEOMETRY_INDEXES = frozenset(f"ix_{table}_{column}" for table, column in GEOMETRY_COLUMNS)


class PostGISProblem(Exception):
    """The server can't hold this database as it is. The message is written for the user."""


class Geometry(UserDefinedType):
    """Lets SQLAlchemy reflect a PostGIS column (Alembic's schema comparison) without warning. Never written."""

    cache_ok = True

    def __init__(self, *args: object) -> None:
        self.args = args

    def get_col_spec(self, **_kw: object) -> str:
        return "geometry"


ischema_names.setdefault("geometry", Geometry)


def is_postgresql(bind: Connection | Engine) -> bool:
    return bind.dialect.name == "postgresql"


def prepare(connection: Connection) -> None:
    """Check the server and enable PostGIS (S007-1.4). Raises PostGISProblem; the caller's transaction is then
    rolled back, so nothing is changed."""
    version = int(connection.execute(text("SHOW server_version_num")).scalar_one())
    if version < MIN_SERVER_VERSION:
        raise PostGISProblem(f"the server runs PostgreSQL {version // 10000}; PostgreSQL 13 or later is needed.")
    if connection.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'postgis'")).first():
        return
    available = connection.execute(
        text("SELECT default_version FROM pg_available_extensions WHERE name = 'postgis'")).scalar()
    database, user = connection.execute(text("SELECT current_database(), current_user")).one()
    if available is None:
        raise PostGISProblem(
            "PostGIS is not installed on this PostgreSQL server. Postgres.app includes it; elsewhere install "
            "the PostGIS package for your PostgreSQL version.")
    try:
        with connection.begin_nested():
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
    except DBAPIError as err:
        raise PostGISProblem(
            f"PostGIS is not enabled in database {database!r}, and user {user!r} may not enable it "
            f"({first_line(err)}). Ask an administrator to run: CREATE EXTENSION postgis; "
            f"in database {database!r}.") from err


def reset_sequences(connection: Connection, tables: list[str]) -> None:
    """After rows were inserted with their own IDs: the next ID of each table is above all of them (S007-4.4)."""
    for table in tables:
        connection.execute(text(
            "SELECT setval(pg_get_serial_sequence(:table, 'id'), max_id) "
            f'FROM (SELECT max(id) AS max_id FROM "{table}") AS m WHERE max_id IS NOT NULL'), {"table": table})


def include_object(obj: object, name: str | None, type_: str, reflected: bool, compare_to: object) -> bool:
    """For Alembic's schema comparison: leave out PostGIS's own table and the geometry columns of migration 0008,
    which the models don't define (design §3)."""
    if type_ == "table":
        return name not in POSTGIS_TABLES
    if type_ == "column":
        return (getattr(getattr(obj, "table", None), "name", None), name) not in GEOMETRY_COLUMNS
    if type_ == "index":
        return name not in GEOMETRY_INDEXES
    return True


def connection_problem(url: URL, err: Exception) -> str:
    """What to tell the user when the server can't be opened (S007-1.3). Never shows the password."""
    host = url.host or url.query.get("host") or "the local socket"
    port = url.port or 5432
    user = url.username or "your login name"
    return (f"can't open PostgreSQL database {url.database!r} on {host}, port {port}, as user {user!r}: "
            f"{first_line(err)}. Check that the server is running (Postgres.app), that the database exists "
            f"(createdb {url.database or 'NAME'}), and the user and password in DT_DATABASE_URL.")


def first_line(err: Exception) -> str:
    original = getattr(err, "orig", None) or err
    lines = [line.strip() for line in str(original).splitlines() if line.strip()]
    return lines[0] if lines else type(original).__name__
