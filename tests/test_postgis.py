"""Spec 007: PostgreSQL + PostGIS.

Tests without a marker run on the test's database: SQLite, or PostgreSQL when DT_TEST_POSTGRES is set (S007-6.1).
Tests marked `postgres` need that server and are skipped without it.
"""

from __future__ import annotations

import getpass
import io
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import shapely
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from conftest import (
    ASSAM_EVENTS,
    ASSAM_HITS,
    ASSAM_PUBLISHED,
    ASSAM_TEXT,
    POSTGRES,
    FakeExtractor,
    FakeGeometry,
    FakeSearch,
    create_postgres_database,
    drop_postgres_database,
    hit,
    load_assam_gazetteer,
    make_event,
)
from disaster_tracker import copydb, spatial
from disaster_tracker import export as export_module
from disaster_tracker.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, main
from disaster_tracker.config import load_settings
from disaster_tracker.db import DatabaseError, alembic_config, init_db, make_engine, session_factory, shown
from disaster_tracker.export import LEGACY_PROPERTIES, NEW_PROPERTIES, export_geojson
from disaster_tracker.gazetteer import Gazetteer
from disaster_tracker.geocache import CachedSearch
from disaster_tracker.locate import Locator
from disaster_tracker.models import (
    AdminArea,
    Article,
    Base,
    Event,
    FeedItem,
    GeocodeCacheEntry,
    HazardType,
    LLMCall,
    Location,
    MapEvent,
    MapLandmark,
    Report,
    SourceRun,
    as_utc,
)
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.review import REJECTED, decide

PROPERTIES = list(LEGACY_PROPERTIES + NEW_PROPERTIES)
README = Path(__file__).parent.parent / "README.md"

# The Brahmaputra as a landmark relation with a line through Assam; its hit is on the line.
RIVER = make_event(event_type="flood", place=None, landmark="Brahmaputra", district="Morigaon", date="2025-06-20",
                   deaths=None, displaced=3000, summary="The Brahmaputra flooded villages in Morigaon.")
RIVER_LINE = {("relation", 900): {"type": "LineString", "coordinates": [[90.5, 26.1], [92.3, 26.3], [94.6, 27.2]]}}
RIVER_HITS = {**ASSAM_HITS, "Brahmaputra": [{
    **hit(26.3, 92.3, cls="waterway", typ="river", osm_type="relation", osm_id=900, name="Brahmaputra, Assam, India"),
    "place_rank": 19, "addresstype": "river"}]}
# Event IDs after ingest(sessions, ASSAM_EVENTS + [RIVER]): 1 Dhemaji, 2 Morigaon, 3 Haflong, 4 the river.
DHEMAJI, MORIGAON, HAFLONG, RIVER_ID = 1, 2, 3, 4


def ingest(sessions, events, *, text=ASSAM_TEXT, hits=RIVER_HITS, search=None, gazetteer=False):
    locator = Locator(Gazetteer(sessions) if gazetteer else None, FakeGeometry(RIVER_LINE), sessions)
    return ingest_article(sessions, text, extractor=FakeExtractor(events), search=search or FakeSearch(hits),
                          locator=locator,
                          meta=ArticleMeta(url="https://news.example/assam", published_on=ASSAM_PUBLISHED))


def assam_with_river(sessions):
    ingest(sessions, [*ASSAM_EVENTS, RIVER])


def run(argv, cli_settings, capsys) -> tuple[int, str, str]:
    code = main(argv, settings=cli_settings)
    out, err = capsys.readouterr()
    return code, out, err


def rows(engine, table) -> list[tuple]:
    """Every row of a table, by primary key, timestamps as UTC instants."""
    with engine.connect() as c:
        return [tuple(copydb._comparable(v) for v in r)
                for r in c.execute(select(table).order_by(*table.primary_key.columns))]


# ----------------------------------------------------------------------------- R1 ----

def test_without_a_database_url_the_sqlite_file_is_used(tmp_path, capsys):
    """S007-1.1: no DT_DATABASE_URL: the SQLite file in the data folder, as before."""
    settings = load_settings(env={"DT_DATA_DIR": str(tmp_path / "data")})
    assert settings.database_url == f"sqlite:///{tmp_path / 'data' / 'disaster_tracker.db'}"
    assert main(["export"], settings=settings) == EXIT_OK
    assert (tmp_path / "data" / "disaster_tracker.db").exists()


def test_a_postgresql_url_gets_psycopg_and_keeps_no_idle_connection():
    """S007-1.1: postgresql:// is talked to with psycopg 3; no pool keeps connections open. No connection made."""
    for url in ("postgresql://u@db.example/x", "postgresql+psycopg://u@db.example/x"):
        engine = make_engine(url)
        assert engine.url.drivername == "postgresql+psycopg" and isinstance(engine.pool, NullPool)


def test_every_command_runs_on_the_tests_database(cli_settings, sessions, capsys, monkeypatch):
    """S007-1.1: ingest, merge, events, review and export work alike on SQLite and PostgreSQL (DT_TEST_POSTGRES)."""
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest", "-", "--published", "2025-07-05"], settings=cli_settings,
                extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    for argv in (["merge"], ["events"], ["events", "show", "1"], ["review"], ["export"]):
        assert main(argv, settings=cli_settings) == EXIT_OK, argv
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Event)) == 3
        assert s.scalar(select(func.count()).select_from(MapEvent)) == 3
    capsys.readouterr()


