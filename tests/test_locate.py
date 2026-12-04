"""Spec 004, R2, R3, R5, R6, R7: codes, location checks, the gazetteer fallback, landmark lines, `dtrack locate`."""

import json
from pathlib import Path

import pytest
import shapely
from sqlalchemy import select

from conftest import (
    ASSAM_EVENTS,
    ASSAM_HITS,
    ASSAM_PUBLISHED,
    ASSAM_TEXT,
    FakeExtractor,
    FakeGeometry,
    FakeSearch,
    hit,
    load_assam_gazetteer,
    make_event,
)
from disaster_tracker.cli import EXIT_FAILED, EXIT_OK, main
from disaster_tracker.gazetteer import Gazetteer
from disaster_tracker.geocache import CachedSearch
from disaster_tracker.locate import Locator, locate_stored
from disaster_tracker.models import Event, Location, Report
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.reextract import reextract_article
from disaster_tracker.regeocode import regeocode_failed

TEXT = ASSAM_TEXT
NH715 = {("way", 715): {"type": "LineString", "coordinates": [[92.7, 26.3], [93.0, 26.4], [93.3, 26.5]]}}


def ranked(lat, lon, rank, *, cls="place", typ="town", osm_type="node", osm_id=1, addresstype="town", name="X"):
    """A Nominatim hit as the live format=json gives it: with place_rank and addresstype (design §7)."""
    return {**hit(lat, lon, cls=cls, typ=typ, osm_type=osm_type, osm_id=osm_id, name=name),
            "place_rank": rank, "addresstype": addresstype}


def locator(sessions, geometry=None) -> Locator:
    return Locator(Gazetteer(sessions), geometry, sessions)


def ingest(sessions, events, hits, *, geometry=None, text=TEXT, gazetteer=True):
    return ingest_article(sessions, text, extractor=FakeExtractor(events), search=FakeSearch(hits),
                          locator=locator(sessions, geometry) if gazetteer else None,
                          meta=ArticleMeta(published_on=ASSAM_PUBLISHED))


def reports(sessions) -> list[Report]:
    with sessions() as s:
        found = list(s.scalars(select(Report).order_by(Report.id)))
        for r in found:
            _ = r.location, r.event
        return found


def checks(report: Report) -> list[str]:
    return [f["check"] for f in report.flags or []]


# ----------------------------------------------------------------------------- R2 ----

def test_every_located_report_gets_its_district_and_state_codes(sessions, tmp_path):
    """S004-2.1: the district containing the point and its state, on the report and its event."""
    load_assam_gazetteer(sessions, tmp_path)                      # districts only: the state is their parent
    result = ingest(sessions, ASSAM_EVENTS, ASSAM_HITS)
    codes = [(r.admin_source, r.admin2_code, r.admin1_code) for r in reports(sessions)]
    assert codes == [("gadm", "IND.4.7_1", "IND.4_1"), ("gadm", "IND.4.21_1", "IND.4_1"),
                     ("gadm", "IND.4.10_1", "IND.4_1")]
    assert [(r.event.admin_source, r.event.admin2_code, r.event.admin1_code) for r in reports(sessions)] == codes
    assert result.outcomes[1].admin.describe() == "Morigaon (IND.4.21_1), Assam (IND.4_1) [gadm]"


