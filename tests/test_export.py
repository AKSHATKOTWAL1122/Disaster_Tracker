import json
import os
from pathlib import Path

from conftest import ASSAM_EVENTS, ASSAM_HITS, ASSAM_TEXT, FakeExtractor, FakeSearch, make_event
from disaster_tracker import export as export_module
from disaster_tracker.export import LEGACY_PROPERTIES, NEW_PROPERTIES, export_geojson
from disaster_tracker.pipeline import ArticleMeta, ingest_article

URL = "https://news.example/assam-floods"


def load_assam_and_export(sessions, tmp_path, events=ASSAM_EVENTS, hits=ASSAM_HITS):
    ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor(events), search=FakeSearch(hits),
                   meta=ArticleMeta(url=URL))
    path = tmp_path / "out" / "events.geojson"
    n = export_geojson(sessions, path)
    return n, json.loads(path.read_text(encoding="utf-8"))


def test_points_in_lon_lat_order(sessions, tmp_path):
    """S003-6.5: one Point per current, geocoded event; coordinates are [longitude, latitude]."""
    n, collection = load_assam_and_export(sessions, tmp_path)
    assert collection["type"] == "FeatureCollection" and n == len(collection["features"]) == 3
    by_place = {f["properties"]["place"]: f["geometry"] for f in collection["features"]}
    assert by_place["Dhemaji"] == {"type": "Point", "coordinates": [94.58, 27.48]}   # lon first
    assert by_place["Haflong"]["coordinates"] == [93.02, 25.17]


def test_legacy_property_names_are_kept_and_new_ones_added(sessions, tmp_path):
    """S001-7.2: every old property name is still there (QGIS styles keep working), plus the new ones."""
    _, collection = load_assam_and_export(sessions, tmp_path)
    props = {f["properties"]["place"]: f["properties"] for f in collection["features"]}
    for p in props.values():
        assert set(LEGACY_PROPERTIES) | set(NEW_PROPERTIES) == set(p)

    dhemaji = props["Dhemaji"]
    assert dhemaji["event_type"] == "flood"
    assert (dhemaji["deaths"], dhemaji["displaced"], dhemaji["date"]) == (6, 12000, "2025-07-04")
    assert dhemaji["is_current_event"] == 1
    assert dhemaji["geocoded_from"] == "Dhemaji -> boundary/administrative"
    assert dhemaji["precision"] == "local"
    assert (dhemaji["source_url"], dhemaji["article_id"], dhemaji["report_count"]) == (URL, 1, 1)
    assert isinstance(dhemaji["id"], int)


def test_standard_hazard_codes_are_in_every_feature(sessions, tmp_path):
    """S001-5.2: glide_code, emdat_key and emdat_subgroup are on every feature."""
    _, collection = load_assam_and_export(sessions, tmp_path)
    codes = {f["properties"]["place"]: (f["properties"]["glide_code"], f["properties"]["emdat_key"],
                                        f["properties"]["emdat_subgroup"]) for f in collection["features"]}
    assert codes["Dhemaji"] == ("FL", "nat-hyd-flo-flo", "Hydrological")
    assert codes["Haflong"] == ("LS", "nat-hyd-mmw-lan", "Hydrological")


def test_unreported_figures_are_null_not_zero(sessions, tmp_path):
    """S001-4.5: a figure the article doesn't state is null in the GeoJSON."""
    _, collection = load_assam_and_export(sessions, tmp_path)
    morigaon = next(f["properties"] for f in collection["features"] if f["properties"]["place"] == "Morigaon")
    assert morigaon["deaths"] is None and morigaon["shelters_damaged"] is None
    assert '"deaths": null' in json.dumps(morigaon)


def test_file_is_replaced_atomically(sessions, tmp_path, monkeypatch):
    """S001-7.3: written to a temp file, complete, then renamed over the old file. No temp file is left."""
    path = tmp_path / "events.geojson"
    path.write_text("OLD CONTENT")
    seen = []
    real_replace = os.replace

    def spy(src, dst):
        # At rename time the temp file must already be complete JSON, and the target still the old file.
        new_content = json.loads(Path(src).read_text(encoding="utf-8"))
        seen.append((str(src), str(dst), new_content["type"], Path(dst).read_text(encoding="utf-8")))
        real_replace(src, dst)

    monkeypatch.setattr(export_module.os, "replace", spy)
    export_geojson(sessions, path)
    assert seen == [(str(path) + ".tmp", str(path), "FeatureCollection", "OLD CONTENT")]
    assert not (tmp_path / "events.geojson.tmp").exists()
    assert json.loads(path.read_text())["type"] == "FeatureCollection"


def test_old_and_unlocated_events_stay_in_the_database_but_off_the_map(sessions, tmp_path):
    """S001-7.4: non-current events and events without coordinates are not exported, but are stored."""
    events = [
        make_event(),                                                         # mapped
        make_event(place="Bhopal", district="Bhopal", state="Madhya Pradesh", event_type="industrial_accident",
                   is_current_event=False, date="1984-12-03", summary="Anniversary of the Bhopal gas leak."),
        make_event(place="Nowhere-pur", district=None, state=None, summary="Unknown village."),  # not found
    ]
    hits = {"Dhemaji": ASSAM_HITS["Dhemaji"], "Bhopal": [{"lat": "23.25", "lon": "77.41", "class": "place",
                                                         "type": "city", "osm_type": "relation", "osm_id": 7}]}
    n, collection = load_assam_and_export(sessions, tmp_path, events=events, hits=hits)
    assert n == 1 and [f["properties"]["place"] for f in collection["features"]] == ["Dhemaji"]

    from sqlalchemy import func, select

    from disaster_tracker.models import Event
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Event)) == 3


def test_points_carry_the_official_district_and_state(sessions, tmp_path):
    """S004-8.1: admin_source, admin1/2 codes and the gazetteer's names on every point; empty without a gazetteer."""
    from conftest import load_assam_gazetteer
    from disaster_tracker.gazetteer import Gazetteer
    from disaster_tracker.locate import Locator

    load_assam_gazetteer(sessions, tmp_path)
    ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS),
                   locator=Locator(Gazetteer(sessions)))
    ingest_article(sessions, ASSAM_TEXT + " Elsewhere.", extractor=FakeExtractor([make_event(place="Far")]),
                   search=FakeSearch({"Far": [{**ASSAM_HITS["Dhemaji"][0], "lat": "10", "lon": "80",
                                               "osm_id": 999}]}))
    path = tmp_path / "events.geojson"
    export_geojson(sessions, path)
    props = [f["properties"] for f in json.loads(path.read_text())["features"]]
    area = [(p["admin_source"], p["admin2_code"], p["admin2_name"], p["admin1_code"], p["admin1_name"]) for p in props]
    assert area == [
        ("gadm", "IND.4.7_1", "Dhemaji", "IND.4_1", "Assam"),
        ("gadm", "IND.4.21_1", "Morigaon", "IND.4_1", "Assam"),
        ("gadm", "IND.4.10_1", "DimaHasao", "IND.4_1", "Assam"),     # as the gazetteer spells it
        (None, None, None, None, None),                               # in no area
    ]
    assert props[2]["district"] == "Dima Hasao"                       # the article's spelling is kept
    for p in props:
        assert set(LEGACY_PROPERTIES) <= set(p)