@pytest.mark.parametrize("url", ["mysql://user:pw-123@db.example/tracker", "oracle://u:pw-123@h/x"])
def test_other_kinds_of_database_are_refused(url, tmp_path, capsys):
    """S007-1.2, 1.5: another kind of database: exit 2, naming the two supported kinds; the password not shown."""
    settings = load_settings(env={"DT_DATABASE_URL": url, "DT_DATA_DIR": str(tmp_path)})
    code = main(["export"], settings=settings)
    err = capsys.readouterr().err
    assert code == EXIT_USAGE and "SQLite" in err and "PostgreSQL" in err and "pw-123" not in err


@pytest.mark.parametrize("url", ["not a url", "postgresql+psycopg2://u:pw-123@h/x"])
def test_a_url_that_is_not_usable_is_refused(url, tmp_path, capsys):
    """S007-1.2: not a URL, or another PostgreSQL driver: exit 2 with a message, no traceback."""
    settings = load_settings(env={"DT_DATABASE_URL": url, "DT_DATA_DIR": str(tmp_path)})
    code = main(["export"], settings=settings)
    err = capsys.readouterr().err
    assert code == EXIT_USAGE and err.startswith("error:") and "pw-123" not in err and "Traceback" not in err


def test_an_unreachable_server_gives_a_plain_message(tmp_path, capsys):
    """S007-1.3, 1.5: no server at the socket: exit 2; host, port, database and user named; no password or traceback."""
    url = "postgresql://dtrack:pw-123@/tracker?host=/nonexistent-dtrack-socket"
    settings = load_settings(env={"DT_DATABASE_URL": url, "DT_DATA_DIR": str(tmp_path)})
    code = main(["export"], settings=settings)
    err = capsys.readouterr().err
    assert code == EXIT_USAGE
    for part in ("'tracker'", "/nonexistent-dtrack-socket", "5432", "'dtrack'", "Postgres.app", "createdb tracker"):
        assert part in err, part
    assert "pw-123" not in err and "Traceback" not in err


def test_urls_are_shown_without_their_password():
    """S007-1.5: a URL as the tool prints it."""
    assert shown("postgresql://ana:pw-123@db.example:5433/tracker") == "postgresql://ana:***@db.example:5433/tracker"
    assert shown("sqlite:///data/disaster_tracker.db") == "sqlite:///data/disaster_tracker.db"
    assert shown("not a url") == "(not a database URL)"


class FakeServer:
    """Enough of a SQLAlchemy Connection for spatial.prepare: answers by the SQL it is given."""

    def __init__(self, version=180000, enabled=False, available="3.6.1", may_create=True):
        self.version, self.enabled, self.available, self.may_create = version, enabled, available, may_create
        self.statements: list[str] = []

    def execute(self, clause, *_args):
        sql = str(clause)
        self.statements.append(sql)
        if "CREATE EXTENSION" in sql and not self.may_create:
            from sqlalchemy.exc import ProgrammingError
            raise ProgrammingError(sql, {}, Exception('permission denied to create extension "postgis"'))
        answer = {"server_version_num": self.version, "pg_extension": 1 if self.enabled else None,
                  "pg_available_extensions": self.available, "current_database": ("tracker", "ana")}
        return _Result(next((v for k, v in answer.items() if k in sql), None))

    def begin_nested(self):
        from contextlib import nullcontext
        return nullcontext()


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value

    def scalar(self):
        return self.value

    def first(self):
        return self.value

    def one(self):
        return self.value


def test_postgis_is_enabled_when_missing_and_the_server_is_checked():
    """S007-1.4: an enabled PostGIS is left alone; a missing one is enabled; old servers and refusals are named."""
    enabled = FakeServer(enabled=True)
    spatial.prepare(enabled)
    assert not any("CREATE EXTENSION" in s for s in enabled.statements)
    missing = FakeServer()
    spatial.prepare(missing)
    assert any("CREATE EXTENSION IF NOT EXISTS postgis" in s for s in missing.statements)

    with pytest.raises(spatial.PostGISProblem, match="PostgreSQL 12; PostgreSQL 13 or later"):
        spatial.prepare(FakeServer(version=120017))
    with pytest.raises(spatial.PostGISProblem, match="not installed on this PostgreSQL server"):
        spatial.prepare(FakeServer(available=None))
    with pytest.raises(spatial.PostGISProblem, match="user 'ana' may not enable it .*CREATE EXTENSION postgis"):
        spatial.prepare(FakeServer(may_create=False))


@pytest.mark.postgres
def test_a_new_postgresql_database_gets_postgis(tmp_path):
    """S007-1.4: the first run enables PostGIS in a new database."""
    name = f"dtrack_test_new_{os.getpid()}"
    url = create_postgres_database(name)
    try:
        engine = make_engine(url)
        init_db(engine)
        with engine.connect() as c:
            assert c.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'postgis'")).scalar()
    finally:
        drop_postgres_database(name)