def test_the_state_comes_from_level_one_when_it_is_loaded(sessions, tmp_path):
    """S004-2.1: with states loaded, the level-1 area containing the point gives the state code."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    ingest(sessions, ASSAM_EVENTS[:1], ASSAM_HITS)
    (r,) = reports(sessions)
    assert (r.admin2_code, r.admin1_code) == ("IND.4.7_1", "IND.4_1")


def test_a_region_point_gets_only_its_state(sessions, tmp_path):
    """S004-2.1: a state-level match records the state, not the district its centre happens to be in (design D12)."""
    load_assam_gazetteer(sessions, tmp_path)
    event = make_event(place=None, district=None, state="Assam")
    ingest(sessions, [event], {"Assam": [ranked(26.25, 92.34, 8, cls="boundary", typ="administrative",
                                                osm_type="relation", addresstype="state")]})
    (r,) = reports(sessions)
    assert (r.geocode_precision, r.admin1_code, r.admin2_code) == ("region", "IND.4_1", None)


def test_no_codes_and_no_flags_without_a_gazetteer_for_the_country(sessions, tmp_path):
    """S004-2.2: no boundaries loaded, or none for the event's country: no codes, no location flags, as before."""
    ingest(sessions, [make_event(district="Nagaon")], ASSAM_HITS)              # nothing loaded
    load_assam_gazetteer(sessions, tmp_path)
    israel = make_event(place="Ze'elim", district="Beersheba", state="Southern", country="Israel",
                        country_code="il", deaths=None, displaced=None)
    ingest(sessions, [israel], {"Ze'elim": [hit(31.2, 34.53, osm_id=9)]}, text=TEXT + " Ze'elim")
    for r in reports(sessions):
        assert (r.admin_source, r.admin1_code, r.admin2_code) == (None, None, None)
        assert not set(checks(r)) & {"outside_district", "outside_state", "district_unknown", "state_unknown"}
        assert r.geocode_status == "matched"


def test_a_point_in_no_area_has_no_codes(sessions, tmp_path):
    """S004-2.2: a point outside every area of the gazetteer gets empty codes."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Somewhere", district=None, state=None)],
           {"Somewhere": [hit(20.0, 80.0, osm_id=7)]})
    (r,) = reports(sessions)
    assert (r.admin_source, r.admin1_code, r.admin2_code) == (None, None, None)


# ----------------------------------------------------------------------------- R3 ----

def test_a_point_outside_the_named_district_is_flagged_low(sessions, tmp_path):
    """S004-3.1: the article says Nagaon, the point is in Morigaon, 26 km from Nagaon: flagged, low, to review."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Morigaon", district="Nagaon")], ASSAM_HITS)
    (r,) = reports(sessions)
    (flag,) = [f for f in r.flags if f["check"] == "outside_district"]
    assert flag["field"] == "district"
    assert flag["message"] == ("the point is 26 km outside Nagaon (gadm IND.4.22_1); "
                               "it is in Morigaon (IND.4.21_1)")
    assert (r.confidence, r.review_status, r.event.confidence) == ("low", "pending", "low")


@pytest.mark.parametrize("lon, flagged", [(92.585, False), (92.57, True)])
def test_a_point_within_two_km_of_the_district_is_not_flagged(sessions, tmp_path, lon, flagged):
    """S004-3.1: 1.5 km outside Nagaon's border is within the tolerance; 3 km is not."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Border town", district="Nagaon")],
           {"Border town": [hit(26.3, lon, osm_id=5)]})
    (r,) = reports(sessions)
    assert ("outside_district" in checks(r)) is flagged


def test_a_region_point_is_not_checked_against_the_district(sessions, tmp_path):
    """S004-3.1: only local, landmark and district points are compared with the named district.

    Bilaspur is two districts in different states, so no district point replaces the state-level match; that
    point is hundreds of km from both Bilaspurs, but a state's centre says nothing about the district."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place=None, district="Bilaspur", state="Assam")],
           {"Assam": [ranked(26.25, 92.34, 8, cls="boundary", osm_type="relation", addresstype="state")]})
    (r,) = reports(sessions)
    assert (r.geocode_precision, r.location.geocoder) == ("region", "nominatim")
    assert "outside_district" not in checks(r)


