# Spec 007: PostgreSQL + PostGIS

**Status:** Done · **Depends on:** 001–006, 010, 011 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Since spec 001 the data has lived in one SQLite file, and the map in two GeoJSON files rebuilt after
every run. That was chosen so every spec could be tested without a server (constitution rule 12), and
the code was kept free of SQLite-only SQL so that this move would be "a configuration change plus
geometry columns".

Three things now need more than a file. A scheduled `dtrack fetch` (spec 006) changes the data every
hour, but QGIS shows a GeoJSON layer as it was when the file was read. Questions such as "which events
lie within 50 km of the Brahmaputra" need spatial SQL that SQLite doesn't have. And a person who
wants to look at the gazetteer's boundaries, or join events with their own layers, needs them in a
spatial database QGIS can open.

The user runs PostgreSQL with Postgres.app (PostgreSQL 19 with PostGIS 3.7 bundled). SQLite stays: it needs
no server, the offline tests use it, and a person trying the tool needs nothing installed.

## Goal

Setting `DT_DATABASE_URL` to a PostgreSQL database moves everything there with no other change: the
same tables, the same behaviour, and the same answers. On PostgreSQL the points, landmark lines and
boundaries are also PostGIS geometry columns that the database keeps up to date itself, and the two map
layers are tables QGIS reads directly. `dtrack copy-db` moves an existing SQLite database across, checked
row by row. `dtrack events near` finds events within a distance of a point, an event or a river, on either
database. The whole offline test suite runs on both.

## User stories

- As a **district emergency officer**, my QGIS project shows the events a scheduled fetch saved an hour
  ago without anyone reloading a file.
- As an **analyst**, I ask "which floods were within 50 km of the Brahmaputra" in one command, or in SQL in
  QGIS, and get the same events either way.
- As the **person who has used the tool for weeks**, I move my SQLite database to PostgreSQL with one
  command, and I am told it arrived complete before anything is committed.
- As a **person trying the tool**, I still need nothing but Python: SQLite is the default.
- As the **developer**, I run the same tests against both databases, so code that works only on SQLite
  shows up at once.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Installing, starting or backing up the PostgreSQL server | not planned: Postgres.app; the README says how |
| Doing the tool's own spatial work in SQL (gazetteer lookups, merge distances) | not planned: Shapely gives the same answers on both databases (spec 004 D4) |
| Editing events in QGIS | not planned: the map tables are rebuilt by every run; use `dtrack review` and `dtrack events` |
| Copying into a database that already holds data (merging two databases) | not planned: their IDs collide |
| A foreign key from `reports.llm_call_id` (spec 002 D6), JSONB for flags (spec 003 D5) | parked |
| SQLite giving a deleted event's ID to a new one (roadmap, from 005) | stays for SQLite; PostgreSQL never reuses an ID |
| MySQL, SpatiaLite and other databases | not planned |

## Supersedes