@pytest.mark.postgres
def test_a_user_who_may_not_enable_postgis_is_told_and_nothing_is_made():
    """S007-1.4: a user without the right to create PostGIS: exit-2 message naming the database and user; no table."""
    name, role = f"dtrack_test_role_{os.getpid()}", f"dtrack_limited_{os.getpid()}"
    from conftest import postgres_admin

    url = create_postgres_database(name)
    admin = postgres_admin()
    with admin.connect() as c:
        c.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        c.execute(text(f'CREATE ROLE "{role}" LOGIN'))
    try:
        limited = make_engine(make_url(url).set(username=role, password=None).render_as_string(hide_password=False))
        with pytest.raises(DatabaseError, match=f"user '{role}' may not enable it"):
            init_db(limited)
        with make_engine(url).connect() as c:
            assert set(inspect(c).get_table_names()) == set()
    finally:
        drop_postgres_database(name)
        with admin.connect() as c:
            c.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        admin.dispose()


@pytest.mark.postgres
def test_postgresql_sessions_work_in_utc(sessions, database_url):
    """S007-1.6: the session's time zone is UTC; a timestamp without a zone is stored as UTC and keeps its instant."""
    engine = make_engine(database_url)
    with engine.connect() as c:
        assert c.execute(text("SELECT current_setting('TimeZone')")).scalar() == "UTC"
    with sessions.begin() as s:
        s.add(Article(text="t", fingerprint="f", ingested_at=datetime(2026, 12, 5, 10, 0)))     # no zone
    with sessions() as s:
        assert s.scalar(select(Article.ingested_at)) == datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    with engine.connect() as c:                                                   # what another reader sees
        assert c.execute(text("SELECT ingested_at AT TIME ZONE 'UTC' FROM articles")).scalar() == \
            datetime(2026, 12, 5, 10, 0)


# ----------------------------------------------------------------------------- R2 ----

@pytest.mark.postgres
def test_a_new_postgresql_database_is_built_by_the_migrations_and_matches_the_models():
    """S007-2.1: an empty database gets every migration (stamped at head), matching the models; down and up again."""
    name = f"dtrack_test_schema_{os.getpid()}"
    url = create_postgres_database(name)
    try:
        engine = make_engine(url)
        init_db(engine)
        with engine.connect() as c:
            context = MigrationContext.configure(c, opts={"include_object": spatial.include_object})
            assert context.get_current_revision() == "0008"
            assert compare_metadata(context, Base.metadata) == []
            tables = set(inspect(c).get_table_names())
        assert tables == {t.name for t in Base.metadata.sorted_tables} | {"alembic_version", "spatial_ref_sys"}
        with engine.begin() as c:
            command.downgrade(alembic_config(c), "base")
            assert set(inspect(c).get_table_names()) == {"alembic_version", "spatial_ref_sys"}
            command.upgrade(alembic_config(c), "head")
        with engine.connect() as c:
            context = MigrationContext.configure(c, opts={"include_object": spatial.include_object})
            assert compare_metadata(context, Base.metadata) == []
    finally:
        drop_postgres_database(name)


@pytest.mark.postgres
def test_the_geometry_columns_are_computed_by_the_database(sessions, database_url, tmp_path):
    """S007-2.2: points, the river's line, boundaries and both map layers as PostGIS geometries, kept up to date."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    ingest(sessions, [*ASSAM_EVENTS, RIVER], gazetteer=True)
    export_geojson(sessions, tmp_path / "e.geojson", tmp_path / "l.geojson")
    engine = make_engine(database_url)
    with engine.begin() as c:
        def one(sql):
            return c.execute(text(sql)).one()

        assert one("SELECT ST_AsText(geom), ST_SRID(geom) FROM locations WHERE osm_id = 101") == ("POINT(94.58 27.48)",
                                                                                                  4326)
        assert one("SELECT GeometryType(landmark_geom) FROM locations WHERE osm_id = 900") == ("LINESTRING",)
        assert one("SELECT count(*) FROM locations WHERE osm_id <> 900 AND landmark_geom IS NOT NULL") == (0,)
        stored, multi = one("SELECT count(*) FILTER (WHERE GeometryType(ST_GeomFromWKB(geometry)) = 'POLYGON'), "
                            "count(*) FILTER (WHERE GeometryType(geom) = 'MULTIPOLYGON' AND ST_SRID(geom) = 4326 AND "
                            "ST_Equals(geom, ST_GeomFromWKB(geometry, 4326))) FROM admin_areas")
        assert stored == multi == 12                     # the test boundaries are Polygons; the column has one type
        assert one("SELECT count(*) FROM map_events WHERE ST_X(geom) <> lon OR ST_Y(geom) <> lat") == (0,)
        assert one("SELECT ST_AsText(geom) FROM map_landmarks") == ("LINESTRING(90.5 26.1,92.3 26.3,94.6 27.2)",)
        c.execute(update(Location).where(Location.osm_id == 101).values(lat=27.5))            # the point moves
        assert one("SELECT ST_Y(geom) FROM locations WHERE osm_id = 101") == (27.5,)
        indexes = {r[0] for r in c.execute(text(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexdef ILIKE '%USING gist%'"))}
    assert indexes >= spatial.GEOMETRY_INDEXES


def test_a_spec011_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S007-2.3: a spec 011 database (revision 0007) gains the map tables; its rows are kept."""
    from test_migrations import make_spec001_database, revision, schema_differences

    engine = make_spec001_database(tmp_path / "old.db")
    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
        command.upgrade(alembic_config(connection), "0007")
        connection.execute(text(
            "INSERT INTO geocode_cache (id, geocoder, query, query_key, country_code, hits, fetched_at) "
            "VALUES (3, 'nominatim', 'Dhemaji', 'dhemaji', 'in', '[]', '2026-12-05 10:00:00')"))
    assert "map_events" not in inspect(engine).get_table_names()

    init_db(engine)

    assert revision(engine) == "0008" and schema_differences(engine) == []
    assert {"map_events", "map_landmarks"} <= set(inspect(engine).get_table_names())
    with session_factory(engine)() as s:
        assert s.scalars(select(Article)).one().text == "Floods in Dhemaji"
        assert s.scalars(select(Report)).one().deaths is None
        assert (s.scalars(select(GeocodeCacheEntry)).one().query, s.scalar(select(func.count(MapEvent.id)))) == (
            "Dhemaji", 0)


