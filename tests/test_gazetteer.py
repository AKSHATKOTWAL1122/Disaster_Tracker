"""Spec 004, R1 and R2.3: loading official boundaries; finding areas by point and by name."""

import json
import zipfile

import pytest
import shapely
from sqlalchemy import func, select

from conftest import (
    ASSAM_DISTRICTS,
    ASSAM_STATES,
    box,
    gadm2,
    geoboundary,
    load_assam_gazetteer,
    write_boundaries,
)
from disaster_tracker.cli import EXIT_OK, EXIT_USAGE, main
from disaster_tracker.gazetteer import (
    BoundaryFileError,
    Gazetteer,
    GazetteerConflict,
    best_match,
    load,
    loaded,
    place_key,
    read_boundary_file,
)
from disaster_tracker.models import AdminArea


def areas(sessions, **where) -> list[AdminArea]:
    with sessions() as s:
        query = select(AdminArea).order_by(AdminArea.id)
        for name, value in where.items():
            query = query.where(getattr(AdminArea, name) == value)
        return list(s.scalars(query))


def count(sessions) -> int:
    with sessions() as s:
        return s.scalar(select(func.count()).select_from(AdminArea))


# ----------------------------------------------------------------------------- R1 ----

def test_gadm_and_geoboundaries_files_are_read_plain_or_zipped(sessions, tmp_path):
    """S004-1.1: GADM and geoBoundaries layouts, .json or in a .zip, levels 1 and 2, told apart by their properties."""
    plain = write_boundaries(tmp_path / "gadm41_IND_2.json", ASSAM_DISTRICTS)
    zipped = tmp_path / "gadm41_IND_2.json.zip"
    with zipfile.ZipFile(zipped, "w") as archive:
        archive.write(plain, "gadm41_IND_2.json")
    states = write_boundaries(tmp_path / "gadm41_IND_1.json", ASSAM_STATES)
    gb = write_boundaries(tmp_path / "geoBoundaries-ISR-ADM2.geojson",
                          [geoboundary("ISR-1", "Beersheba", 2, box(34.2, 30.5, 35.4, 31.6), group="ISR")])

    for path, source, level, n in ((plain, "gadm", 2, 9), (zipped, "gadm", 2, 9), (states, "gadm", 1, 3),
                                   (gb, "geoboundaries", 2, 1)):
        bf = read_boundary_file(path)
        assert (bf.source, bf.level, len(bf.areas)) == (source, level, n), path.name


def test_a_load_needs_no_key_and_no_network(sessions, cli_settings, tmp_path, capsys):
    """S004-1.1: `dtrack gazetteer load` works offline and without an API key (the offline suite blocks both)."""
    path = write_boundaries(tmp_path / "gadm41_IND_2.json", ASSAM_DISTRICTS)
    assert main(["gazetteer", "load", str(path)], settings=cli_settings) == EXIT_OK
    assert "Loaded 9 district area(s) (level 2) for IN" in capsys.readouterr().out
    assert count(sessions) == 9


def test_a_zip_must_hold_exactly_one_geojson(tmp_path):
    """S004-1.1: a zip with two GeoJSON files is refused."""
    zipped = tmp_path / "two.zip"
    with zipfile.ZipFile(zipped, "w") as archive:
        archive.writestr("a.json", "{}")
        archive.writestr("b.geojson", "{}")
    with pytest.raises(BoundaryFileError, match="exactly one"):
        read_boundary_file(zipped)


def test_every_area_is_stored_with_its_codes_names_parent_and_shape(sessions, tmp_path):
    """S004-1.2: code, name, variants (| and ,), parent, HASC, ISO country, box, inside point, km², WKB; NA missing."""
    load_assam_gazetteer(sessions, tmp_path)
    morigaon, = areas(sessions, code="IND.4.21_1")
    assert (morigaon.source, morigaon.level, morigaon.name, morigaon.country_code) == ("gadm", 2, "Morigaon", "in")
    assert (morigaon.parent_code, morigaon.parent_name, morigaon.alt_code) == ("IND.4_1", "Assam", "IN.AS.MA")
    assert morigaon.variant_names == []                              # "NA", and NL_NAME "NA": nothing
    assert (morigaon.min_lon, morigaon.min_lat, morigaon.max_lon, morigaon.max_lat) == (92.0, 26.1, 92.6, 26.5)
    shape = shapely.from_wkb(morigaon.geometry)
    assert shape.equals(shapely.geometry.shape(box(92.0, 26.1, 92.6, 26.5)))
    assert shape.contains(shapely.Point(morigaon.label_lon, morigaon.label_lat))
    assert morigaon.area_km2 == pytest.approx(0.6 * 111.32 * 0.8965 * 0.4 * 110.574, rel=0.01)   # ≈ 2,650 km²
    assert morigaon.source_file == "gadm41_IND_2.json"

    kamrup, = areas(sessions, code="IND.4.15_1")
    assert kamrup.variant_names == ["Kampur", "Ramrup"]              # split at ","
    nagaon, = areas(sessions, code="IND.4.22_1")
    assert (nagaon.variant_names, nagaon.alt_code) == (["Nowgong"], None)


