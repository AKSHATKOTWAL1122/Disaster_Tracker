"""Spec 002, R6: reports whose geocoding failed can be geocoded again."""

import json
from pathlib import Path

from sqlalchemy import select

from conftest import ASSAM_EVENTS, ASSAM_HITS, ASSAM_TEXT, FIXTURES, FakeExtractor, FakeSearch, hit
from disaster_tracker.cli import EXIT_FAILED, EXIT_OK, main
from disaster_tracker.models import Event, Location, Report
from disaster_tracker.pipeline import ingest_article
from disaster_tracker.regeocode import regeocode_failed

GEOJSON = Path("data") / "disaster_events.geojson"
DHEMAJI_ONLY = {"Dhemaji": ASSAM_HITS["Dhemaji"]}       # Morigaon: not found; Haflong: error (below)


def ingest_with_haflong_failing(sessions):
    """Dhemaji matched, Morigaon not found, Haflong an error (Nominatim unreachable)."""
    ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor(ASSAM_EVENTS),
                   search=FakeSearch(DHEMAJI_ONLY, fail_on={"Haflong"}))


def report(sessions, place: str) -> Report:
    with sessions() as s:
        r = s.scalars(select(Report).where(Report.place == place)).one()
        _ = r.event, r.location
        return r


def test_only_reports_with_an_error_are_tried_again(sessions):
    """S002-6.1: regeocode retries the `error` report (Haflong) and nothing else: not Dhemaji (matched),
    not Morigaon (not_found)."""
    ingest_with_haflong_failing(sessions)
    search = FakeSearch(ASSAM_HITS)
    outcomes = regeocode_failed(sessions, search)
    assert [o.where for o in outcomes] == ["Haflong, Dima Hasao, Assam"]
    assert {query for query, _ in search.calls} <= {"Haflong", "Dima Hasao", "Assam"}
    assert search.calls[0] == ("Haflong", "in")


def test_regeocode_needs_no_api_key_and_makes_no_llm_call(capsys):
    """S002-6.1: `dtrack regeocode` runs with no GOOGLE_API_KEY (conftest removes it) and never builds an LLM."""
    main(["ingest", str(FIXTURES / "assam_sample.txt")], extractor=FakeExtractor(ASSAM_EVENTS),
         search=FakeSearch(DHEMAJI_ONLY, fail_on={"Haflong"}))
    capsys.readouterr()
    assert main(["regeocode"], search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    assert "1 fixed" in capsys.readouterr().out


def test_a_fixed_report_is_stored_like_at_ingest_and_its_event_gets_the_point(sessions):
    """S005-4.5: status, precision, query and location are set, the error is cleared, and the event,
    which had no location, gets this one."""
    ingest_with_haflong_failing(sessions)
    before = report(sessions, "Haflong")
    assert (before.geocode_status, before.location_id, before.event.location_id) == ("error", None, None)

    regeocode_failed(sessions, FakeSearch(ASSAM_HITS))

    after = report(sessions, "Haflong")
    assert (after.geocode_status, after.geocode_precision, after.geocode_query, after.geocode_error) == (
        "matched", "local", "Haflong", None)
    assert (after.location.osm_type, after.location.osm_id, after.location.lat) == ("node", 103, 25.17)
    assert after.event.location_id == after.location_id


def test_a_fixed_report_reuses_a_known_location(sessions):
    """S005-4.5: a match on an OSM object already stored links to that locations row, as at ingest."""
    ingest_with_haflong_failing(sessions)
    dhemaji = report(sessions, "Dhemaji")
    same_object_as_dhemaji = {"Haflong": [hit(27.48, 94.58, osm_id=101)]}
    regeocode_failed(sessions, FakeSearch(same_object_as_dhemaji))
    assert report(sessions, "Haflong").location_id == dhemaji.location_id
    with sessions() as s:
        assert len(s.scalars(select(Location)).all()) == 1


def test_a_fixed_report_can_give_its_event_a_better_point(sessions):
    """S005-4.5: the event's point is chosen again from all its reports: a fixed local match beats a district one."""
    from disaster_tracker.merge import join

    ingest_article(sessions, "District-level report.", extractor=FakeExtractor([ASSAM_EVENTS[0].model_copy(
        update={"place": None, "date": "2025-06-20"})]), search=FakeSearch({"Dhemaji": [hit(27.5, 94.6, osm_id=900)]}))
    ingest_with_haflong_failing(sessions)
    with sessions() as s:
        district = s.scalars(select(Report).where(Report.place.is_(None))).one()
        assert district.geocode_precision == "district"
    haflong = report(sessions, "Haflong")
    join(sessions, district.event_id, [haflong.id])               # a person says they are one event
    with sessions() as s:
        assert s.get_one(Event, district.event_id).location.osm_id == 900

    regeocode_failed(sessions, FakeSearch(ASSAM_HITS))           # Haflong now matches its own node, local

    with sessions() as s:
        event = s.get_one(Event, district.event_id)
        assert (event.location.osm_id, event.place) == (103, "Haflong")


def test_each_report_is_saved_on_its_own(sessions):
    """S002-6.3: one report is fixed and saved; another fails again and keeps `error` with the new message."""
    ingest_article(sessions, "Two failures.", extractor=FakeExtractor([ASSAM_EVENTS[0], ASSAM_EVENTS[2]]),
                   search=FakeSearch(fail_on={"Dhemaji", "Haflong"}))

    class StillDown(FakeSearch):
        def __call__(self, query, country_code):
            if query == "Haflong":
                raise TimeoutError("Nominatim timed out")
            return super().__call__(query, country_code)

    outcomes = regeocode_failed(sessions, StillDown(ASSAM_HITS))
    assert [o.outcome.status for o in outcomes] == ["matched", "error"]
    assert report(sessions, "Dhemaji").geocode_status == "matched"
    haflong = report(sessions, "Haflong")
    assert haflong.geocode_status == "error"
    assert haflong.geocode_error == "'Haflong': TimeoutError: Nominatim timed out"


def test_regeocode_exports_the_map_and_prints_a_summary(capsys):
    """S002-6.4: the GeoJSON is rebuilt with the repaired point, and the counts are printed."""
    main(["ingest", str(FIXTURES / "assam_sample.txt")], extractor=FakeExtractor(ASSAM_EVENTS),
         search=FakeSearch(DHEMAJI_ONLY, fail_on={"Haflong"}))
    assert len(json.loads(GEOJSON.read_text())["features"]) == 1
    capsys.readouterr()

    assert main(["regeocode"], search=FakeSearch(fail_on={"Haflong"})) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "still failing: 'Haflong': OSError: Nominatim unreachable" in out
    assert "1 report(s) with a geocoding error: 0 fixed, 0 not found, 1 still failing." in out

    assert main(["regeocode"], search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    out = capsys.readouterr().out
    assert "matched Haflong -> place/town at 25.17, 93.02" in out
    assert "1 fixed, 0 not found, 0 still failing. 2 current mapped event(s)" in out
    assert len(json.loads(GEOJSON.read_text())["features"]) == 2