None. On SQLite every command works as before. S002-8.3 ("a new database is created at the current
schema") holds on PostgreSQL too; it is reached by running the migrations (S007-2.1).

## Requirements and acceptance criteria

### R1: Choosing and opening the database

- **S007-1.1** WHEN `DT_DATABASE_URL` is a PostgreSQL URL (`postgresql://…` or `postgresql+psycopg://…`),
  THE SYSTEM SHALL keep all its data in that database, and every command SHALL behave as it does on SQLite.
  Without `DT_DATABASE_URL`, THE SYSTEM SHALL use the SQLite file as before.
- **S007-1.2** IF `DT_DATABASE_URL` names another kind of database, THEN every command SHALL exit with
  status 2 and a message naming the two kinds it supports.
- **S007-1.3** IF the PostgreSQL server can't be reached, refuses the login, or has no such database, THEN
  every command SHALL exit with status 2, without a traceback, and a message that names the host, port,
  database and user and says what to check.
- **S007-1.4** WHEN THE SYSTEM opens a PostgreSQL database, THE SYSTEM SHALL enable the PostGIS extension if
  it is not enabled. IF the server has no PostGIS, the user may not enable it, or the server is older than
  PostgreSQL 13, THEN THE SYSTEM SHALL change nothing and exit with status 2 and a message saying what is
  needed.
- **S007-1.5** No command SHALL print or log a database password. A database URL SHALL always be shown with
  its password hidden.
- **S007-1.6** Every PostgreSQL session SHALL work in UTC, so a timestamp written without a time zone is
  stored as UTC, as on SQLite, and every timestamp keeps its instant.

### R2: The schema on PostgreSQL

- **S007-2.1** WHEN THE SYSTEM opens an empty PostgreSQL database, THE SYSTEM SHALL build the schema by
  running every migration, so that the migrations are the only definition of the PostGIS columns. The
  result SHALL match the models, as on SQLite (S002-8.2).
- **S007-2.2** On PostgreSQL, the database SHALL compute these geometry columns (SRID 4326) from the stored
  values, each with a spatial (GiST) index, so no code path can leave them out of date:
  `locations.geom` (the point), `locations.landmark_geom` (the landmark's line or area, S004-6.1; NULL if
  none), `admin_areas.geom` (the boundary, as a MultiPolygon), `map_events.geom` and `map_landmarks.geom`.
- **S007-2.3** WHEN THE SYSTEM opens a database made by spec 011, THE SYSTEM SHALL upgrade it in place and
  keep every row. It gains the tables `map_events` and `map_landmarks`. The `country_code` and `event_date`
  of reports and events, the `end_date` of events, and the `country_code` of the geocode cache, become text
  of any length.
- **S007-2.4** Values the LLM gives SHALL be stored whatever their length, on both databases: a country code
  or a date that SQLite stores SHALL NOT make PostgreSQL refuse the article (rule 4: flag, don't drop).

### R3: The map layers in the database

- **S007-3.1** WHEN THE SYSTEM exports the map (every command that writes the GeoJSON layers, S001-7.1,
  S004-6.3), THE SYSTEM SHALL also write them to the tables `map_events`, one row per feature of
  `disaster_events.geojson`, and `map_landmarks`, one row per feature of `disaster_landmarks.geojson`. Each
  table SHALL have one column per property, with the same names and the same values as the features, and
  the event ID as its key. All their rows SHALL be replaced in one transaction, so a reader sees the old
  layers or the new ones, never a mix.
- **S007-3.2** On PostgreSQL, `map_events`, `map_landmarks`, `locations` and `admin_areas` SHALL be listed
  with their geometry type and SRID in PostGIS's `geometry_columns`, so QGIS can add them as layers through
  a PostgreSQL connection. A run that changes the data SHALL change what QGIS shows at its next refresh,
  with no file to reload.
- **S007-3.3** The GeoJSON files SHALL still be written, unchanged (S001-7, S004-6.3).

### R4: Copying a database

- **S007-4.1** WHEN the user runs `dtrack copy-db --from URL`, THE SYSTEM SHALL copy every row of every table
  of that database into the configured one (`DT_DATABASE_URL`), keeping every ID, in one transaction, and
  then rebuild the map layers. The source SHALL be opened like any database: upgraded to the current schema
  first (S002-8.1). Either database may be SQLite or PostgreSQL.
- **S007-4.2** IF the configured database already holds an article, report, event, location, LLM call,
  cached geocode, boundary, feed item or source run, or the source and the configured database are the same,
  or the source is a SQLite file that doesn't exist, THEN THE SYSTEM SHALL copy nothing, create nothing, and
  exit with status 2.
- **S007-4.3** Before committing, THE SYSTEM SHALL read every copied row back and compare it with the source
  row. A timestamp SHALL keep its instant (SQLite stores UTC without a time zone). IF a row differs or a value
  is refused, THEN nothing SHALL be kept, and THE SYSTEM SHALL exit with status 1 and name the table, the row
  and the column.
- **S007-4.4** After a copy into PostgreSQL, a new row in any table SHALL get an ID above every copied one.
- **S007-4.5** THE SYSTEM SHALL print both databases (passwords hidden, S007-1.5) and each table's row count.

### R5: Events near a place

- **S007-5.1** WHEN the user runs `dtrack events near --km N` with exactly one of `--point LAT,LON`,
  `--event ID` or `--landmark TEXT`, THE SYSTEM SHALL list every event that has a point within N km, nearest
  first, with its distance, ID, hazard, place, date, and whether it is current. Events whose every report a
  reviewer rejected (S003-6.5) SHALL NOT be listed. It SHALL work alike on SQLite and PostgreSQL.
- **S007-5.2** `--landmark TEXT` SHALL measure to the nearest of the roads, rivers and sites with a line or
  area (S004-6.1) whose name contains TEXT, in any case, and THE SYSTEM SHALL print which ones matched.
  `--event ID` SHALL measure to that event's line or area if it has one, else to its point, and SHALL NOT
  list the event itself. A point inside an area is 0 km from it.
- **S007-5.3** IF no landmark matches, the event doesn't exist or has no point, N is not a number above 0, the
  point is not a latitude and longitude, or not exactly one of the three options is given, THEN THE SYSTEM
  SHALL exit with status 2 and a message.
- **S007-5.4** On PostgreSQL, the spatial SQL the README gives for "events within N km of a landmark" SHALL
  list the same events as `dtrack events near --landmark`, with distances that agree within 1%.

### R6: Tests on both databases

- **S007-6.1** WHEN `DT_TEST_POSTGRES` names a PostgreSQL server, the offline test suite SHALL run its
  database tests on a PostgreSQL database it creates there, empties between tests and drops at the end, and
  the tests marked `postgres` SHALL run. Without it, those tests SHALL be skipped and the suite SHALL use
  SQLite and need no server.