@pytest.mark.parametrize("states", [False, True])
def test_a_point_outside_the_named_state_is_flagged_low(sessions, tmp_path, states):
    """S004-3.2: Morigaon's point is far outside Himachal Pradesh, whether the state is level 1 or its districts."""
    load_assam_gazetteer(sessions, tmp_path, states=states)
    ingest(sessions, [make_event(place="Morigaon", district=None, state="Himachal Pradesh")], ASSAM_HITS)
    (r,) = reports(sessions)
    (flag,) = [f for f in r.flags if f["check"] == "outside_state"]
    assert flag["field"] == "state"
    assert flag["message"].startswith("the point is ")
    assert "km outside Himachal Pradesh (gadm IND.13_1); it is in Assam (IND.4_1)" in flag["message"]
    assert r.confidence == "low"


def test_names_the_gazetteer_lacks_are_flagged_without_lowering_confidence(sessions, tmp_path):
    """S004-3.3: Majuli isn't in the file (newer than it); a region that isn't a state: info flags, still high."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Dhemaji", district="Majuli", state="Upper Assam")], ASSAM_HITS)
    (r,) = reports(sessions)
    assert set(checks(r)) == {"district_unknown", "state_unknown"}
    messages = {f["check"]: f["message"] for f in r.flags}
    assert messages["district_unknown"].startswith("'Majuli' is not a district in the gadm boundaries of IN")
    assert messages["state_unknown"] == "'Upper Assam' is not a state in the gadm boundaries of IN"
    assert (r.confidence, r.review_status) == ("high", None)


def test_location_checks_set_confidence_like_the_other_checks(sessions, tmp_path):
    """S005-3.5: outside_district or outside_state gives low; the unknown flags change nothing."""
    from disaster_tracker.checks import Flag, confidence, needs_review

    assert confidence([Flag("outside_district", "district", "")]) == "low"
    assert confidence([Flag("outside_state", "state", "")]) == "low"
    assert confidence([Flag("zero_figure", "deaths", ""), Flag("district_unknown", "district", "")]) == "medium"
    assert confidence([Flag("district_unknown", "district", ""), Flag("state_unknown", "state", "")]) == "high"
    assert not needs_review([Flag("district_unknown", "district", "")])


def test_a_location_check_never_moves_a_point_or_changes_a_name(sessions, tmp_path):
    """S004-3.5: a flagged report keeps Nominatim's point and the article's district name (rule 4)."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Morigaon", district="Nagaon")], ASSAM_HITS)
    (r,) = reports(sessions)
    assert "outside_district" in checks(r)
    assert (r.location.lat, r.location.lon, r.location.geocoder) == (26.25, 92.34, "nominatim")
    assert (r.district, r.event.district, r.geocode_status) == ("Nagaon", "Nagaon", "matched")


# ----------------------------------------------------------------------------- R5 ----

def test_an_event_nominatim_cant_find_is_placed_in_its_district(sessions, tmp_path):
    """S004-5.1: not found by Nominatim, Morigaon in the gazetteer: the district's inside point, precision district."""
    load_assam_gazetteer(sessions, tmp_path)
    result = ingest(sessions, [make_event(place="Bhuragaon", district="Marigaon")], {})
    (r,) = reports(sessions)
    assert (r.geocode_status, r.geocode_precision, r.geocode_query) == ("matched", "district", "Marigaon")
    assert (r.location.geocoder, r.location.admin_code, r.location.osm_id) == ("gadm", "IND.4.21_1", None)
    assert shapely.box(92.0, 26.1, 92.6, 26.5).contains(shapely.Point(r.location.lon, r.location.lat))
    assert result.outcomes[0].geocode.match.geocoded_from == "Marigaon -> gazetteer/gadm"
    assert (r.admin2_code, r.event.location_id) == ("IND.4.21_1", r.location_id)
    assert checks(r) == []                                         # inside its district: nothing to flag


