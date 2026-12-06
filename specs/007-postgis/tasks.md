# Spec 007 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Opening a database**: `make_engine` (kinds of database, psycopg, NullPool, UTC), `shown()`,
  the connection message. [S007-1.1, 1.2, 1.3, 1.5, 1.6]
- [x] **T2 PostGIS**: `spatial.py`: the server's version, the extension enabled or the refusal told.
  [S007-1.4]
- [x] **T3 Schema**: migration 0008 (map tables; on PostgreSQL text columns, geometry columns, GiST
  indexes); `LLM_TEXT`; a new PostgreSQL database built by the migrations; `include_object`.
  [S007-2.1, 2.2, 2.3, 2.4]
- [x] **T4 Map tables**: the export fills `map_events` and `map_landmarks` in one transaction.
  [S007-3.1, 3.2, 3.3]
- [x] **T5 `dtrack copy-db`**: copy, value checks, comparison, sequences, output. [S007-4.1–4.5]
- [x] **T6 `dtrack events near`**: `near.py`, `local_distance_km` shared with the gazetteer.
  [S007-5.1, 5.2, 5.3]
- [x] **T7 README**: PostgreSQL with Postgres.app, `copy-db`, QGIS over PostgreSQL, the spatial query.
  [S007-5.4]
- [x] **T8 Tests on PostgreSQL**: `DT_TEST_POSTGRES`, the `postgres` marker, one database per run.
  [S007-6.1]
- [x] **T9 Constitution amendment C5** (rule 12, Tech baseline); roadmap.
- [x] **T10 Verify**: the suite on SQLite and on PostgreSQL, lint, mutations, the server facts (design §2),
  a real `copy-db` of a scratch copy of the data folder's database, the layers in QGIS, then commit.

## Verification (2026-12-06)

- **Tests on SQLite**: 701 offline tests pass; `ruff check` clean. Every S007 criterion is named by a
  test (`tests/test_postgis.py`). The 11 tests marked `postgres` are skipped.
- **Tests on PostgreSQL** (Postgres.app: PostgreSQL 19.0, PostGIS 3.7.0;
  `DT_TEST_POSTGRES=postgresql://localhost/postgres`): all 712 pass, in 106 s. The first run found:
  - psycopg looks the host name up in Python, which the network block refused (design §2).
  - `events.end_date` was still `VARCHAR(10)`. The merge copies a report's raw date into it, so an
    unusual LLM date lost the whole article on PostgreSQL. It is widened like the others (S007-2.3).
  - Two spec 001 tests matched SQLite's wording of a foreign-key error.
  - The password test's URL had no user name, so there was no `user:***@` to see.
- **Mutations**: 30 faults put into the spec 007 code one at a time, run on SQLite: other kinds of
  database or psycopg2 accepted; the password shown; map rows not deleted (either table), a property
  missing, or written in their own transaction; a target holding data, the same database, or a missing
  source file accepted; values not compared; a lost row, an extra row before the first, or hazard types not
  compared; rows matched by position; text keys taken in the database's order; the map tables copied; no
  export after the copy; counts not printed; rejected events listed; the event itself listed; not nearest
  first; landmarks matched by case, or only the first; an event's point used instead of its line; point and
  km unchecked; past not marked; distances unscaled; the map tables not made on SQLite; `postgres` tests not
  skipped. All 30 are caught.
  - The first run caught 25 of 28. No test lost a row or had two landmarks match. Hazard types looked
    impossible to miss, because `init_db` merges them into both databases; the case left is a type the source
    has and `hazards.py` no longer has, now tested.
  - Writing those tests showed the comparison matched rows by position. A missing row was then reported as a
    changed key, and a text key sorted by PostgreSQL's collation would fail a copy that was exact. Rows are
    now matched by key (design §6).
- **Mutations on PostgreSQL**: 8 faults in the PostgreSQL-only code, run against the server: sessions not
  in UTC, sequences not moved, no GiST index, columns not widened, PostGIS not enabled, NUL and length not
  checked, boundaries not made multi. 7 are caught. The length check was missed at first: no test copied a
  value too long for its column, so one does now. `ST_Multi` removed can't be caught on this server:
  PostGIS 3.7 makes a Polygon a MultiPolygon by itself (design §2). The boundary test now checks that all
  12 Polygon boundaries became MultiPolygons.
- **Real data**, in scratch copies and a scratch database `dtrack_verify`, dropped afterwards:
  - The data folder's database (771 boundaries, 456 LLM calls; it is the eval cache) was copied SQLite to
    SQLite (1 s) and SQLite to PostgreSQL (1.5 s), every value read back and matched. A second copy was
    refused (exit 2), and the original's checksum is unchanged.
  - In PostgreSQL, all 771 boundaries became valid MultiPolygons in EPSG:4326. The five layers are in
    `geometry_columns` with GiST indexes, and the sequences continue above the copied IDs.
  - The 22 gold articles were batch-ingested into it from their stored LLM answers (no request; a dummy key)
    with live geocoding: 40 events, 37 mapped. `map_events` and `map_landmarks` equal the two GeoJSON files,
    feature by feature: 36 points and 2 lines, properties and geometries.
  - `events near --landmark "נחל" --km 100` (two Hebrew-named streams) listed 8 events. The README's query,
    with the same name and distance, gave the same 8 in the same order, distances within 0.42%.
  - Copied back, PostgreSQL to SQLite (1406 rows, all matched): `events near` printed the same on both,
    and the exports wrote the same GeoJSON.
- **QGIS** 3.44, headless (PyQGIS), on that database: `map_events` (Point), `map_landmarks` (LineString),
  `admin_areas` (MultiPolygon) and `locations` (Point) open as valid PostGIS layers in EPSG:4326. Then
  `dtrack review --reject 34` took event #33 off the map. Re-reading the same open layer, as a map refresh
  does, showed 35 events without #33; no file was reloaded.
