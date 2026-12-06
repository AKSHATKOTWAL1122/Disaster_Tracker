"""`dtrack copy-db`: every row of one database into another, e.g. SQLite into PostgreSQL (spec 007, R4; design §6).

    open both          each upgraded to the current schema, as any command does (S002-8.1)
    refuse             the target holds data, or is the source                           S007-4.2
    copy               table by table in foreign-key order, IDs kept, one transaction    S007-4.1
    check values       a value the target can't hold is named before it is sent          S007-4.3
    next IDs           on PostgreSQL, each sequence moved past the copied IDs           S007-4.4
    compare            every row read back and compared with the source's; then commit   S007-4.3

The map tables are not copied: they are rebuilt from the copied events by the export that follows.
hazard_types is seeded in both by init_db from hazards.py, and compared, not copied: a row the source has and
hazards.py no longer has is named rather than lost.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, Integer, Table, func, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, DBAPIError
from sqlalchemy.types import String

from disaster_tracker import spatial
from disaster_tracker.db import init_db, make_engine
from disaster_tracker.models import Base

DERIVED = ("map_events", "map_landmarks")          # rebuilt by the export after the copy
SEEDED = ("hazard_types",)                         # filled by init_db in both databases
BATCH = 500


class CopyRefused(Exception):
    """Nothing was copied, because of what the user asked for (exit status 2)."""


class CopyFailed(Exception):
    """A row couldn't be copied exactly. Nothing was kept (exit status 1)."""


@dataclass(frozen=True)
class CopyResult:
    counts: dict[str, int]          # rows copied, per table, in copy order


def source_engine(url: str) -> Engine:
    """The source database. A SQLite file that isn't there is refused before anything is opened: opening it would
    make an empty one (S007-4.2)."""
    try:
        parsed = make_url(url)
    except ArgumentError:
        return make_engine(url)                     # raises DatabaseError with the message for the user
    name = parsed.database
    if parsed.get_backend_name() == "sqlite" and name not in (None, "", ":memory:") and not Path(name).is_file():
        raise CopyRefused(f"there is no SQLite database at {name}.")
    return make_engine(url)


def copied_tables() -> list[Table]:
    """Every table whose rows are copied, parents before children."""
    return [t for t in Base.metadata.sorted_tables if t.name not in DERIVED + SEEDED]


def same_database(a: Engine, b: Engine) -> bool:
    """The same SQLite file, or the same PostgreSQL database on the same server (S007-4.2)."""
    ua, ub = a.url, b.url
    if ua.get_backend_name() != ub.get_backend_name():
        return False
    if ua.get_backend_name() == "sqlite":
        files = [u.database for u in (ua, ub)]
        if any(f in (None, "", ":memory:") for f in files):
            return False
        return Path(files[0]).resolve() == Path(files[1]).resolve()
    return (ua.host or "", ua.port or 5432, ua.database) == (ub.host or "", ub.port or 5432, ub.database)


def _rows(connection: Connection, table: Table) -> Iterator[Mapping[str, Any]]:
    """The table's rows in key order, the same order on every database. Integer keys sort alike everywhere, so
    those rows are streamed; text keys sort by each database's collation, so those (small) tables are sorted here."""
    query = select(table).order_by(*table.primary_key.columns)
    if all(isinstance(c.type, Integer) for c in table.primary_key.columns):
        for row in connection.execution_options(yield_per=BATCH).execute(query):
            yield row._mapping
    else:
        yield from sorted((row._mapping for row in connection.execute(query)), key=lambda r: _key_values(table, r))


def _key_values(table: Table, row: Mapping[str, Any]) -> tuple:
    return tuple(row[c.name] for c in table.primary_key.columns)


def _key(table: Table, row: Mapping[str, Any]) -> str:
    return ", ".join(f"{c.name}={row[c.name]!r}" for c in table.primary_key.columns)


def _comparable(value: Any) -> Any:
    # SQLite gives timestamps back without their time zone; they were written as UTC (models.as_utc).
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return value