def test_a_state_level_match_is_replaced_by_the_named_district(sessions, tmp_path):
    """S004-5.1: Nominatim found only Assam, the article names Dhemaji: the district point is closer to the truth."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Silapathar", district="Dhemaji")],
           {"Assam": [ranked(26.2, 92.9, 8, cls="boundary", osm_type="relation", addresstype="state")]})
    (r,) = reports(sessions)
    assert (r.geocode_precision, r.location.admin_code, r.admin2_code) == ("district", "IND.4.7_1", "IND.4.7_1")


def test_a_district_in_two_parts_uses_the_largest_and_a_repeated_name_is_ambiguous(sessions, tmp_path):
    """S004-5.1: GADM's two parts of Anjaw share their state: the larger is used. Two Bilaspurs: no fallback."""
    load_assam_gazetteer(sessions, tmp_path)
    anjaw = make_event(place="Hayuliang", district="Anjaw", state="Arunachal Pradesh")
    bilaspur = make_event(place="Ghumarwin", district="Bilaspur", state=None)
    ingest(sessions, [anjaw, bilaspur], {})
    first, second = reports(sessions)
    assert (first.geocode_status, first.location.admin_code) == ("matched", "Z07.3.1_1")
    assert (second.geocode_status, second.location_id) == ("not_found", None)


def test_with_no_district_the_named_state_is_used(sessions, tmp_path):
    """S004-5.2: not found, no known district, one level-1 area for the state: its inside point, precision region."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    ingest(sessions, [make_event(place="Bhuragaon", district="Majuli", state="Assam")], {})
    (r,) = reports(sessions)
    assert (r.geocode_status, r.geocode_precision, r.location.admin_code) == ("matched", "region", "IND.4_1")
    assert (r.admin1_code, r.admin2_code) == ("IND.4_1", None)


def test_no_state_fallback_without_level_one(sessions, tmp_path):
    """S004-5.2: the state's inside point needs the state's own area; districts alone don't give one."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Bhuragaon", district="Majuli", state="Assam")], {})
    (r,) = reports(sessions)
    assert r.geocode_status == "not_found"


def test_an_error_is_never_replaced_from_the_gazetteer(sessions, tmp_path):
    """S004-5.3: Nominatim didn't answer: the report stays `error`, so `dtrack regeocode` asks again."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest_article(sessions, TEXT, extractor=FakeExtractor([make_event(place="Morigaon", district="Morigaon")]),
                   search=FakeSearch(fail_on={"Morigaon"}), locator=locator(sessions))
    (r,) = reports(sessions)
    assert (r.geocode_status, r.location_id) == ("error", None)


def test_a_gazetteer_point_is_one_location_per_area(sessions, tmp_path):
    """S004-5.3: two events placed in the same district share one location row, like an OSM object."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Bhuragaon", district="Morigaon"),
                      make_event(event_type="landslide", place="Jagiroad", district="Morigaon")], {})
    first, second = reports(sessions)
    assert first.location_id == second.location_id
    with sessions() as s:
        assert len(s.scalars(select(Location)).all()) == 1


# ----------------------------------------------------------------------------- R6 ----

ROAD_EVENT = make_event(event_type="landslide", place=None, landmark="NH 715", district="Nagaon", deaths=None,
                        displaced=None, summary="A landslide closed NH 715 in Nagaon.")
ROAD_HITS = {"NH 715": [ranked(26.4, 93.0, 26, cls="highway", typ="trunk", osm_type="way", osm_id=715,
                               addresstype="road", name="NH 715")]}


def test_a_landmark_line_is_fetched_once_and_stored_on_its_location(sessions, tmp_path):
    """S004-6.1: a road (a way) matched as a landmark: its line is fetched and stored; later reports reuse it."""
    load_assam_gazetteer(sessions, tmp_path)
    geometry = FakeGeometry(NH715)
    ingest(sessions, [ROAD_EVENT, ROAD_EVENT.model_copy(update={"event_type": "flood"})], ROAD_HITS,
           geometry=geometry)
    ingest(sessions, [ROAD_EVENT], ROAD_HITS, geometry=geometry, text=TEXT + " Later.")
    rs = reports(sessions)
    assert geometry.calls == [("way", 715)]                         # once, for three reports of the same road
    assert {r.location_id for r in rs} == {rs[0].location_id}
    line = shapely.from_wkb(rs[0].location.geometry)
    assert line.geom_type == "LineString" and line.coords[0] == (92.7, 26.3)
    assert rs[0].geocode_precision == "landmark"