def test_variant_names_are_split_at_pipes_and_commas(tmp_path):
    """S004-1.2: GADM separates variant names with | and sometimes with , (both occur in the India file)."""
    path = write_boundaries(tmp_path / "x.json", [gadm2("IND.1.1_1", "Visakhapatnam", box(83, 17, 84, 18),
                                                        variants="Fisakapatnam|Vizagapatam, Visakha")])
    assert read_boundary_file(path).areas[0].variants == ("Fisakapatnam", "Vizagapatam", "Visakha")


def test_gadm_codes_for_disputed_areas_take_the_files_country(sessions, tmp_path):
    """S004-1.3: a Z07 feature in the India file is in IN; with no ISO country in the file, --country decides."""
    load_assam_gazetteer(sessions, tmp_path)
    assert areas(sessions, code="Z07.3.1_1")[0].country_code == "in"

    only_z = write_boundaries(tmp_path / "z.json", [ASSAM_DISTRICTS[-1]])
    with pytest.raises(BoundaryFileError, match="Z07 country code, which is not an ISO country; give the country"):
        read_boundary_file(only_z)
    assert read_boundary_file(only_z, country="IN").areas[0].country_code == "in"
    with pytest.raises(BoundaryFileError, match="not a two-letter ISO country"):
        read_boundary_file(only_z, country="xx")


def test_geoboundaries_countries_come_from_shape_group(tmp_path):
    """S004-1.3: geoBoundaries' shapeGroup is the ISO alpha-3 code; its shapeISO is kept as the other code."""
    path = write_boundaries(tmp_path / "gb.geojson", [geoboundary("ISR-S", "Southern District", 1,
                                                                  box(34.2, 29.5, 35.5, 31.6), group="ISR",
                                                                  iso="IL-D")])
    area = read_boundary_file(path).areas[0]
    assert (area.country_code, area.alt_code, area.parent_code) == ("il", "IL-D", None)


@pytest.mark.parametrize("change, problem", [
    (lambda c: {"type": "Feature"}, "not a GeoJSON FeatureCollection"),
    (lambda c: {**c, "features": []}, "has no features"),
    (lambda c: {**c, "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3857"}}},
     "not longitude/latitude"),
    (lambda c: {**c, "features": [{"type": "Feature", "properties": {"name": "x"}, "geometry": None}]},
     "unknown layout"),
    (lambda c: _set(c, 0, "GID_2", "NA"), "feature 1 (Dhemaji): no code"),
    (lambda c: _set(c, 1, "NAME_2", ""), "feature 2: no name"),
    (lambda c: _set(c, 2, "GID_2", "IND.4.7_1"), "feature 3 (Nagaon): code IND.4.7_1 also used by feature 1"),
    (lambda c: _geometry(c, 0, {"type": "Point", "coordinates": [94.5, 27.5]}), "geometry is Point"),
    (lambda c: _geometry(c, 0, box(194.2, 27.3, 195.5, 27.9)), "coordinates outside longitude"),
    (lambda c: {**c, "features": [{"type": "Feature", "geometry": box(0, 0, 1, 1),
                                   "properties": {"GID_0": "IND", "NAME_0": "India"}}]}, "level 0"),
    (lambda c: {**c, "features": c["features"] + [ASSAM_STATES[0]]}, "different levels"),
])
def test_an_unusable_file_is_refused_whole_and_changes_nothing(sessions, cli_settings, tmp_path, change, problem):
    """S004-1.4: any problem refuses the whole file, naming the feature and the problem; the database is unchanged."""
    load_assam_gazetteer(sessions, tmp_path)
    before = count(sessions)
    collection = json.loads(json.dumps({"type": "FeatureCollection", "features": ASSAM_DISTRICTS[:3]}))
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(change(collection)), encoding="utf-8")

    with pytest.raises(BoundaryFileError, match=problem.replace("(", r"\(").replace(")", r"\)")):
        read_boundary_file(path)
    assert main(["gazetteer", "load", str(path)], settings=cli_settings) == EXIT_USAGE
    assert count(sessions) == before


