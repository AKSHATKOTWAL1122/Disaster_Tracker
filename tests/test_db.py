from sqlalchemy import inspect

from disaster_tracker.db import init_db, make_engine

ALL_TABLES = {"articles", "reports", "events", "locations", "hazard_types",   # the data model (spec 001)
              "admin_areas",                                                   # the gazetteer (spec 004)
              "llm_calls", "geocode_cache", "alembic_version",                 # log, cache, migrations (spec 002)
              "feed_items", "source_runs",                                     # what fetch saw (spec 006)
              "map_events", "map_landmarks"}                                   # the map layers (spec 007)


def test_four_tables_plus_hazard_lookup(tmp_path):
    """S004-9.2, S006-9.1: the data tables, hazard_types, admin_areas, the log, cache, fetch tables and Alembic's."""
    engine = make_engine(f"sqlite:///{tmp_path / 'nested' / 'folder' / 'x.db'}")  # folder is created
    init_db(engine)
    assert set(inspect(engine).get_table_names()) == ALL_TABLES


def test_key_columns_and_constraints(tmp_path):
    """S004-9.2: fingerprint is unique, figures are nullable, locations are unique per OSM object and per area."""
    engine = make_engine(f"sqlite:///{tmp_path / 'x.db'}")
    init_db(engine)
    insp = inspect(engine)

    articles = {c["name"]: c for c in insp.get_columns("articles")}
    assert {"text", "fingerprint", "url", "url_normalized", "title", "outlet", "published_on"} <= set(articles)
    assert any(set(u["column_names"]) == {"fingerprint"} for u in insp.get_unique_constraints("articles")) or \
        any(i["unique"] and i["column_names"] == ["fingerprint"] for i in insp.get_indexes("articles"))

    reports = {c["name"]: c for c in insp.get_columns("reports")}
    for figure in ("deaths", "displaced", "shelters_damaged"):
        assert reports[figure]["nullable"], figure
    for col in ("article_id", "event_id", "llm_model", "prompt_version", "geocode_status"):
        assert not reports[col]["nullable"], col

    location_uniques = [set(u["column_names"]) for u in insp.get_unique_constraints("locations")]
    assert {"osm_type", "osm_id", "geocoder"} in location_uniques
    assert any(i["unique"] and i["column_names"] == ["geocoder", "admin_code"] for i in insp.get_indexes("locations"))
    area_uniques = [set(u["column_names"]) for u in insp.get_unique_constraints("admin_areas")]
    assert {"source", "level", "code"} in area_uniques


def test_init_db_can_run_twice(tmp_path):
    """S004-9.2: starting up again on an existing database changes nothing and doesn't fail."""
    engine = make_engine(f"sqlite:///{tmp_path / 'x.db'}")
    init_db(engine)
    init_db(engine)
    assert set(inspect(engine).get_table_names()) == ALL_TABLES