def test_only_landmark_ways_and_relations_get_a_line(sessions, tmp_path):
    """S004-6.1: towns are points, and so is a landmark that is a node (a hospital); nothing is fetched."""
    hospital = make_event(place=None, landmark="Civil Hospital", district="Nagaon")
    hits = {**ASSAM_HITS, "Civil Hospital": [ranked(26.35, 92.68, 30, cls="amenity", typ="hospital",
                                                    osm_type="node", osm_id=300, addresstype="amenity")]}
    geometry = FakeGeometry(NH715)
    ingest(sessions, [*ASSAM_EVENTS, hospital], hits, geometry=geometry, gazetteer=True)
    assert reports(sessions)[3].geocode_precision == "landmark"
    assert geometry.calls == []


def test_a_failed_line_keeps_the_point_and_locate_tries_again(sessions, tmp_path):
    """S004-6.2: the line can't be fetched: the report is saved with its point and a warning; `locate` gets it."""
    result = ingest(sessions, [ROAD_EVENT], ROAD_HITS, geometry=FakeGeometry(fail=True))
    (r,) = reports(sessions)
    assert (r.geocode_status, r.location.geometry) == ("matched", None)
    assert any("could not be fetched" in w for w in result.warnings)

    geometry = FakeGeometry(NH715)
    locate_stored(sessions, FakeSearch(ROAD_HITS), locator(sessions, geometry))
    (r,) = reports(sessions)
    assert geometry.calls == [("way", 715)] and r.location.geometry is not None


# ----------------------------------------------------------------------------- R7 ----

def test_locate_gives_stored_reports_their_codes_without_the_llm(sessions, tmp_path):
    """S004-7.1: reports saved before the gazetteer get codes and checks; the event follows; no LLM is used."""
    ingest(sessions, ASSAM_EVENTS, ASSAM_HITS, gazetteer=False)
    assert [r.admin2_code for r in reports(sessions)] == [None, None, None]
    load_assam_gazetteer(sessions, tmp_path)

    results = locate_stored(sessions, FakeSearch(ASSAM_HITS), locator(sessions))
    assert [r.status for r in results] == ["changed"] * 3
    assert [(r.admin2_code, r.event.admin2_code) for r in reports(sessions)] == [
        ("IND.4.7_1", "IND.4.7_1"), ("IND.4.21_1", "IND.4.21_1"), ("IND.4.10_1", "IND.4.10_1")]
    assert results[0].changes == ("district code: None → IND.4.7_1", "state code: None → IND.4_1")


def test_locate_asks_nominatim_only_for_what_the_cache_lacks(sessions, tmp_path):
    """S004-7.1: through the geocode cache, a second run asks Nominatim nothing."""
    search = FakeSearch(ASSAM_HITS)
    cached = CachedSearch(search, sessions)
    ingest_article(sessions, TEXT, extractor=FakeExtractor(ASSAM_EVENTS), search=cached)
    asked = len(search.calls)
    locate_stored(sessions, cached, Locator())
    assert len(search.calls) == asked


def test_locate_places_not_found_reports_from_the_gazetteer(sessions, tmp_path):
    """S004-7.1: a report Nominatim never found gets its district point once the boundaries are loaded."""
    ingest(sessions, [make_event(place="Bhuragaon", district="Morigaon")], {}, gazetteer=False)
    load_assam_gazetteer(sessions, tmp_path)
    (result,) = locate_stored(sessions, FakeSearch({}), locator(sessions))
    (r,) = reports(sessions)
    assert (r.geocode_status, r.geocode_precision, r.event.location_id) == ("matched", "district", r.location_id)
    assert "status: not_found → matched" in result.changes