def test_long_values_from_the_llm_are_stored_on_either_database(sessions):
    """S007-2.4: a country code and a date longer than 10 characters are kept, with the geocode cached; not refused."""
    odd = make_event(country_code="republic-of-india", date="2025-07-04 to 2025-07-05")
    search = CachedSearch(FakeSearch(ASSAM_HITS), sessions)
    result = ingest(sessions, [odd], search=search)
    assert not result.duplicate
    with sessions() as s:
        report = s.scalars(select(Report)).one()
        assert (report.country_code, report.event_date) == ("republic-of-india", "2025-07-04 to 2025-07-05")
        assert s.scalars(select(Event)).one().event_date == "2025-07-04 to 2025-07-05"
        assert "republic-of-india" in set(s.scalars(select(GeocodeCacheEntry.country_code)))


# ----------------------------------------------------------------------------- R3 ----

def test_the_map_tables_hold_the_same_features_as_the_geojson_files(sessions, tmp_path):
    """S007-3.1, S007-3.3: one row per feature of each layer: same names, order and values; the files as before."""
    assam_with_river(sessions)
    points_path, lines_path = tmp_path / "e.geojson", tmp_path / "l.geojson"
    assert export_geojson(sessions, points_path, lines_path) == 4
    points = json.loads(points_path.read_text(encoding="utf-8"))["features"]
    lines = json.loads(lines_path.read_text(encoding="utf-8"))["features"]
    assert [c.name for c in MapEvent.__table__.columns] == [*PROPERTIES, "lon", "lat"]
    assert [c.name for c in MapLandmark.__table__.columns] == [*PROPERTIES, "shape"]
    with sessions() as s:
        point_rows = list(s.scalars(select(MapEvent).order_by(MapEvent.id)))
        line_rows = list(s.scalars(select(MapLandmark).order_by(MapLandmark.id)))
    assert [{p: getattr(r, p) for p in PROPERTIES} for r in point_rows] == [f["properties"] for f in points]
    assert [[r.lon, r.lat] for r in point_rows] == [f["geometry"]["coordinates"] for f in points]
    assert [{p: getattr(r, p) for p in PROPERTIES} for r in line_rows] == [f["properties"] for f in lines]
    assert [json.loads(shapely.to_geojson(shapely.from_wkb(r.shape))) for r in line_rows] == [
        f["geometry"] for f in lines]
    assert [f["properties"]["id"] for f in lines] == [RIVER_ID]


def test_the_map_tables_are_replaced_on_every_export(sessions, tmp_path):
    """S007-3.1: a rejected event leaves both tables at the next export; nothing is left over."""
    assam_with_river(sessions)
    export_geojson(sessions, tmp_path / "e.geojson", tmp_path / "l.geojson")
    with sessions() as s:
        river_reports = list(s.scalars(select(Report.id).where(Report.event_id == RIVER_ID)))
    decide(sessions, dict.fromkeys(river_reports, REJECTED))
    export_geojson(sessions, tmp_path / "e.geojson", tmp_path / "l.geojson")
    with sessions() as s:
        assert list(s.scalars(select(MapEvent.id).order_by(MapEvent.id))) == [DHEMAJI, MORIGAON, HAFLONG]
        assert list(s.scalars(select(MapLandmark.id))) == []


def test_a_failed_export_leaves_the_old_map_tables(sessions, tmp_path, monkeypatch):
    """S007-3.1: the tables change in one transaction: a failure while writing keeps the old rows, never a mix."""
    assam_with_river(sessions)
    export_geojson(sessions, tmp_path / "e.geojson", tmp_path / "l.geojson")
    ingest(sessions, [make_event(place="Haflong", district="Dima Hasao", deaths=9)], text=ASSAM_TEXT + " More.")
    real_insert = export_module.insert

    def failing_insert(table):
        if table is MapLandmark:
            raise RuntimeError("disk full")
        return real_insert(table)

    monkeypatch.setattr(export_module, "insert", failing_insert)
    with pytest.raises(RuntimeError, match="disk full"):
        export_geojson(sessions, tmp_path / "e.geojson", tmp_path / "l.geojson")
    with sessions() as s:
        assert list(s.scalars(select(MapEvent.id).order_by(MapEvent.id))) == [1, 2, 3, 4]
        assert list(s.scalars(select(MapLandmark.id))) == [RIVER_ID]


