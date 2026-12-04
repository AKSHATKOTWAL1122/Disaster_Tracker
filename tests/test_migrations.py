"""Spec 002, R8: databases are created at, or upgraded to, the current schema by Alembic."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text

from disaster_tracker.db import alembic_config, init_db, make_engine, session_factory
from disaster_tracker.models import Article, Base, Report

HEAD = ScriptDirectory.from_config(alembic_config()).get_current_head()


def schema_differences(engine) -> list:
    with engine.connect() as connection:
        return compare_metadata(MigrationContext.configure(connection), Base.metadata)


def revision(engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def make_spec001_database(path):
    """A database as spec 001 left it: its tables, no alembic_version, and one article with a report.

    Migration 0001 is the spec 001 schema (checked against spec 001's models.py, commit 4ca9950,
    during the spec 002 build). Dropping alembic_version afterwards gives what create_all made.
    """
    engine = make_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        command.upgrade(alembic_config(connection), "0001")
        connection.execute(text("DROP TABLE alembic_version"))
        connection.execute(text("INSERT INTO hazard_types (code, label, glide_code) VALUES ('flood', 'Flood', 'FL')"))
        connection.execute(text(
            "INSERT INTO articles (id, text, fingerprint, ingested_at) "
            "VALUES (1, 'Floods in Dhemaji', 'fp1', '2026-12-01 10:00:00')"))
        connection.execute(text(
            "INSERT INTO locations (id, geocoder, osm_type, osm_id, lat, lon, created_at) "
            "VALUES (1, 'nominatim', 'relation', 101, 27.48, 94.58, '2026-12-01 10:00:00')"))
        shared = ("country, is_current, summary, deaths", "'India', 1, 'Floods.', NULL")
        connection.execute(text(
            f"INSERT INTO events (id, hazard_code, location_id, created_at, updated_at, {shared[0]}) "
            f"VALUES (1, 'flood', 1, '2026-12-01 10:00:00', '2026-12-01 10:00:00', {shared[1]})"))
        connection.execute(text(
            "INSERT INTO reports (id, article_id, event_id, location_id, hazard_code, search_names, geocode_status, "
            f"llm_model, prompt_version, extracted_at, {shared[0]}) VALUES (1, 1, 1, 1, 'flood', '[]', 'matched', "
            f"'gemini-2.5-flash', '001.1', '2026-12-01 10:00:00', {shared[1]})"))
    return engine


def test_running_every_migration_gives_the_schema_the_models_define(tmp_path):
    """S002-8.2: migrations from an empty database end exactly at the models' schema; any drift fails here."""
    engine = make_engine(f"sqlite:///{tmp_path / 'migrated.db'}")
    with engine.begin() as connection:
        command.upgrade(alembic_config(connection), "head")
    assert schema_differences(engine) == [], (
        "models.py and the migrations disagree. After changing models.py, add a migration: "
        'uv run alembic revision --autogenerate -m "spec NNN: what changed"')


def test_a_spec001_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S002-8.1: a database made by spec 001 is upgraded to the current schema, and every row survives."""
    engine = make_spec001_database(tmp_path / "old.db")
    assert "alembic_version" not in inspect(engine).get_table_names()

    init_db(engine)

    assert revision(engine) == HEAD
    assert schema_differences(engine) == []
    with session_factory(engine)() as s:
        article = s.scalars(select(Article)).one()
        report = s.scalars(select(Report)).one()
        assert (article.id, article.text, article.fingerprint) == (1, "Floods in Dhemaji", "fp1")
        assert (report.article_id, report.llm_model, report.deaths, report.location.osm_id) == (
            1, "gemini-2.5-flash", None, 101)
        assert report.llm_call_id is None          # spec 001 reports have no logged call to point to


def test_a_new_database_is_created_at_the_latest_revision(tmp_path):
    """S002-8.3: a database file that doesn't exist yet is created at the current schema and stamped."""
    path = tmp_path / "new" / "fresh.db"
    assert not path.exists()
    engine = make_engine(f"sqlite:///{path}")
    init_db(engine)
    assert path.exists()
    assert revision(engine) == HEAD
    assert schema_differences(engine) == []


def test_upgrading_an_up_to_date_database_changes_nothing(tmp_path):
    """S002-8.1: opening a current database again runs no migration and keeps the data."""
    engine = make_spec001_database(tmp_path / "old.db")
    init_db(engine)
    init_db(engine)
    assert revision(engine) == HEAD
    with session_factory(engine)() as s:
        assert s.scalar(select(Article.text)) == "Floods in Dhemaji"


def test_a_database_that_is_not_ours_is_refused(tmp_path):
    """S002-8.1: an unrelated database is not stamped or changed; the user gets a plain message."""
    import pytest

    from disaster_tracker.db import DatabaseError

    engine = make_engine(f"sqlite:///{tmp_path / 'other.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE invoices (id INTEGER PRIMARY KEY)"))
    with pytest.raises(DatabaseError, match="none of ours"):
        init_db(engine)
    assert inspect(engine).get_table_names() == ["invoices"]


def test_downgrade_and_upgrade_round_trip(tmp_path):
    """Design §7: each migration can be undone, so a bad one can be rolled back."""
    engine = make_engine(f"sqlite:///{tmp_path / 'x.db'}")
    with engine.begin() as connection:
        config = alembic_config(connection)
        command.upgrade(config, "head")
        command.downgrade(config, "base")
        assert set(inspect(connection).get_table_names()) == {"alembic_version"}
        command.upgrade(config, "head")
    assert schema_differences(engine) == []