def _value_problem(table: Table, row: Mapping[str, Any], postgresql: bool) -> str | None:
    """Why the target would refuse a value, named before it is sent (S007-4.3)."""
    for column in table.columns:
        value = row[column.name]
        if not isinstance(value, str):
            continue
        # The type the target uses: Text (no limit) for the LLM's values on PostgreSQL (models.LLM_TEXT).
        length = column.type.length if isinstance(column.type, String) else None
        if postgresql and length is not None and len(value) > length:
            return f"column {column.name}: {len(value)} characters, and the column holds at most {length}"
        if postgresql and "\x00" in value:
            return f"column {column.name}: a NUL character, which PostgreSQL text can't hold"
    return None


def _insert(target: Connection, table: Table, rows: list[dict[str, Any]], postgresql: bool) -> None:
    for row in rows:
        if (problem := _value_problem(table, row, postgresql)) is not None:
            raise CopyFailed(f"{table.name} row {_key(table, row)}: {problem}. Nothing was copied.")
    try:
        target.execute(insert(table), rows)
    except DBAPIError as err:
        first, last = _key(table, rows[0]), _key(table, rows[-1])
        raise CopyFailed(f"{table.name}, rows {first} to {last}: the target refused them "
                         f"({spatial.first_line(err)}). Nothing was copied.") from err


def _check_empty(target: Connection) -> None:
    held = {t.name: n for t in copied_tables() if (n := target.execute(select(func.count()).select_from(t)).scalar())}
    if held:
        listed = ", ".join(f"{n} in {name}" for name, n in held.items())
        raise CopyRefused(f"the configured database already holds rows ({listed}). Copy only into an empty "
                          f"database: their IDs would collide.")


def _compare(source: Connection, target: Connection, table: Table) -> None:
    """Every row of `table` read back from the target and compared with the source's, matched by key (S007-4.3)."""
    copied = _rows(target, table)
    got = next(copied, None)
    for wanted in _rows(source, table):
        if got is not None and _key_values(table, got) < _key_values(table, wanted):
            break                                                       # got is a row the source hasn't
        if got is None or _key_values(table, got) != _key_values(table, wanted):
            raise CopyFailed(f"{table.name} row {_key(table, wanted)} is missing from the copy. Nothing was kept.")
        for column in table.columns:
            a, b = _comparable(wanted[column.name]), _comparable(got[column.name])
            if a != b:
                raise CopyFailed(f"{table.name} row {_key(table, wanted)}, column {column.name}: {a!r} was copied "
                                 f"as {b!r}. Nothing was kept.")
        got = next(copied, None)
    if got is not None:
        raise CopyFailed(f"{table.name} row {_key(table, got)} is in the copy but not in the source. "
                         f"Nothing was kept.")


def copy_database(source: Engine, target: Engine) -> CopyResult:
    """Copy every row of `source` into the empty database `target`, in one transaction. Raises CopyRefused before
    anything is written, or CopyFailed, after which the target is as it was."""
    if same_database(source, target):
        raise CopyRefused("the source is the configured database itself.")
    init_db(source)
    init_db(target)
    postgresql = spatial.is_postgresql(target)
    counts: dict[str, int] = {}
    with source.connect() as src, target.begin() as dst:
        _check_empty(dst)
        for table in copied_tables():
            counts[table.name] = 0
            batch: list[dict[str, Any]] = []
            for row in _rows(src, table):
                batch.append({name: _comparable(value) for name, value in row.items()})
                if len(batch) == BATCH:
                    _insert(dst, table, batch, postgresql)
                    counts[table.name] += len(batch)
                    batch = []
            if batch:
                _insert(dst, table, batch, postgresql)
                counts[table.name] += len(batch)
        if postgresql:
            spatial.reset_sequences(dst, [t.name for t in copied_tables() if "id" in t.primary_key.columns])
        for table in Base.metadata.sorted_tables:
            if table.name not in DERIVED:
                _compare(src, dst, table)
    return CopyResult(counts)