@pytest.mark.postgres
def test_qgis_finds_the_layers_and_sees_each_run_without_a_file(cli_settings, sessions, database_url, capsys,
                                                                 monkeypatch):
    """S007-3.2: geometry_columns lists the five layers with their type and SRID; a new run shows on the next read."""
    engine = make_engine(database_url)
    with engine.connect() as c:
        listed = set(c.execute(text("SELECT f_table_name, f_geometry_column, type, srid FROM geometry_columns")))
    assert listed == {("locations", "geom", "POINT", 4326), ("locations", "landmark_geom", "GEOMETRY", 4326),
                      ("admin_areas", "geom", "MULTIPOLYGON", 4326), ("map_events", "geom", "POINT", 4326),
                      ("map_landmarks", "geom", "GEOMETRY", 4326)}
    with engine.connect() as c:                      # as QGIS asks: key, geometry, properties
        assert c.execute(text("SELECT count(*) FROM map_events")).scalar() == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest", "-", "--published", "2025-07-05"], settings=cli_settings,
                extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    with engine.connect() as c:
        got = c.execute(text("SELECT id, place, ST_X(geom), ST_Y(geom) FROM map_events ORDER BY id")).all()
    assert got == [(1, "Dhemaji", 94.58, 27.48), (2, "Morigaon", 92.34, 26.25), (3, "Haflong", 93.02, 25.17)]
    capsys.readouterr()


# ----------------------------------------------------------------------------- R4 ----

def filled_source(tmp_path: Path, *, text_: str = ASSAM_TEXT) -> str:
    """A SQLite database with rows in every copied table, and its map tables filled."""
    url = f"sqlite:///{tmp_path / 'source' / 'disaster_tracker.db'}"
    engine = make_engine(url)
    init_db(engine)
    sessions = session_factory(engine)
    load_assam_gazetteer(sessions, tmp_path, states=True)
    ingest(sessions, [*ASSAM_EVENTS, RIVER], text=text_, search=CachedSearch(FakeSearch(RIVER_HITS), sessions),
           gazetteer=True)
    with sessions.begin() as s:
        s.add(LLMCall(article_fingerprint="fp", requested_model="gemini-3.1-flash-lite", served_model="x",
                      model_version="3.1-flash-lite-05-2026", prompt_version="010.2", attempt=1, status="ok",
                      input_text="Published: Saturday, 2025-07-05\n\nतीन लोगों की मौत", published_on=ASSAM_PUBLISHED,
                      raw_output={"text": "ü", "n": [1, 2.5, None]}, events=[{"deaths": None}], input_tokens=10,
                      duration_ms=900, started_at=datetime(2025, 7, 5, 10, 0, 1, 500, tzinfo=UTC)))
        s.add(FeedItem(url="https://www.bbc.com/hindi/1", url_normalized="https://bbc.com/hindi/1", source="BBC Hindi",
                       source_kind="rss", title="असम में बाढ़", status="ingested", attempts=0, article_id=1,
                       published_on=ASSAM_PUBLISHED, first_seen_at=datetime(2025, 7, 5, 9, 0, tzinfo=UTC)))
        s.add(SourceRun(source="BBC Hindi", source_kind="rss", listed_at=datetime(2025, 7, 5, 9, 0, tzinfo=UTC),
                        status="ok", items=3, new_items=1))
    export_geojson(sessions, tmp_path / "source" / "e.geojson")
    engine.dispose()
    return url


def test_copy_db_copies_every_row_with_its_id_and_rebuilds_the_map(tmp_path, cli_settings, capsys):
    """S007-4.1, 4.3, 4.5: every row of every table, IDs and timestamps' instants kept, map rebuilt, counts shown."""
    source = filled_source(tmp_path)
    code, out, _ = run(["copy-db", "--from", source], cli_settings, capsys)
    assert code == EXIT_OK
    src, dst = make_engine(source), make_engine(cli_settings.database_url)
    for table in [*copydb.copied_tables(), HazardType.__table__]:
        assert rows(src, table) and rows(dst, table) == rows(src, table), table.name
    with session_factory(src)() as a, session_factory(dst)() as b:
        assert as_utc(a.scalar(select(Article.ingested_at))) == as_utc(b.scalar(select(Article.ingested_at)))
        assert as_utc(b.scalar(select(LLMCall.started_at))) == datetime(2025, 7, 5, 10, 0, 1, 500, tzinfo=UTC)
        assert list(b.scalars(select(MapEvent.id).order_by(MapEvent.id))) == [1, 2, 3, 4]
        assert list(b.scalars(select(MapLandmark.id))) == [RIVER_ID]
    assert f"Copying {source} into {shown(cli_settings.database_url)}" in out
    assert "  articles: 1 row(s)" in out and "  admin_areas: " in out and "  llm_calls: 1 row(s)" in out
    assert "map_events" not in out.split("Every row")[0]          # derived, rebuilt, not copied
    assert "Every row was read back and matched the source." in out


def test_copy_db_refuses_a_database_that_holds_data_or_itself(tmp_path, cli_settings, sessions, capsys):
    """S007-4.2: the target holds an article, is the source, or the source file is missing: exit 2, nothing done."""
    source = filled_source(tmp_path)
    ingest(sessions, [ASSAM_EVENTS[0]], text="An article already in the configured database. Floods.")
    code, _, err = run(["copy-db", "--from", source], cli_settings, capsys)
    assert code == EXIT_USAGE and "already holds rows (1 in articles" in err
    code, _, err = run(["copy-db", "--from", cli_settings.database_url], cli_settings, capsys)
    assert code == EXIT_USAGE and "the source is the configured database itself" in err
    missing = tmp_path / "typo" / "disaster_tracker.db"
    code, _, err = run(["copy-db", "--from", f"sqlite:///{missing}"], cli_settings, capsys)
    assert code == EXIT_USAGE and f"there is no SQLite database at {missing}" in err and not missing.parent.exists()
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Article)) == 1
        assert s.scalar(select(func.count()).select_from(LLMCall)) == 0