def test_a_spec002_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S003-9.1: a spec 002 database (revision 0002) is upgraded; old rows are kept and marked not checked."""
    from disaster_tracker.models import Event, LLMCall

    engine = make_spec001_database(tmp_path / "old.db")
    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
        command.upgrade(alembic_config(connection), "0002")
        connection.execute(text(
            "INSERT INTO llm_calls (id, article_fingerprint, requested_model, served_model, prompt_version, attempt, "
            "status, input_text, duration_ms, started_at) VALUES (7, 'fp1', 'gemini-3.1-flash-lite', "
            "'gemini-3.1-flash-lite', '001.1', 1, 'ok', 'Floods in Dhemaji', 900, '2026-12-02 10:00:00')"))
        connection.execute(text("UPDATE reports SET llm_call_id = 7"))
    assert revision(engine) == "0002"

    init_db(engine)

    assert revision(engine) == HEAD and schema_differences(engine) == []
    with session_factory(engine)() as s:
        report = s.scalars(select(Report)).one()
        call = s.scalars(select(LLMCall)).one()
        event = s.scalars(select(Event)).one()
    assert (report.llm_call_id, report.llm_model, report.deaths) == (7, "gemini-2.5-flash", None)
    assert (report.confidence, report.flags, report.review_status, report.reviewed_at) == (None, None, None, None)
    assert event.confidence is None
    assert (call.id, call.status, call.model_version) == (7, "ok", None)


def test_a_spec003_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S004-9.1: a spec 003 database (revision 0003) is upgraded; rows are kept, with no codes, rank or line yet."""
    from disaster_tracker.models import AdminArea, Event, Location

    engine = make_spec001_database(tmp_path / "old.db")
    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
        command.upgrade(alembic_config(connection), "0003")
        connection.execute(text("UPDATE reports SET confidence = 'high', flags = '[]'"))
    assert revision(engine) == "0003"

    init_db(engine)

    assert revision(engine) == HEAD and schema_differences(engine) == []
    with session_factory(engine)() as s:
        report = s.scalars(select(Report)).one()
        event = s.scalars(select(Event)).one()
        location = s.scalars(select(Location)).one()
        assert s.scalars(select(AdminArea)).all() == []
    assert (report.confidence, report.flags, report.deaths) == ("high", [], None)
    assert (report.admin_source, report.admin1_code, report.admin2_code) == (None, None, None)
    assert (event.admin_source, event.admin2_code) == (None, None)
    assert (location.osm_id, location.place_rank, location.address_type, location.admin_code,
            location.geometry) == (101, None, None, None, None)


def test_a_spec004_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S005-7.1: a spec 004 database (revision 0004) is upgraded; rows are kept, with no merge status or range yet."""
    from disaster_tracker.models import Event

    engine = make_spec001_database(tmp_path / "old.db")
    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
        command.upgrade(alembic_config(connection), "0004")
        connection.execute(text("UPDATE reports SET confidence = 'high', flags = '[]', admin2_code = 'IND.4.7_1'"))
    assert revision(engine) == "0004"

    init_db(engine)

    assert revision(engine) == HEAD and schema_differences(engine) == []
    with session_factory(engine)() as s:
        report = s.scalars(select(Report)).one()
        event = s.scalars(select(Event)).one()
    assert (report.confidence, report.admin2_code, report.event_id) == ("high", "IND.4.7_1", 1)
    assert (report.merge_status, report.merge_note) == (None, None)
    assert (event.end_date, event.deaths_max, event.displaced_max, event.shelters_damaged_max,
            event.last_reported_on) == (None, None, None, None, None)


def test_a_spec005_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S006-9.1: a spec 005 database (revision 0005) is upgraded; rows are kept, two empty tables are added."""
    from disaster_tracker.models import Event, FeedItem, SourceRun

    engine = make_spec001_database(tmp_path / "old.db")
    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
        command.upgrade(alembic_config(connection), "0005")
        connection.execute(text("UPDATE reports SET merge_status = 'new', confidence = 'high', flags = '[]'"))
    assert revision(engine) == "0005"
    assert "feed_items" not in inspect(engine).get_table_names()

    init_db(engine)

    assert revision(engine) == HEAD and schema_differences(engine) == []
    with session_factory(engine)() as s:
        article = s.scalars(select(Article)).one()
        report = s.scalars(select(Report)).one()
        assert s.scalars(select(Event)).one().id == 1
        assert s.scalars(select(FeedItem)).all() == [] and s.scalars(select(SourceRun)).all() == []
    assert (article.text, article.language) == ("Floods in Dhemaji", None)
    assert (report.merge_status, report.confidence, report.deaths) == ("new", "high", None)


def test_a_spec006_database_is_upgraded_in_place_and_keeps_its_rows(tmp_path):
    """S010-5.2: a spec 006 database (revision 0006) is upgraded; llm_calls rows are kept, published_on empty."""
    from disaster_tracker.models import LLMCall

    engine = make_spec001_database(tmp_path / "old.db")
    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
        command.upgrade(alembic_config(connection), "0006")
        connection.execute(text(
            "INSERT INTO llm_calls (id, article_fingerprint, requested_model, served_model, prompt_version, attempt, "
            "status, input_text, duration_ms, started_at) VALUES (7, 'fp1', 'gemini-3.1-flash-lite', "
            "'gemini-3.1-flash-lite', '006.3', 1, 'ok', 'Floods in Dhemaji', 900, '2026-12-05 10:00:00')"))
    assert revision(engine) == "0006"

    init_db(engine)

    assert revision(engine) == HEAD and schema_differences(engine) == []
    with session_factory(engine)() as s:
        call = s.scalars(select(LLMCall)).one()
        assert s.scalars(select(Article)).one().text == "Floods in Dhemaji"
    assert (call.id, call.input_text, call.prompt_version, call.published_on) == (7, "Floods in Dhemaji", "006.3", None)