def _set(collection: dict, index: int, key: str, value: str) -> dict:
    collection["features"][index]["properties"][key] = value
    return collection


def _geometry(collection: dict, index: int, geometry: dict) -> dict:
    collection["features"][index]["geometry"] = geometry
    return collection


def test_an_invalid_polygon_is_repaired_and_counted(tmp_path):
    """S004-1.4: a self-crossing polygon is made valid (its polygon parts kept) and the repair is reported."""
    bowtie = {"type": "Polygon", "coordinates": [[[92, 26], [93, 27], [93, 26], [92, 27], [92, 26]]]}
    bf = read_boundary_file(write_boundaries(tmp_path / "x.json", [gadm2("IND.4.1_1", "Bow", bowtie)]))
    assert bf.repaired == 1
    assert bf.areas[0].geometry.is_valid and bf.areas[0].geometry.area == pytest.approx(0.5)


def test_reloading_replaces_that_source_level_and_country(sessions, tmp_path):
    """S004-1.5: loading again replaces the same source's areas of that level and country, in one go."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    load(sessions, read_boundary_file(write_boundaries(tmp_path / "fewer.json", ASSAM_DISTRICTS[:2])))
    assert [a.code for a in areas(sessions, level=2)] == ["IND.4.7_1", "IND.4.21_1"]
    assert len(areas(sessions, level=1)) == 3                        # the other level is untouched


def test_one_source_per_country_unless_replaced(sessions, cli_settings, tmp_path, capsys):
    """S004-1.5: a second source for the same country is refused, changing nothing; --replace swaps it in."""
    load_assam_gazetteer(sessions, tmp_path)
    gb = write_boundaries(tmp_path / "gb.geojson", [geoboundary("GB-1", "Morigaon", 2, box(92.0, 26.1, 92.6, 26.5))])
    with pytest.raises(GazetteerConflict, match="already has gadm for IN"):
        load(sessions, read_boundary_file(gb))
    assert {a.source for a in areas(sessions)} == {"gadm"}

    assert main(["gazetteer", "load", str(gb)], settings=cli_settings) == EXIT_USAGE
    assert "--replace" in capsys.readouterr().err
    assert {a.source for a in areas(sessions)} == {"gadm"}
    assert main(["gazetteer", "load", str(gb), "--replace"], settings=cli_settings) == EXIT_OK
    assert [(a.source, a.code) for a in areas(sessions)] == [("geoboundaries", "GB-1")]


def test_another_countrys_source_is_left_alone(sessions, tmp_path):
    """S004-1.5: one source per country, not per database: Israel from geoBoundaries next to India from GADM."""
    load_assam_gazetteer(sessions, tmp_path)
    load(sessions, read_boundary_file(write_boundaries(tmp_path / "isr.geojson", [
        geoboundary("ISR-1", "Beersheba", 2, box(34.2, 30.5, 35.4, 31.6), group="ISR")])))
    assert {(a.source, a.country_code) for a in areas(sessions)} == {("gadm", "in"), ("geoboundaries", "il")}


@pytest.mark.parametrize("order", [("ADM2", "ADM1"), ("ADM1", "ADM2")])
def test_districts_get_the_state_that_contains_them(sessions, tmp_path, order):
    """S004-1.6: geoBoundaries districts have no parent; loading the states, in either order, gives them one."""
    files = {
        "ADM2": write_boundaries(tmp_path / "adm2.geojson", [
            geoboundary("D-MOR", "Morigaon", 2, box(92.0, 26.1, 92.6, 26.5)),
            geoboundary("D-BIL", "Bilaspur", 2, box(76.5, 31.2, 77.0, 31.6))]),
        "ADM1": write_boundaries(tmp_path / "adm1.geojson", [
            geoboundary("S-AS", "Assam", 1, box(89.7, 24.1, 96.1, 28.0), iso="IN-AS"),
            geoboundary("S-HP", "Himachal Pradesh", 1, box(75.5, 30.3, 79.0, 33.3))]),
    }
    results = [load(sessions, read_boundary_file(files[name])) for name in order]
    assert results[-1].parents_filled == 2
    assert {(a.name, a.parent_code, a.parent_name) for a in areas(sessions, level=2)} == {
        ("Morigaon", "S-AS", "Assam"), ("Bilaspur", "S-HP", "Himachal Pradesh")}


def test_gadm_parents_come_from_the_file(sessions, tmp_path):
    """S004-1.6: GADM districts already name their state; loading level 1 doesn't overwrite that."""
    result = load(sessions, read_boundary_file(write_boundaries(tmp_path / "l1.json", ASSAM_STATES)))
    load_assam_gazetteer(sessions, tmp_path)
    assert result.parents_filled == 0
    assert areas(sessions, code="Z07.3.1_1")[0].parent_code == "Z07.3_1"