def _changed(table, batch):
    return [{**r, "title": "changed on the way"} for r in batch] if table.name == "articles" else batch


def _lost(table, batch):
    return [] if table.name == "source_runs" else batch


def _added(table, batch):
    return [*batch, {**batch[0], "id": 99, "article_fingerprint": "extra"}] if table.name == "llm_calls" else batch


def _added_first(table, batch):
    return [{**batch[0], "id": 0, "article_fingerprint": "extra"}, *batch] if table.name == "llm_calls" else batch


@pytest.mark.parametrize("tamper, message", [
    (_changed, "articles row id=1, column title: None was copied as 'changed on the way'. Nothing was kept."),
    (_lost, "source_runs row id=1 is missing from the copy. Nothing was kept."),
    (_added, "llm_calls row id=99 is in the copy but not in the source. Nothing was kept."),
    (_added_first, "llm_calls row id=0 is in the copy but not in the source. Nothing was kept."),
])
def test_a_row_that_differs_after_copying_keeps_nothing(tamper, message, tmp_path, cli_settings, sessions, capsys,
                                                        monkeypatch):
    """S007-4.3: a value changed, a row lost or one added on the way: exit 1 naming table, row (and column);
    nothing kept."""
    source = filled_source(tmp_path)
    real_insert = copydb._insert

    def tampering(target, table, batch, postgresql):
        if batch := tamper(table, batch):
            real_insert(target, table, batch, postgresql)

    monkeypatch.setattr(copydb, "_insert", tampering)
    code, _, err = run(["copy-db", "--from", source], cli_settings, capsys)
    assert code == EXIT_FAILED and message in err
    with sessions() as s:
        for table in copydb.copied_tables():
            assert s.scalar(select(func.count()).select_from(table)) == 0, table.name


def test_a_hazard_type_the_tool_no_longer_has_is_named(tmp_path, cli_settings, sessions, capsys):
    """S007-4.3: hazard types are seeded, not copied, so one the source has and hazards.py no longer has is named
    rather than lost: exit 1, nothing kept."""
    source = filled_source(tmp_path)
    with session_factory(make_engine(source)).begin() as s:
        s.add(HazardType(code="dust_devil", label="Dust devil", glide_code="OT"))
    code, _, err = run(["copy-db", "--from", source], cli_settings, capsys)
    assert code == EXIT_FAILED and "hazard_types row code='dust_devil' is missing from the copy" in err
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Article)) == 0


def test_text_keys_are_matched_whatever_order_a_database_sorts_them_in(tmp_path):
    """S007-4.3: PostgreSQL sorts text keys by its collation, SQLite by bytes; the comparison must not report rows
    that were copied exactly. Two SQLite tables, one with a case-blind collation, stand in for the two databases."""
    from sqlalchemy import Column, MetaData, String, Table, create_engine

    def database(name, collation):
        table = Table("codes", MetaData(), Column("code", String(collation=collation), primary_key=True),
                      Column("label", String))
        engine = create_engine(f"sqlite:///{tmp_path / name}")
        table.metadata.create_all(engine)
        with engine.begin() as c:
            c.execute(table.insert(), [{"code": "B", "label": "upper"}, {"code": "a", "label": "lower"}])
        return engine, table

    (source, table), (target, _) = database("bytes.db", None), database("nocase.db", "NOCASE")
    with source.connect() as a, target.connect() as b:
        assert [r["code"] for r in copydb._rows(a, table)] == [r["code"] for r in copydb._rows(b, table)]
        copydb._compare(a, b, table)                                    # raises CopyFailed if they differ


@pytest.mark.postgres
@pytest.mark.parametrize("nul, message", [
    (True, "articles row id=1: column text: a NUL character"),
    (False, "llm_calls row id=1: column prompt_version: 24 characters, and the column holds at most 20"),
])
def test_a_value_postgresql_refuses_is_named_and_nothing_is_kept(nul, message, tmp_path, cli_settings, sessions,
                                                                 capsys):
    """S007-4.3: a NUL character, or a value longer than its column, that SQLite kept and PostgreSQL refuses:
    exit 1, the table, row and column named (PostgreSQL's own error names neither), nothing kept."""
    source = filled_source(tmp_path, text_=ASSAM_TEXT + "\x00" if nul else ASSAM_TEXT)
    if not nul:
        with make_engine(source).begin() as c:
            c.execute(update(LLMCall).values(prompt_version="010.2-with-a-long-suffix"))
    code, _, err = run(["copy-db", "--from", source], cli_settings, capsys)
    assert code == EXIT_FAILED and message in err
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(AdminArea)) == 0


@pytest.mark.postgres
def test_after_a_copy_new_rows_get_ids_above_the_copied_ones(tmp_path, cli_settings, sessions, capsys):
    """S007-4.4: PostgreSQL's sequences are moved past the copied IDs, so the next article, event and report follow."""
    source = filled_source(tmp_path)
    assert run(["copy-db", "--from", source], cli_settings, capsys)[0] == EXIT_OK
    with sessions() as s:
        before = {m.__tablename__: s.scalar(select(func.max(m.id))) for m in (Article, Report, Event, Location)}
    ingest(sessions, [make_event(place="Nalbari", district="Nalbari")], text="A new article about Nalbari floods.",
           hits={"Nalbari": [hit(26.44, 91.44, osm_id=555)]})
    with sessions.begin() as s:
        s.add(LLMCall(article_fingerprint="new", requested_model="m", prompt_version="1", attempt=1, status="ok",
                      input_text="x", duration_ms=1, started_at=datetime(2026, 12, 6, tzinfo=UTC)))
    with sessions() as s:
        after = {m.__tablename__: s.scalar(select(func.max(m.id))) for m in (Article, Report, Event, Location)}
        assert s.scalar(select(func.max(LLMCall.id))) == 2
    assert all(after[t] == before[t] + 1 for t in before), (before, after)