def test_locate_keeps_figure_flags_and_replaces_location_flags(sessions, tmp_path):
    """S004-7.2: a zero_figure flag stays; outside_district comes and goes with the location; confidence follows."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Morigaon", district="Nagaon", deaths=0)], ASSAM_HITS)
    (r,) = reports(sessions)
    assert set(checks(r)) == {"zero_figure", "outside_district"} and r.confidence == "low"

    locate_stored(sessions, FakeSearch({"Morigaon": [hit(26.3, 93.0, osm_id=55)]}), locator(sessions))  # in Nagaon
    (r,) = reports(sessions)
    assert checks(r) == ["zero_figure"]
    assert (r.confidence, r.review_status, r.event.confidence) == ("medium", "pending", "medium")


@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_locate_keeps_a_reviewers_decision(sessions, tmp_path, decision):
    """S004-7.2: accepted or rejected stays, even when a new location flag appears."""
    ingest(sessions, [make_event(place="Morigaon", district="Nagaon")], ASSAM_HITS, gazetteer=False)
    with sessions.begin() as s:
        s.scalars(select(Report)).one().review_status = decision
    load_assam_gazetteer(sessions, tmp_path)
    locate_stored(sessions, FakeSearch(ASSAM_HITS), locator(sessions))
    (r,) = reports(sessions)
    assert ("outside_district" in checks(r), r.confidence, r.review_status) == (True, "low", decision)


def test_locate_clears_pending_when_nothing_is_left_to_review(sessions, tmp_path):
    """S004-7.2: pending only because of a location flag; once the point is inside, nothing is pending."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, [make_event(place="Morigaon", district="Nagaon")], ASSAM_HITS)
    assert reports(sessions)[0].review_status == "pending"
    locate_stored(sessions, FakeSearch({"Morigaon": [hit(26.3, 93.0, osm_id=55)]}), locator(sessions))
    (r,) = reports(sessions)
    assert (r.flags, r.confidence, r.review_status) == ([], "high", None)


def test_a_report_never_checked_gets_no_flags_from_locate(sessions, tmp_path):
    """S004-7.2: a spec 001/002 report (flags NULL, not checked) gets codes but stays unchecked; reextract checks it."""
    ingest(sessions, [make_event(place="Morigaon", district="Nagaon")], ASSAM_HITS, gazetteer=False)
    with sessions.begin() as s:
        report = s.scalars(select(Report)).one()
        report.flags = report.confidence = report.review_status = None
    load_assam_gazetteer(sessions, tmp_path)
    locate_stored(sessions, FakeSearch(ASSAM_HITS), locator(sessions))
    (r,) = reports(sessions)
    assert (r.admin2_code, r.flags, r.confidence, r.review_status) == ("IND.4.21_1", None, None, None)


def test_locate_leaves_a_report_alone_when_geocoding_fails(sessions, tmp_path):
    """S004-7.3: Nominatim fails now: the report keeps its point and codes, and it counts as failed."""
    load_assam_gazetteer(sessions, tmp_path)
    ingest(sessions, ASSAM_EVENTS[:1], ASSAM_HITS)
    before = reports(sessions)[0]
    (result,) = locate_stored(sessions, FakeSearch(fail_on={"Dhemaji"}), locator(sessions))
    after = reports(sessions)[0]
    assert result.status == "failed" and "Nominatim unreachable" in result.error
    assert (after.geocode_status, after.location_id, after.admin2_code) == (
        "matched", before.location_id, "IND.4.7_1")


