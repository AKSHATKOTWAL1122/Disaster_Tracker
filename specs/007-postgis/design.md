# Spec 007 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

New and changed modules. Everything not listed is unchanged and runs on both databases as it is.

```
src/disaster_tracker/
  spatial.py      (new) the only PostgreSQL-only code: server check, PostGIS, sequences, the
                  connection message, what Alembic's comparison leaves out                     R1.3, R1.4, R4.4
  copydb.py       (new) dtrack copy-db: copy, check every value, compare every row              R4
  near.py         (new) dtrack events near: targets, distances                                 R5
  db.py           (changed) make_engine: kinds of database, psycopg, UTC, NullPool; shown();
                  init_db: PostGIS first, a new PostgreSQL database by the migrations          R1, R2.1
  models.py       (changed) MapEvent, MapLandmark; LLM_TEXT for the LLM's country code and date  R2.3, R2.4, R3.1
  migrations/versions/0008_spec007_postgis.py
                  (new) map tables; on PostgreSQL text columns, geometry columns, GiST indexes   R2.2–2.4
  migrations/env.py  (changed) include_object, so autogenerate leaves PostGIS's parts alone
  export.py       (changed) one read gives the files and the map tables' rows, one transaction  R3.1
  gazetteer.py    (changed) local_distance_km(), shared with near.py
  cli.py          (changed) copy-db, events near; the database URL printed without its password  R1.5, R4, R5
tests/conftest.py (changed) DT_TEST_POSTGRES: the database fixtures on PostgreSQL; marker `postgres`   R6
```

New dependency: `psycopg[binary]` 3.3 (LGPL-3.0, used as a library). Its binary wheel bundles libpq 18,
so nothing else is installed. URLs written `postgresql://` are given the psycopg driver.

## 2. What was checked (2026-12-06)

| What | Result | Decision |
|---|---|---|
| A server on this Mac | No PostgreSQL, PostGIS or Docker installed. Homebrew's `postgis` formula would add 134 packages (LLVM, GDAL, Boost, the AWS SDK), several GB; 21 GB were free | Postgres.app (the user installs it): 122 MB, PostgreSQL 18 with PostGIS bundled, Universal build |
| psycopg 3.3.9 | Imports with its bundled libpq (`pq.version()` 180006). It looks the host name up in Python (`socket.getaddrinfo`) and libpq then connects in C, so the offline tests' network block stopped every test on `localhost` | No other driver. The block lets the test server's own host name through (§8); a socket path needs no lookup |
| Migration 0008's first draft on SQLite | Changing `country_code` from VARCHAR(10) to TEXT with Alembic's batch mode rebuilds the table; `DROP TABLE events` then fails, because reports point at it and foreign keys are on | `LLM_TEXT`: TEXT, with String(10) as the SQLite variant. The columns change only on PostgreSQL, which enforces the length; SQLite never did (§3) |
| The server (Postgres.app, 2026-12-06) | PostgreSQL 19.0 (not 18), PostGIS 3.7.0. The login user is a superuser, so the first run enables PostGIS itself | Server 13+ required (`spatial.MIN_SERVER_VERSION`) |
| Its time zone | `TimeZone` is `Asia/Kolkata` (the Mac's). Without `-c TimeZone=UTC`, a timestamp written without a zone was stored 5½ hours off (the UTC test fails) | UTC sessions (§4) |
| Its collation | `en_US.UTF-8`: text sorts by language rules, SQLite by bytes | `copy-db` matches rows by key, text keys sorted in Python (§6) |
| Generated columns | `ST_GeomFromWKB`, `ST_MakePoint`, `ST_SetSRID` and `ST_Multi` are immutable, so PostgreSQL accepts them in `GENERATED ALWAYS AS` | §3 |
| A Polygon into a `MultiPolygon` column | PostGIS 3.7 turns it into a MultiPolygon by itself | `ST_Multi` kept: it costs nothing, and the spec allows older PostGIS |
| Error messages | PostgreSQL says "violates foreign key constraint", SQLite "FOREIGN KEY constraint failed" | Two spec 001 tests that matched SQLite's words match either |
| The suite on it | 712 tests in 106 s (SQLite: 13 s): each test empties 12 tables and opens the database again | Acceptable for a run with a server; SQLite stays the default |

## 3. Data model (migration 0008)

**On both databases**: two tables, `map_events` and `map_landmarks`. One column per GeoJSON property,
named and ordered as the properties are (`LEGACY_PROPERTIES` then `NEW_PROPERTIES`), so a QGIS style or
filter written for the files works on the tables. `id` is the event's ID, without autoincrement: the
rows are a copy of the export, rebuilt each time. `map_events` adds `lon` and `lat`; `map_landmarks`
adds `shape`, the landmark's WKB as stored on its location. No foreign keys, so a rebuild never waits on
the events table.

**On PostgreSQL only**:

| table | column | type | computed from |
|---|---|---|---|
| `locations` | `geom` | `geometry(Point, 4326)` | `ST_SetSRID(ST_MakePoint(lon, lat), 4326)` |
| `locations` | `landmark_geom` | `geometry(Geometry, 4326)` | `ST_GeomFromWKB(geometry, 4326)`; NULL when there is no line |
| `admin_areas` | `geom` | `geometry(MultiPolygon, 4326)` | `ST_Multi(ST_GeomFromWKB(geometry, 4326))` |
| `map_events` | `geom` | `geometry(Point, 4326)` | `ST_SetSRID(ST_MakePoint(lon, lat), 4326)` |
| `map_landmarks` | `geom` | `geometry(Geometry, 4326)` | `ST_GeomFromWKB(shape, 4326)` |

Each is `GENERATED ALWAYS AS (…) STORED`, with a GiST index `ix_<table>_<column>`. The database computes
them whenever a row is written, so they can't fall behind the coordinates, and no Python code writes or
even maps them (D2). A gazetteer's boundaries are polygons or multipolygons (spec 004 keeps only the
polygon parts), so `ST_Multi` gives one geometry type, which QGIS needs for one layer. Landmarks mix lines
and areas; QGIS splits a `Geometry` column into a layer per type.