@pytest.mark.postgres
def test_copying_from_postgresql_hides_its_password(tmp_path, capsys):
    """S007-4.5, 1.5, 4.1: a PostgreSQL source given with a password, into SQLite: the password is never printed."""
    name = f"dtrack_test_src_{os.getpid()}"
    plain = make_url(create_postgres_database(name))
    password = plain.password or "pw-123-secret"
    user = plain.username or getpass.getuser()             # Postgres.app: the login name, any password accepted
    source = plain.set(username=user, password=password).render_as_string(hide_password=False)
    try:
        engine = make_engine(source)
        init_db(engine)
        assam_with_river(session_factory(engine))
        target = f"sqlite:///{tmp_path / 't.db'}"
        settings = load_settings(env={"DT_DATABASE_URL": target, "DT_DATA_DIR": str(tmp_path)})
        code = main(["copy-db", "--from", source], settings=settings)
        out, err = capsys.readouterr()
        assert code == EXIT_OK and "  events: 4 row(s)" in out
        assert password not in out + err and ":***@" in out
    finally:
        drop_postgres_database(name)


# ----------------------------------------------------------------------------- R5 ----

def near(cli_settings, capsys, *args) -> tuple[int, list[tuple[float, int, bool]], str]:
    code, out, err = run(["events", "near", *args], cli_settings, capsys)
    found = [(float(m[1]), int(m[2]), m[3] == "  (past)")
             for m in re.finditer(r"^\s+([\d.]+) km  #(\d+) .*?(  \(past\))?$", out, re.M)]
    return code, found, out + err


def test_events_near_a_landmark_nearest_first(cli_settings, sessions, capsys):
    """S007-5.1, 5.2: the events within N km of the matching rivers, nearest first, with the matches printed."""
    assam_with_river(sessions)
    code, found, out = near(cli_settings, capsys, "--landmark", "brahmaPUTRA", "--km", "50")
    assert code == EXIT_OK
    assert [(event, past) for _, event, past in found] == [(RIVER_ID, False), (MORIGAON, False), (DHEMAJI, False)]
    kms = [km for km, _, _ in found]
    assert kms[0] == 0.0 and 3 < kms[1] < 8 and 25 < kms[2] < 35 and kms == sorted(kms)
    assert "1 road(s), river(s) or site(s) match 'brahmaPUTRA':\n  relation 900: Brahmaputra, Assam, India" in out
    assert "#2 flood | Brahmaputra, Morigaon, Morigaon, Assam, India | 2025-07-04\n" in out
    assert out.endswith("3 event(s).\n")


def test_events_near_every_matching_landmark(cli_settings, sessions, capsys):
    """S007-5.2: two rivers match the text: the distance is to the nearer of them, and both are printed."""
    assam_with_river(sessions)
    old_river = make_event(event_type="flood", place=None, landmark="Old Brahmaputra", district="Dima Hasao",
                           date="2025-06-01", deaths=None, displaced=200, summary="The Old Brahmaputra flooded.")
    lines = {**RIVER_LINE, ("relation", 901): {"type": "LineString", "coordinates": [[92.9, 25.1], [93.1, 25.3]]}}
    hits = {**RIVER_HITS, "Old Brahmaputra": [{
        **hit(25.2, 93.0, cls="waterway", typ="river", osm_type="relation", osm_id=901,
              name="Old Brahmaputra, Dima Hasao, Assam, India"), "place_rank": 19, "addresstype": "river"}]}
    ingest_article(sessions, "The Old Brahmaputra rose.", extractor=FakeExtractor([old_river]),
                   search=FakeSearch(hits), locator=Locator(None, FakeGeometry(lines), sessions),
                   meta=ArticleMeta(url="https://news.example/old", published_on=ASSAM_PUBLISHED))
    code, found, out = near(cli_settings, capsys, "--landmark", "brahmaputra", "--km", "20")
    assert code == EXIT_OK and "2 road(s), river(s) or site(s) match 'brahmaputra':" in out
    assert "  relation 900: Brahmaputra, Assam, India\n  relation 901: Old Brahmaputra, Dima Hasao" in out
    assert {e for _, e, _ in found} == {RIVER_ID, MORIGAON, HAFLONG, 5}


def test_events_near_a_point_or_an_event(cli_settings, sessions, capsys):
    """S007-5.1, 5.2: from a point; from an event: its river line if it has one, else its point; never itself."""
    assam_with_river(sessions)
    assert near(cli_settings, capsys, "--point", "26.25,92.34", "--km", "10")[1][0][:2] == (0.0, MORIGAON)
    assert [e for _, e, _ in near(cli_settings, capsys, "--point", "26.25,92.34", "--km", "10")[1]] == [
        MORIGAON, RIVER_ID]
    assert [e for _, e, _ in near(cli_settings, capsys, "--event", str(MORIGAON), "--km", "50")[1]] == [RIVER_ID]
    assert [e for _, e, _ in near(cli_settings, capsys, "--event", str(RIVER_ID), "--km", "50")[1]] == [
        MORIGAON, DHEMAJI]