def test_list_shows_what_is_loaded(cli_settings, tmp_path, capsys):
    """S004-1.7: `dtrack gazetteer` lists each source, country and level with its count, file and time."""
    assert main(["gazetteer"], settings=cli_settings) == EXIT_OK
    assert "No boundaries loaded" in capsys.readouterr().out

    path2 = write_boundaries(tmp_path / "gadm41_IND_2.json", ASSAM_DISTRICTS)
    path1 = write_boundaries(tmp_path / "gadm41_IND_1.json", ASSAM_STATES)
    assert main(["gazetteer", "load", str(path2)], settings=cli_settings) == EXIT_OK
    out = capsys.readouterr().out
    assert "Run `dtrack locate`" in out
    assert main(["gazetteer", "load", str(path1)], settings=cli_settings) == EXIT_OK
    capsys.readouterr()

    assert main(["gazetteer", "list"], settings=cli_settings) == EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[:6] == ["gadm", "IN", "level", "1", "(state):", "3"]
    assert "from gadm41_IND_1.json" in lines[0]
    assert lines[1].split()[:6] == ["gadm", "IN", "level", "2", "(district):", "9"]


def test_loaded_summarises_per_source_country_and_level(sessions, tmp_path):
    """S004-1.7: the summary behind `dtrack gazetteer`."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    assert [(r.source, r.country_code, r.level, r.count) for r in loaded(sessions)] == [
        ("gadm", "in", 1, 3), ("gadm", "in", 2, 9)]


# ----------------------------------------------------------------------- R2.3 ----

@pytest.mark.parametrize("a, b", [
    ("Kamrup Metropolitan", "KamrupMetropolitan"),
    ("kamrup metropolitan district", "KamrupMetropolitan"),
    ("Lahaul & Spiti", "Lahaul and Spiti"),
    ("Lahul&Spiti", "lahul and spiti"),
    ("Morigaon Zila", "Morigaon"),
    ("Y.S.R.", "YSR"),
    ("Kaṇṇūr", "Kannur"),
])
def test_names_compare_without_case_accents_spaces_or_punctuation(a, b):
    """S004-2.3: case, accents, spaces and punctuation are ignored; & is 'and'; the word district/zila is dropped."""
    assert place_key(a) == place_key(b)


def test_district_alone_is_still_a_name():
    """S004-2.3: a place called just 'District' keeps its only word."""
    assert place_key("District") == "district"


def test_a_misspelling_matches_only_when_close_and_unambiguous():
    """S004-2.3: ≥ 0.85 similar and one best name: Marigaon → Morigaon. A tie or a distant name matches nothing."""
    pool = [(frozenset({"morigaon"}), "MOR"), (frozenset({"nagaon", "nowgong"}), "NAG")]
    assert best_match("marigaon", pool) == ["MOR"]                   # 0.875
    assert best_match("dhemaji", pool) == []
    assert best_match("", pool) == []
    # "abcdefghz" is 0.889 similar to both "abcdefghx" and "abcdefghy":
    tie = [(frozenset({"abcdefghx"}), "X"), (frozenset({"abcdefghy"}), "Y")]
    assert best_match("abcdefghz", tie) == []                        # two areas: ambiguous
    same_area = [(frozenset({"abcdefghx", "abcdefghy"}), "XY"), (frozenset({"morigaon"}), "MOR")]
    assert best_match("abcdefghz", same_area) == ["XY"]              # a name and its variant: one area
    twins = [(frozenset({"bilaspur"}), "HP"), (frozenset({"bilaspur"}), "CG")]
    assert best_match("bilaspura", twins) == ["HP", "CG"]            # one name, two areas: both, as for an exact match


def test_districts_are_found_by_name_first_within_the_named_state(sessions, tmp_path):
    """S004-2.3: names, variants and squashed spellings; the state narrows a repeated name; else the whole country."""
    load_assam_gazetteer(sessions, tmp_path)
    g = Gazetteer(sessions)

    def codes(district, state=None):
        return sorted(a.code for a in g.districts(district, state, "in"))

    assert codes("Morigaon", "Assam") == ["IND.4.21_1"]
    assert codes("Marigaon", "Assam") == ["IND.4.21_1"]              # OSM's spelling
    assert codes("Nowgong") == ["IND.4.22_1"]                        # a variant name
    assert codes("Kamrup Metropolitan district", "Assam") == ["IND.4.15_1"]
    assert codes("Dima Hasao", "Assam") == ["IND.4.10_1"]
    assert codes("Bilaspur", "Himachal Pradesh") == ["IND.13.1_1"]
    assert codes("Bilaspur") == ["IND.13.1_1", "IND.7.7_1"]
    assert codes("Bilaspur", "Meghalaya") == ["IND.13.1_1", "IND.7.7_1"]   # state not found: the whole country
    assert codes("Morigaon", "Himachal Pradesh") == ["IND.4.21_1"]    # not in that state: the whole country
    assert codes("Anjaw", "Arunachal Pradesh") == ["IND.3.1_1", "Z07.3.1_1"]
    assert codes("Majuli", "Assam") == []
    assert g.districts("Morigaon", "Assam", "il") == []              # only in the event's country


def test_states_are_found_from_level_one_or_from_the_districts_parents(sessions, tmp_path):
    """S004-2.3: a state name matches level-1 areas, or the state names GADM's districts carry."""
    load_assam_gazetteer(sessions, tmp_path)                         # level 2 only
    g = Gazetteer(sessions)
    assert g.state_codes("Assam", "in") == {"IND.4_1"}
    assert g.state_codes("Arunachal Pradesh", "in") == {"IND.3_1", "Z07.3_1"}
    assert g.state_codes("Meghalaya", "in") == set()
    assert {a.code for a in g.states({"IND.4_1"}, "in")} == {
        "IND.4.7_1", "IND.4.21_1", "IND.4.22_1", "IND.4.10_1", "IND.4.15_1"}

    load_assam_gazetteer(sessions, tmp_path, states=True)
    g = Gazetteer(sessions)
    assert [a.code for a in g.states({"IND.4_1"}, "in")] == ["IND.4_1"]