The LLM's `country_code` and `event_date` (reports, events), the geocode cache's `country_code`, and
`events.end_date` become `text` on PostgreSQL. They were `VARCHAR(10)`: SQLite ignores the length,
PostgreSQL refuses a longer value, so "2025-07-04 to 2025-07-05" would have lost the whole article on
PostgreSQL alone (S007-2.4). Rule 4 says flag, not drop; `checks.py` already flags a date that isn't one.
`end_date` is not the LLM's, but when no report has a full date or a month the merge copies the first
report's date into it (`merge._date_range`); the test suite on PostgreSQL found it. Every other limited
column holds the tool's own values (statuses, OSM types, py3langid's two-letter codes, hazard codes checked
against `hazard_types`).

**The models don't define the PostGIS columns.** Alembic's schema comparison (S002-8.2, the tests and
autogenerate) would otherwise report them as extra. `spatial.include_object` leaves out
`spatial_ref_sys` (PostGIS's own table), the five geometry columns and their indexes. `spatial.Geometry`
lets SQLAlchemy reflect the `geometry` type without a warning; nothing writes through it.

## 4. Opening a database (R1, R2.1; `db.py`, `spatial.py`)

```
make_engine(url)
  not a URL                    -> DatabaseError (exit 2)
  sqlite                       -> as before: the folder made, foreign keys on
  postgresql / +psycopg        -> postgresql+psycopg, NullPool, options "-c TimeZone=UTC"
  postgresql+<other driver>    -> DatabaseError: write postgresql://
  anything else                -> DatabaseError naming the two kinds            S007-1.2
init_db(engine)
  PostgreSQL: spatial.prepare  -> server 13+, PostGIS enabled or enabled now    S007-1.4
  no table (PostGIS's own aside)
    SQLite      -> create_all + stamp head (S002-8.3, as before)
    PostgreSQL  -> every migration                                              S007-2.1
  otherwise as before (stamp spec 001's, then upgrade)
  OperationalError on PostgreSQL -> DatabaseError: host, port, database, user, what to check   S007-1.3
```

**Why the migrations build a PostgreSQL database.** The geometry columns exist only in migration 0008.
If `create_all` built new PostgreSQL databases, the same columns would need a second definition, and the
two could drift. Running eight migrations on an empty database takes under a second.

**PostGIS** (S007-1.4): `pg_extension` says whether it is enabled; `pg_available_extensions` whether the
server has it; then `CREATE EXTENSION IF NOT EXISTS postgis` in a savepoint. PostGIS is not a "trusted"
extension, so only a superuser or the database's owner with rights may create it; a refusal is told as
"ask an administrator to run CREATE EXTENSION postgis". Everything runs in the transaction that upgrades
the schema, so a refusal changes nothing.

**UTC** (S007-1.6): a timestamp the code writes without a zone (tests do; SQLite stores all of them
that way) means UTC. PostgreSQL would read it in the session's time zone, which Postgres.app takes from
the Mac (Asia/Kolkata here). Each connection sets `TimeZone=UTC`.

**NullPool**: a command opens a connection when it needs one and closes it after. A pool would keep
idle connections open in every `dtrack` process, and QGIS, a scheduled fetch and the tests share the
server's limit (100 by default). One connection takes a few milliseconds locally.

**Passwords** (S007-1.5): every URL printed goes through `shown()`
(`render_as_string(hide_password=True)`). libpq's error messages never contain the password.

## 5. The map tables (R3, `export.py`)

`export_geojson` now reads once (`_layers`: the mapped events, their properties, points, lines), and in
one transaction deletes both map tables' rows and inserts the new ones; then it writes the two files as
before. The properties come from the same `_properties()` as the files, so a table row and a feature
can't disagree (S007-3.1, tested property by property).

On PostgreSQL, readers see the old rows until the transaction commits (MVCC), as `os.replace` gives
QGIS the old file or the new. On SQLite the tables are written too: the code is the same on both, and
the offline tests check them. QGIS doesn't use them there.

QGIS (S007-3.2) finds a PostGIS layer through `geometry_columns`, which lists typed geometry columns,
generated ones included. A layer is queried again on every redraw, so a run's changes show without a
reload; *Refresh layer at interval* redraws on a timer.

## 6. Copying a database (R4, `copydb.py`)

```
source_engine(url)       a SQLite path that isn't a file -> refused before opening (it would be created)
same database?           SQLite: the same file; PostgreSQL: host, port and database
init_db(source), init_db(target)      both at the current schema (the source upgraded, as by any command)
target transaction:
  any row in a copied table          -> CopyRefused (exit 2)
  for each table, parents first (articles, hazard_types aside … feed_items):
      rows by primary key, 500 at a time:
         value check: a VARCHAR(n) value too long, or a NUL character, for PostgreSQL -> CopyFailed naming
                      table, row and column (PostgreSQL's own message names neither)
         INSERT with the same IDs; timestamps made UTC-aware first
  PostgreSQL: setval(pg_get_serial_sequence(table, 'id'), max(id))                    S007-4.4
  every table (hazard_types too) read back by primary key and compared with the source, value by value;
  timestamps compared as instants                                                    S007-4.3
commit; export (the map tables and files rebuilt from the copied events)
```

Not copied: `map_events` and `map_landmarks` (derived; rebuilt by the export) and `hazard_types`. Opening a
database merges every hazard type of `hazards.py` into it, so the two agree on those; the comparison still
reads the table, so a hazard type the source has and `hazards.py` no longer has is named, not lost. The generated geometry
columns are not in the models, so they are never sent: PostgreSQL computes them from the copied rows.

Rows are read with `yield_per`, so a large `llm_calls` table is never held in memory at once. The
comparison reads both databases again: what is compared is what the target stored, not what was sent.
Rows are matched by key, not by position, so a lost or extra row is named as one. Integer keys sort the
same on both databases; a text key (`hazard_types.code`) sorts by each database's collation (PostgreSQL's
`en_US.UTF-8` is not SQLite's byte order), so that table is sorted in Python before comparing.

## 7. Events near a place (R5, `near.py`)

| option | measured to |
|---|---|
| `--point LAT,LON` | the point |
| `--event ID` | the event's location's line or area if it has one, else its point; the event itself not listed |
| `--landmark TEXT` | the union of every location with a line or area whose `display_name` contains TEXT (case-folded in Python: SQLite's LIKE ignores case only for ASCII) |

Every event with a point is a candidate, past ones too (marked "past"), except events whose every report
a reviewer rejected: the same rule as the map (S003-6.5). The distance is
`gazetteer.local_distance_km`: both shapes scaled to km around the event's latitude, then Shapely's
planar distance; 0 when an area covers the point. Same Python on both databases, so the same answer.

**Against PostGIS** (S007-5.4). The README's query measures on the WGS 84 ellipsoid (`geography`). The
flat projection takes the east-west scale at the event's latitude for the whole shape, and fixed km per
degree of latitude (110.574). Over 50 km in India the two differ by well under 1%; at 60° north the
east-west error over 50 km reaches about 1.4%. The test compares them on the Assam data.

## 8. Tests on PostgreSQL (R6)

`DT_TEST_POSTGRES` names a server (e.g. `postgresql://localhost/postgres`). It is read when conftest is
imported, before the autouse fixture clears `DT_*` variables. The network block lets a lookup of that
server's host name through (psycopg resolves it in Python) and still refuses every other. Then:

- `postgres_database` (session): `CREATE DATABASE dtrack_test_<pid>`, dropped `WITH (FORCE)` at the end.
- `database_url` (each test): the run's database, `TRUNCATE … RESTART IDENTITY CASCADE` on every table, and
  `init_db` again for the hazard types. IDs restart at 1, as in a new SQLite file.
- `sessions` and `cli_settings` take `database_url`, so every test that used a temporary SQLite file runs on
  PostgreSQL. Tests that make their own SQLite files (migrations from old SQLite databases, the eval
  database) stay on SQLite.
- Tests marked `postgres` (PostGIS columns, the README query, refusals by the server) are skipped without it.

`uv run pytest` alone still needs no server (rule 10).

## 9. Known differences between the databases

| Difference | Effect | Handling |
|---|---|---|
| A NUL character (U+0000) in text | SQLite stores it; PostgreSQL text can't | An article holding one fails to save on PostgreSQL (counted as a failure, never half-saved; rule 11); `copy-db` names it. Pages with one haven't been seen |
| A deleted event's ID | SQLite gives it to the next event (roadmap, from 005); PostgreSQL's sequence never goes back | After `copy-db`, the sequence starts after the highest *copied* ID, so IDs deleted above it in SQLite can come back once |
| Two commands writing at once | SQLite makes one wait; PostgreSQL lets both run | The same unique keys guard both (fingerprint, OSM object, feed URL); a clash fails one item, which the next run repeats. `dtrack fetch` still runs one at a time per data folder |

## 10. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | SQLite stays the default; PostgreSQL is chosen with `DT_DATABASE_URL` | A person trying the tool, and the offline tests, need no server (rule 10) |
| D2 | PostGIS columns are generated by the database, not written by Python | They can't be forgotten or go stale; the Python code stays the same on both databases |
| D3 | WKB columns kept as the source of the geometries | Shapely reads them on both databases; spec 004's lookups don't change (spec 004 D4) |
| D4 | The map layers as tables filled by the export, not SQL views | The properties come from Python (the counted reports, the gazetteer's names, the review status); a view would be a second definition of them in SQL |
| D5 | A new PostgreSQL database built by the migrations | One definition of the geometry columns (§4) |
| D6 | `events near` in Python on both databases; PostGIS SQL in the README, tested to agree | One answer whichever database; the SQL is for QGIS and psql users |
| D7 | `copy-db` only into an empty database, compared row by row before committing | IDs are kept, so merging two databases would collide; a copy that differs must not be kept |
| D8 | psycopg 3 | Maintained; its binary wheel needs no system libpq |
| D9 | `LLM_TEXT` rather than widening columns on SQLite | SQLite ignores lengths; widening would rebuild `events`, which its foreign keys forbid inside the migration's transaction |
| D10 | NullPool and UTC sessions on PostgreSQL | §4 |