def test_events_near_marks_past_events_and_leaves_out_rejected_ones(cli_settings, sessions, capsys):
    """S007-5.1: a past event is listed and marked; an event whose every report was rejected is not listed."""
    assam_with_river(sessions)
    ingest(sessions, [make_event(place="Morigaon", district="Morigaon", date="2022-06-01", is_current_event=False,
                                 summary="The 2022 floods in Morigaon.")], text="Looking back at 2022.")
    with sessions() as s:
        dhemaji_reports = list(s.scalars(select(Report.id).where(Report.event_id == DHEMAJI)))
    decide(sessions, dict.fromkeys(dhemaji_reports, REJECTED))
    _, found, _ = near(cli_settings, capsys, "--landmark", "Brahmaputra", "--km", "50")
    assert [(e, past) for _, e, past in found] == [(RIVER_ID, False), (MORIGAON, False), (5, True)]


def test_events_near_a_point_inside_an_area_is_0_km(sessions):
    """S007-5.2: a point inside an area (a site drawn as a polygon) is 0 km from it."""
    from disaster_tracker.near import Target, events_near

    assam_with_river(sessions)
    area = shapely.box(94.0, 27.0, 95.0, 28.0)                              # around Dhemaji
    found = events_near(sessions, Target(area, "a box"), 1.0)
    assert [(n.event_id, n.km) for n in found] == [(DHEMAJI, 0.0)]


@pytest.mark.parametrize("args, message", [
    (["--landmark", "Ganga", "--km", "50"], "no road, river or site with a line or area is called 'Ganga'"),
    (["--event", "99", "--km", "50"], "no event with ID 99"),
    (["--event", "5", "--km", "50"], "event #5 has no point on the map"),
    (["--point", "26.2", "--km", "50"], "write the latitude and longitude"),
    (["--point", "95,92", "--km", "50"], "a latitude is between -90 and 90"),
    (["--point", "26,92", "--km", "0"], "give a distance in kilometres above 0"),
    (["--point", "26,92", "--km", "-3"], "give a distance in kilometres above 0"),
])
def test_events_near_refuses_what_it_cant_answer(args, message, cli_settings, sessions, capsys):
    """S007-5.3: no matching landmark, unknown event or one without a point, bad point or distance: exit 2."""
    assam_with_river(sessions)
    ingest(sessions, [make_event(place="Nowhere", district=None, state=None)], text="A place no map knows.", hits={})
    code, _, out = near(cli_settings, capsys, *args)
    assert code == EXIT_USAGE and message in out


@pytest.mark.parametrize("args", [["--km", "5"], ["--point", "26,92", "--event", "1", "--km", "5"],
                                  ["--point", "26,92"]])
def test_events_near_needs_exactly_one_target_and_a_distance(args, cli_settings):
    """S007-5.3: none or two of --point, --event, --landmark, or no --km: a usage error (exit 2)."""
    with pytest.raises(SystemExit) as stop:
        main(["events", "near", *args], settings=cli_settings)
    assert stop.value.code == EXIT_USAGE


def readme_query() -> str:
    text_ = README.read_text(encoding="utf-8")
    block = re.search(r"```sql\n(-- Events within 50 km of the roads, rivers and sites.*?)```", text_, re.S)
    assert block, "the README's spatial query is missing"
    return block.group(1)


@pytest.mark.postgres
def test_the_readme_spatial_query_agrees_with_events_near(cli_settings, sessions, database_url, capsys):
    """S007-5.4: the README's PostGIS query lists the same events as `events near --landmark`, distances within 1%."""
    assam_with_river(sessions)
    ingest(sessions, [make_event(place="Morigaon", district="Morigaon", date="2022-06-01", is_current_event=False,
                                 summary="The 2022 floods in Morigaon.")], text="Looking back at 2022.")
    with sessions() as s:
        dhemaji_reports = list(s.scalars(select(Report.id).where(Report.event_id == DHEMAJI)))
    decide(sessions, dict.fromkeys(dhemaji_reports, REJECTED))
    with make_engine(database_url).connect() as c:
        sql_rows = c.execute(text(readme_query())).all()
    _, found, _ = near(cli_settings, capsys, "--landmark", "Brahmaputra", "--km", "50")
    assert [r.id for r in sql_rows] == [e for _, e, _ in found] == [RIVER_ID, MORIGAON, 5]
    assert [r.is_current for r in sql_rows] == [not past for _, _, past in found]
    for r, (km, _, _) in zip(sql_rows, found, strict=True):
        assert abs(float(r.km) - km) <= max(0.01 * km, 0.05), (r, km)


# ----------------------------------------------------------------------------- R6 ----

def test_the_database_tests_use_postgresql_when_a_server_is_given(sessions, database_url, pytestconfig):
    """S007-6.1: with DT_TEST_POSTGRES the fixtures give a PostgreSQL database; without it SQLite. The marker exists."""
    with sessions() as s:
        dialect = s.get_bind().dialect.name
    assert dialect == ("postgresql" if POSTGRES else "sqlite")
    if POSTGRES:
        assert make_url(database_url).database.startswith("dtrack_test_")
    assert any(m.startswith("postgres:") for m in pytestconfig.getini("markers"))