def test_the_area_containing_a_point_and_the_distance_to_an_area(sessions, tmp_path):
    """S004-2.3 (lookups behind R2, R3): the district containing a point; km to an area, 0 inside."""
    load_assam_gazetteer(sessions, tmp_path)
    g = Gazetteer(sessions)
    assert g.containing(92.34, 26.25, 2).code == "IND.4.21_1"
    assert g.containing(80.0, 10.0, 2) is None
    morigaon = g.named("Morigaon", "in", 2)
    assert g.distance_km(morigaon, 92.34, 26.25) == 0
    # 0.1° of longitude east of the border at latitude 26.3: 0.1 × 111.32 × cos(26.3°) ≈ 9.98 km
    assert g.distance_km(morigaon, 92.7, 26.3) == pytest.approx(0.1 * 111.32 * 0.8965, rel=0.01)


def test_where_two_files_overlap_the_smaller_area_contains_the_point(sessions, tmp_path):
    """S004-2.1: a neighbour's file overlaps Dhemaji at the border: the point gets the smaller area (design §5)."""
    load_assam_gazetteer(sessions, tmp_path)
    neighbour = gadm2("BTN.1.1_1", "Wide", box(94.0, 27.5, 97.0, 29.0), state="North", gid1="BTN.1_1", gid0="BTN")
    load(sessions, read_boundary_file(write_boundaries(tmp_path / "gadm41_BTN_2.json", [neighbour])))
    g = Gazetteer(sessions)
    assert g.containing(94.6, 27.7, 2).code == "IND.4.7_1"           # in both: Dhemaji is the smaller
    assert g.containing(95.8, 28.5, 2).code == "BTN.1.1_1"           # only in the neighbour's