def test_dtrack_locate_prints_changes_and_a_summary_and_exports_both_layers(sessions, cli_settings, tmp_path,
                                                                            capsys):
    """S004-7.3: per changed report old → new, the counts, both layers; exit 1 when any report failed; no key."""
    ingest(sessions, ASSAM_EVENTS, ASSAM_HITS, gazetteer=False)
    load_assam_gazetteer(sessions, tmp_path)

    assert main(["locate"], settings=cli_settings, search=FakeSearch(ASSAM_HITS, fail_on={"Haflong"})) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "report #1 (Dhemaji, Dhemaji, Assam):\n    district code: None → IND.4.7_1" in out
    assert "report #3 (Haflong, Dima Hasao, Assam): geocoding failed, left as it was" in out
    assert "3 report(s): 2 changed, 0 unchanged, 1 failed" in out
    assert Path(cli_settings.geojson_path).exists() and Path(cli_settings.landmarks_path).exists()

    assert main(["locate"], settings=cli_settings, search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    assert "3 report(s): 1 changed, 2 unchanged, 0 failed" in capsys.readouterr().out


def test_reextract_and_regeocode_locate_as_ingest_does(sessions, tmp_path):
    """S004-7.4: re-extracted reports and a report fixed by regeocode get codes and location checks."""
    load_assam_gazetteer(sessions, tmp_path)
    result = ingest_article(sessions, TEXT, extractor=FakeExtractor(ASSAM_EVENTS),
                            search=FakeSearch(ASSAM_HITS, fail_on={"Haflong"}), locator=locator(sessions),
                            meta=ArticleMeta(published_on=ASSAM_PUBLISHED))
    haflong = reports(sessions)[2]
    assert (haflong.geocode_status, haflong.admin2_code) == ("error", None)

    regeocode_failed(sessions, FakeSearch(ASSAM_HITS), locator(sessions))
    haflong = reports(sessions)[2]
    assert (haflong.geocode_status, haflong.admin2_code, haflong.event.admin2_code) == (
        "matched", "IND.4.10_1", "IND.4.10_1")

    moved = [ASSAM_EVENTS[0].model_copy(update={"district": "Nagaon"})]
    reextract_article(sessions, result.article_id, extractor=FakeExtractor(moved), search=FakeSearch(ASSAM_HITS),
                      locator=locator(sessions))
    (r,) = reports(sessions)
    assert (r.admin2_code, checks(r)) == ("IND.4.7_1", ["outside_district"])


def test_the_ingest_output_shows_the_area(sessions, cli_settings, tmp_path, capsys):
    """S004-8.2: `dtrack ingest` prints the district and state the point is in, with their codes."""
    load_assam_gazetteer(sessions, tmp_path)
    article = tmp_path / "a.txt"
    article.write_text(TEXT, encoding="utf-8")
    assert main(["ingest", str(article)], settings=cli_settings, extractor=FakeExtractor(ASSAM_EVENTS),
                search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    out = capsys.readouterr().out
    assert "  area: Dhemaji (IND.4.7_1), Assam (IND.4_1) [gadm]" in out
    assert "  area: DimaHasao (IND.4.10_1), Assam (IND.4_1) [gadm]" in out


def test_events_with_a_line_go_on_the_landmarks_layer(sessions, cli_settings, tmp_path):
    """S004-6.3: the CLI writes the landmarks layer next to the points, with the same properties."""
    load_assam_gazetteer(sessions, tmp_path)
    article = tmp_path / "a.txt"
    article.write_text(TEXT, encoding="utf-8")
    assert main(["ingest", str(article)], settings=cli_settings, extractor=FakeExtractor([ROAD_EVENT, *ASSAM_EVENTS]),
                search=FakeSearch({**ASSAM_HITS, **ROAD_HITS}), geometry=FakeGeometry(NH715)) == EXIT_OK
    points = json.loads(Path(cli_settings.geojson_path).read_text())
    lines = json.loads(Path(cli_settings.landmarks_path).read_text())
    assert cli_settings.landmarks_path.name == "disaster_landmarks.geojson"
    assert cli_settings.landmarks_path.parent == cli_settings.geojson_path.parent
    assert len(points["features"]) == 4 and len(lines["features"]) == 1
    (road,) = lines["features"]
    assert road["geometry"] == NH715[("way", 715)]
    assert road["properties"] == next(f["properties"] for f in points["features"] if f["properties"]["landmark"])
    with sessions() as s:
        assert s.scalars(select(Event).where(Event.landmark == "NH 715")).one().admin2_code == "IND.4.22_1"
