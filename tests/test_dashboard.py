"""Spec 008, R2–R4 and R5.2: the web dashboard. The page runs in Streamlit's own test runner, offline."""

from __future__ import annotations

import html as html_lib
import json
import re
import socket
import subprocess
import sys
import time
from dataclasses import replace
from datetime import date

import pytest
import streamlit as st
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from streamlit.testing.v1 import AppTest

from conftest import (
    REAL_SLEEP,
    SPEC008_HITS,
    FakeGeometry,
    _real_getaddrinfo,
    hit,
    ingest_report,
    load_assam_gazetteer,
    make_event,
)
from disaster_tracker.cli import EXIT_OK, EXIT_USAGE, main
from disaster_tracker.config import ConfigError, load_settings
from disaster_tracker.dashboard import (
    APP,
    FAMILY_COLOURS,
    OTHER_COLOUR,
    Filters,
    StreamlitLauncher,
    Tiles,
    build_map,
    child_environment,
    colour,
    counts_text,
    figure_text,
    filter_events,
    html,
    is_local,
    load_map_data,
    popup_html,
    streamlit_command,
    tiles_of,
)
from disaster_tracker.db import make_engine, session_factory
from disaster_tracker.export import export_geojson
from disaster_tracker.models import Article, Base, Event
from disaster_tracker.review import REJECTED, decide
from disaster_tracker.summary import DAY, WEEK, Period, build_summary, md, to_markdown

NASTY = ("**bold** [x](javascript:alert(1)) <img src=x onerror=alert(1)> \"quoted\" 'single' $x$ ${alert(1)} "
         "`tick` \\ www.evil.example </div><script>alert(2)</script>\n# Heading")
RIVER_LINE = {("relation", 900): {"type": "LineString", "coordinates": [[90.5, 26.1], [92.3, 26.3], [94.6, 27.2]]}}
HITS = {**SPEC008_HITS, "Brahmaputra": [{
    **hit(26.3, 92.3, cls="waterway", typ="river", osm_type="relation", osm_id=900, name="Brahmaputra, Assam, India"),
    "place_rank": 19, "addresstype": "river"}]}


def dec(day: int) -> date:
    return date(2026, 12, day)


def assam(sessions, tmp_path) -> dict[str, int]:
    """Three events on the map (one waiting for review, one a river with its line), and three that aren't: one with
    no point, one past, one rejected. Returns their event IDs by name."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    ids = {}
    ids["dhemaji"] = ingest_report(sessions, make_event(date="2026-12-03", deaths=6, displaced=12000),
                                   published=dec(3), outlet="The Assam Tribune",
                                   url="https://example.org/dhemaji").outcomes[0].event_id
    ids["haflong"] = ingest_report(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                                       date="2026-12-01", deaths=3, displaced=None),
                                   published=dec(1), accept=False).outcomes[0].event_id
    ids["river"] = ingest_report(sessions, make_event(place=None, landmark="Brahmaputra", district="Morigaon",
                                                     date="2026-12-02", deaths=None, displaced=3000),
                                 published=dec(2), hits=HITS, geometry=FakeGeometry(RIVER_LINE),
                                 url="https://example.org/river").outcomes[0].event_id
    # Not found, and in no loaded boundary: no point at all.
    ids["nowhere"] = ingest_report(sessions, make_event(place="Nowhereville", district=None, state=None,
                                                       country="Bhutan", country_code="bt", date="2026-12-03"),
                                   published=dec(3), hits={}).outcomes[0].event_id
    ids["past"] = ingest_report(sessions, make_event(place="Silchar", district="Cachar", date="2026-12-03",
                                                    is_current_event=False), published=dec(3)).outcomes[0].event_id
    rejected = ingest_report(sessions, make_event(place="Barpeta", district="Barpeta", date="2026-12-03"),
                             published=dec(3))
    decide(sessions, {rejected.outcomes[0].report_id: REJECTED})
    ids["rejected"] = rejected.outcomes[0].event_id
    return ids


def snapshot(sessions) -> dict[str, list]:
    with sessions() as session:
        return {t.name: [tuple(row) for row in session.execute(select(t).order_by(*t.primary_key.columns))]
                for t in Base.metadata.sorted_tables}


def circle_markers(page: str) -> list[tuple[float, float, dict]]:
    """(lat, lon, options) of every circle marker in a rendered Folium page."""
    found = re.findall(r"L\.circleMarker\(\s*\[([-\d.]+),\s*([-\d.]+)\],\s*(\{.*?\})\s*\)", page, re.DOTALL)
    return [(float(lat), float(lon), json.loads(options)) for lat, lon, options in found]


class FakeLauncher:
    def __init__(self, free: bool = True):
        self.free = free
        self.checked: list[tuple[str, int]] = []
        self.command: list[str] | None = None
        self.env: dict[str, str] | None = None

    def port_free(self, host: str, port: int) -> bool:
        self.checked.append((host, port))
        return self.free

    def run(self, command: list[str], env: dict[str, str]) -> int:
        self.command, self.env = command, env
        return 0


def options(command: list[str]) -> dict[str, str]:
    """`--name value` pairs after `streamlit run APP`."""
    rest = command[5:]
    return dict(zip(rest[::2], rest[1::2], strict=True))


@pytest.fixture
def page(monkeypatch, database_url):
    """The dashboard page in Streamlit's test runner, on the test's database. Streamlit's runner waits with
    time.sleep (conftest); the page's engine cache is emptied afterwards."""
    monkeypatch.setattr(time, "sleep", REAL_SLEEP)
    monkeypatch.setenv("DT_DATABASE_URL", database_url)

    def run() -> AppTest:
        app = AppTest.from_file(str(APP), default_timeout=60).run()
        assert not app.exception, app.exception
        return app

    yield run
    st.cache_resource.clear()


def iframe_page(app: AppTest) -> str:
    frames = app.get("iframe")
    assert len(frames) == 1
    return frames[0].proto.srcdoc


# ----------------------------------------------------------------------------- R2 ----

def test_the_dashboard_command_starts_streamlit_on_the_configured_database(cli_settings, capsys):
    """S008-2.1: `dtrack dashboard` starts the page with Streamlit on the configured database at localhost:8501 (or
    --port), prints its address, and exits 0 when it stops."""
    launcher = FakeLauncher()
    assert main(["dashboard"], settings=cli_settings, launcher=launcher) == EXIT_OK
    assert launcher.command[:5] == [sys.executable, "-m", "streamlit", "run", str(APP)] and APP.is_file()
    assert options(launcher.command)["--server.port"] == "8501"
    assert launcher.env["DT_DATABASE_URL"] == cli_settings.database_url
    out = capsys.readouterr().out
    assert "at http://localhost:8501." in out and "Control+C stops it" in out

    assert main(["dashboard", "--port", "8600"], settings=cli_settings, launcher=launcher) == EXIT_OK
    assert options(launcher.command)["--server.port"] == "8600" and launcher.checked[-1] == ("localhost", 8600)
    assert "http://localhost:8600" in capsys.readouterr().out


def test_control_c_stops_streamlit_and_exits_0(monkeypatch):
    """S008-2.1: the launcher waits for Streamlit; on Control+C it lets it stop (or kills it after a wait), and the
    command exits 0."""
    class Process:
        def __init__(self, answers):
            self.answers, self.killed, self.waits = list(answers), False, []

        def wait(self, timeout=None):
            self.waits.append(timeout)
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        def kill(self):
            self.killed = True

    started = []

    def popen(answers):
        def make(command, env):
            started.append((command, env))
            return process
        process = Process(answers)
        monkeypatch.setattr(subprocess, "Popen", make)
        return process

    popen([0])
    assert StreamlitLauncher().run(["streamlit"], {"A": "1"}) == 0 and started == [(["streamlit"], {"A": "1"})]
    stopped = popen([KeyboardInterrupt(), 0])
    assert StreamlitLauncher().run(["streamlit"], {}) == 0 and stopped.waits == [None, 10] and not stopped.killed
    stuck = popen([KeyboardInterrupt(), subprocess.TimeoutExpired("streamlit", 10), -9])
    assert StreamlitLauncher().run(["streamlit"], {}) == 0 and stuck.killed


def test_it_listens_on_this_computer_without_statistics_or_an_email_prompt(cli_settings, capsys):
    """S008-2.2: localhost unless --host; then a warning that there is no login. Streamlit's usage statistics and
    email prompt are turned off, with option names Streamlit knows."""
    from streamlit import config

    command = streamlit_command("localhost", 8501)
    given = options(command)
    assert given["--server.address"] == "localhost"
    assert given["--browser.gatherUsageStats"] == "false"
    assert given["--server.showEmailPrompt"] == "false" and given["--server.headless"] == "true"
    known = config.get_config_options()
    assert all(name.removeprefix("--") in known for name in given)
    assert known["browser.gatherUsageStats"].default_val is True          # why it must be given

    launcher = FakeLauncher()
    assert main(["dashboard"], settings=cli_settings, launcher=launcher) == EXIT_OK
    assert "warning" not in capsys.readouterr().err
    assert main(["dashboard", "--host", "0.0.0.0"], settings=cli_settings, launcher=launcher) == EXIT_OK
    assert options(launcher.command)["--server.address"] == "0.0.0.0"
    captured = capsys.readouterr()
    assert "anyone who can reach this computer on port 8501 can read every article" in captured.err
    assert "There is no login." in captured.err and "http://localhost:8501 on it" in captured.out
    assert [is_local(h) for h in ("localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0", "192.168.1.5")] == [
        True, True, True, True, False, False]


def test_a_busy_or_impossible_port_starts_nothing(cli_settings, capsys, monkeypatch):
    """S008-2.3: a port in use, or outside 1–65535: exit 2, a message, nothing started."""
    for port in ("0", "65536", "-1"):
        launcher = FakeLauncher()
        assert main(["dashboard", "--port", port], settings=cli_settings, launcher=launcher) == EXIT_USAGE
        assert launcher.command is None and launcher.checked == []
        assert "from 1 to 65535" in capsys.readouterr().err
    busy = FakeLauncher(free=False)
    assert main(["dashboard"], settings=cli_settings, launcher=busy) == EXIT_USAGE
    assert busy.command is None and "Choose another with --port" in capsys.readouterr().err

    # The real check binds the address, as the server will. Numeric addresses need no lookup on the network.
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: _real_getaddrinfo(host, *a, **k)
                        if host in ("127.0.0.1", "192.0.2.1") else pytest.fail(f"looked up {host}"))
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert StreamlitLauncher().port_free("127.0.0.1", port) is False
    assert StreamlitLauncher().port_free("127.0.0.1", port) is True
    assert StreamlitLauncher().port_free("192.0.2.1", port) is False         # not an address of this computer


def test_the_dashboard_reads_through_a_connection_that_refuses_writes(sessions, database_url, tmp_path, page):
    """S008-2.4: no use of the page changes a row, and the database refuses a write through its connection (SQLite
    and, with DT_TEST_POSTGRES, PostgreSQL)."""
    ids = assam(sessions, tmp_path)
    before = snapshot(sessions)

    engine = make_engine(database_url, read_only=True)
    reader = session_factory(engine)
    with reader() as s:
        assert s.get(Event, ids["dhemaji"]) is not None                            # reading works
    with pytest.raises(DBAPIError), reader.begin() as s:
        s.execute(update(Event).values(summary="changed"))
    with pytest.raises(DBAPIError), reader.begin() as s:
        s.add(Article(text="x", fingerprint="f" * 64))
    with pytest.raises(DBAPIError), engine.begin() as c:
        c.execute(text("DELETE FROM reports"))
    engine.dispose()

    app = page()
    app.multiselect(key="hazards").select("landslide").run()
    app.multiselect(key="hazards").unselect("landslide").run()
    app.checkbox(key="by_date").check().run()
    app.selectbox(key="event").select(ids["river"]).run()
    app.radio(key="period").set_value(WEEK).run()
    app.date_input(key="last_day").set_value(dec(3)).run()
    assert not app.exception
    assert snapshot(sessions) == before


# ----------------------------------------------------------------------------- R3 ----

def test_the_map_shows_the_map_layer_read_at_each_load(sessions, tmp_path, page):
    """S008-3.1: one marker per feature of disaster_events.geojson at its point, the landmarks layer's lines as a
    layer that can be turned off, nothing else; read at each load, so a saved event shows without an export."""
    ids = assam(sessions, tmp_path)
    points, lines = tmp_path / "events.geojson", tmp_path / "landmarks.geojson"
    export_geojson(sessions, points, lines)
    features = json.loads(points.read_text(encoding="utf-8"))["features"]
    landmarks = json.loads(lines.read_text(encoding="utf-8"))["features"]

    data = load_map_data(sessions)
    assert [(m.id, m.lon, m.lat) for m in data.markers] == [
        (f["properties"]["id"], *f["geometry"]["coordinates"]) for f in features]
    assert {m.id for m in data.markers} == {ids["dhemaji"], ids["haflong"], ids["river"]}
    assert list(data.landmarks) == [(f["properties"]["id"], f["geometry"]) for f in landmarks]
    assert data.landmarks and data.landmarks[0][0] == ids["river"]

    app = page()
    shown = iframe_page(app)
    assert sorted((lat, lon) for lat, lon, _ in circle_markers(shown)) == sorted(
        (f["geometry"]["coordinates"][1], f["geometry"]["coordinates"][0]) for f in features)
    assert '"Roads, rivers and sites"' in shown and "L.control.layers" in shown
    # The switcher offers the two overlays, folded into a button so it doesn't cover popups.
    assert re.search(r"base_layers : \{\s*\},\s*overlays :  \{\s*\"Roads, rivers and sites\" : \w+,\s*"
                     r"\"Events\" : \w+,\s*\}", shown)
    assert '"collapsed": true' in shown
    assert "[90.5, 26.1], [92.3, 26.3], [94.6, 27.2]" in shown

    tezpur = {"Tezpur": [hit(26.63, 92.80, cls="place", typ="town", osm_type="node", osm_id=107)]}
    ingest_report(sessions, make_event(place="Tezpur", district="Sonitpur", date="2026-12-04"), published=dec(4),
                  hits=tezpur)
    again = app.run()                                     # a reload: the new event, with no export run
    assert any("Showing **4** of the 4 events on the map." in m.value for m in again.markdown)
    assert len(circle_markers(iframe_page(again))) == 4


def test_markers_are_coloured_by_hazard_family_with_a_legend_and_hollow_when_waiting(sessions, tmp_path):
    """S008-3.2: a colour per hazard family (EM-DAT type), a legend, and a hollow marker for an event with a report
    waiting for review."""
    assert colour("flood") == colour("flash_flood") == colour("cloudburst") == FAMILY_COLOURS["Flood"]
    assert colour("cyclone") == colour("storm") == FAMILY_COLOURS["Storm"]
    assert colour("landslide") == FAMILY_COLOURS["Mass movement (wet)"] and colour("other") == OTHER_COLOUR
    assert len(set(FAMILY_COLOURS.values()) | {OTHER_COLOUR}) == len(FAMILY_COLOURS) + 1

    ids = assam(sessions, tmp_path)
    data = load_map_data(sessions)
    shown = build_map(data.markers, data).get_root().render()
    by_point = {(m.lat, m.lon): m for m in data.markers}
    for lat, lon, opts in circle_markers(shown):
        marker = by_point[(lat, lon)]
        assert opts["color"] == colour(marker.hazard)
        waiting = marker.id == ids["haflong"]
        assert marker.review_status == ("pending" if waiting else "accepted")
        assert opts["fillColor"] == ("#ffffff" if waiting else colour(marker.hazard))
    assert 'id="dtrack-legend"' in shown
    for name in ("Flood", "Storm", "Landslide", "Earthquake", "Wildfire", "Other", "a report waits for review"):
        assert f"{name}</div>" in shown


def test_a_popup_shows_the_events_values_and_its_articles(sessions, tmp_path):
    """S008-3.3: ID, hazard, place, dates, latest and highest figures ("not reported", never 0, when missing),
    confidence, review status, number of reports, a link to each article."""
    ids = assam(sessions, tmp_path)
    second = ingest_report(sessions, make_event(date="2026-12-04", deaths=8, displaced=12000), published=dec(4),
                           outlet="The Sentinel", url="https://example.org/two")
    ingest_report(sessions, make_event(date="2026-12-05", deaths=7, displaced=12000), published=dec(5))
    assert second.outcomes[0].event_id == ids["dhemaji"]
    data = load_map_data(sessions)
    markers = {m.id: m for m in data.markers}

    dhemaji = popup_html(markers[ids["dhemaji"]], data.articles)
    assert f"<b>Flood</b> · event #{ids['dhemaji']}" in dhemaji
    assert "Dhemaji, Dhemaji, Assam, India" in dhemaji
    assert "2026-12-03 to 2026-12-05 · last reported 2026-12-05" in dhemaji
    assert "Deaths: 7 (highest 8)" in dhemaji and "Displaced: 12,000" in dhemaji
    assert "Shelters damaged: not reported" in dhemaji
    assert "review: accepted · 3 reports" in dhemaji and "Confidence: low" in dhemaji
    assert ('<a href="https://example.org/dhemaji" target="_blank" rel="noopener noreferrer">The Assam Tribune (#'
            in dhemaji)
    assert '<a href="https://example.org/two" target="_blank" rel="noopener noreferrer">The Sentinel (#' in dhemaji
    assert f"article #{second.article_id + 1}" in dhemaji                     # no URL: named, not linked

    river = popup_html(markers[ids["river"]], data.articles)
    assert "Deaths: not reported" in river and "Deaths: 0" not in river and "Displaced: 3,000" in river
    assert "review: accepted · 1 report<br>" in river
    assert "review: none needed" in popup_html(replace(markers[ids["river"]], review_status=None), data.articles)
    assert [figure_text(None, None), figure_text(0, 0), figure_text(6, 8), figure_text(1200, None)] == [
        "not reported", "0", "6 (highest 8)", "1,200"]
    assert dhemaji in build_map(data.markers, data).get_root().render()


def test_openstreetmap_credited_or_the_configured_tiles(sessions, tmp_path, monkeypatch, database_url, capsys):
    """S008-3.4: OpenStreetMap's standard tiles with their credit, or DT_MAP_TILES with DT_MAP_ATTRIBUTION; a bad
    tile URL or a missing credit stops every command (exit 2)."""
    ids = assam(sessions, tmp_path)
    assert ids
    data = load_map_data(sessions)
    default = build_map(data.markers, data).get_root().render()
    assert "https://tile.openstreetmap.org/{z}/{x}/{y}.png" in default
    # The view is set before the tiles are added, so the browser asks only for the tiles it shows (rule 9).
    assert default.index(".fitBounds(") < default.index("L.tileLayer(")
    assert "\\u0026copy; \\u003ca href=\\\"https://www.openstreetmap.org/copyright\\\"\\u003eOpenStreetMap" \
           "\\u003c/a\\u003e contributors" in default

    env = {"DT_MAP_TILES": "https://tiles.example.org/{z}/{x}/{y}.png", "DT_MAP_ATTRIBUTION": "© Example Maps"}
    settings = load_settings(env=env)
    assert tiles_of(settings) == Tiles(env["DT_MAP_TILES"], "© Example Maps")
    own = build_map(data.markers, data, tiles_of(settings)).get_root().render()
    assert env["DT_MAP_TILES"] in own and "Example Maps" in own and "tile.openstreetmap.org" not in own
    child = child_environment(settings, base={"DT_MAP_TILES": "old"})
    assert child["DT_MAP_TILES"] == env["DT_MAP_TILES"] and child["DT_MAP_ATTRIBUTION"] == "© Example Maps"
    assert "DT_MAP_TILES" not in child_environment(load_settings(env={}), base={"DT_MAP_TILES": "old"})

    for bad in ({"DT_MAP_TILES": "ftp://tiles.example.org/{z}/{x}/{y}.png", "DT_MAP_ATTRIBUTION": "x"},
                {"DT_MAP_TILES": "https://tiles.example.org/{z}/{x}.png", "DT_MAP_ATTRIBUTION": "x"},
                {"DT_MAP_TILES": "https://tiles.example.org/{z}/{x}/{y}.png"}):
        with pytest.raises(ConfigError):
            load_settings(env=bad)
    monkeypatch.setenv("DT_DATABASE_URL", database_url)
    monkeypatch.setenv("DT_MAP_TILES", "https://tiles.example.org/{z}/{x}/{y}.png")
    for command in (["summary", "day"], ["export"], ["dashboard"]):
        assert main(command, launcher=FakeLauncher()) == EXIT_USAGE
        assert "DT_MAP_ATTRIBUTION" in capsys.readouterr().err


# ----------------------------------------------------------------------------- R4 ----

def test_filters_by_hazard_state_district_confidence_and_dates(sessions, tmp_path, page):
    """S008-4.1: the map, the counts and the table show only the events passing every filter; empty passes all."""
    ids = assam(sessions, tmp_path)
    data = load_map_data(sessions)
    markers = {m.id: m for m in data.markers}

    def shown(**chosen) -> set[int]:
        return {m.id for m in filter_events(data.markers, Filters(**chosen))}

    everything = {ids["dhemaji"], ids["haflong"], ids["river"]}
    assert shown() == everything
    assert shown(hazards=frozenset({"landslide"})) == {ids["haflong"]}
    assert shown(states=frozenset({"Assam, India"})) == everything
    assert shown(districts=frozenset({markers[ids["river"]].district})) == {ids["river"]}
    assert markers[ids["river"]].district == "Morigaon, Assam, India"
    assert shown(confidences=frozenset({"high"})) == {m.id for m in data.markers if m.confidence == "high"}
    assert shown(reported=(dec(1), dec(2))) == {ids["haflong"], ids["river"]}
    assert shown(hazards=frozenset({"flood"}), reported=(dec(1), dec(2))) == {ids["river"]}
    undated = replace(markers[ids["river"]], last_reported=None)       # saved before spec 005, not merged since
    assert Filters(reported=(dec(1), dec(9))).passes(undated) is False and Filters().passes(undated)

    app = page()
    app.multiselect(key="hazards").select("landslide").run()
    assert any("Showing **1** of the 3 events on the map." in m.value for m in app.markdown)
    assert len(circle_markers(iframe_page(app))) == 1
    assert list(app.dataframe[0].value["ID"]) == [ids["haflong"]]
    app.multiselect(key="hazards").unselect("landslide").run()
    app.multiselect(key="states").select("Assam, India").run()
    assert app.multiselect(key="districts").options == sorted(m.district for m in data.markers)
    app.checkbox(key="by_date").check().run()
    app.date_input(key="reported").set_value((dec(2), dec(3))).run()
    assert sorted(app.dataframe[0].value["ID"]) == sorted([ids["dhemaji"], ids["river"]])


def test_the_counts_never_count_a_missing_figure_and_name_the_unmapped(sessions, tmp_path):
    """S008-4.2: the number of events shown, each figure's sum with how many events stated it, and how many current
    events have no point."""
    assam(sessions, tmp_path)
    data = load_map_data(sessions)
    assert data.unmapped == 1                                   # Nowhereville; not the past or the rejected one
    lines = counts_text(list(data.markers), data)
    assert lines == ["Showing **3** of the 3 events on the map.",
                     "Deaths: **9**, stated for 2 of 3 events",
                     "Displaced: **15,000**, stated for 2 of 3 events",
                     "Shelters damaged: not reported",
                     "1 current event not on the map: the place wasn't found (`dtrack summary` lists them)."]
    river = [m for m in data.markers if m.figures["deaths"][0] is None]
    assert counts_text(river, data)[1] == "Deaths: not reported"


def test_choosing_an_event_shows_its_timeline(sessions, tmp_path, page):
    """S008-4.3: each report's reported date, figures, article (outlet and link), how it joined, review status."""
    ids = assam(sessions, tmp_path)
    second = ingest_report(sessions, make_event(date="2026-12-04", deaths=8), published=None,
                           outlet="The Sentinel", url="https://example.org/two")
    app = page()
    app.selectbox(key="event").select(ids["dhemaji"]).run()
    timeline = app.dataframe[1].value
    assert list(timeline.columns) == ["Reported", "Report", "Article", "Source", "Link", "Deaths", "Displaced",
                                      "Shelters damaged", "How it joined", "Review"]
    assert list(timeline["Reported"]) == ["2026-12-03", "2026-12-04*"]           # * no publication date
    assert list(timeline["Source"]) == ["The Assam Tribune", "The Sentinel"]
    assert list(timeline["Link"]) == ["https://example.org/dhemaji", "https://example.org/two"]
    assert list(timeline["Deaths"]) == ["6", "8"] and list(timeline["Shelters damaged"]) == ["not reported"] * 2
    assert timeline["How it joined"][0] == "new" and timeline["How it joined"][1].startswith("merged: ")
    assert list(timeline["Review"]) == ["accepted", "accepted"]
    assert list(timeline["Article"]) == [1, second.article_id]


def test_the_summary_tab_shows_the_same_text_as_the_command(sessions, tmp_path, page):
    """S008-4.4: the day's or week's summary for a chosen date, as `dtrack summary` gives it, and a download."""
    assam(sessions, tmp_path)
    app = page()
    app.date_input(key="last_day").set_value(dec(3)).run()
    app.radio(key="period").set_value(WEEK).run()

    def without_time(text_: str) -> str:              # made a moment apart; Streamlit drops the last line break
        return re.sub(r"Made by dtrack on [\d-]+ [\d:]+ UTC", "", text_).strip()

    expected = without_time(to_markdown(build_summary(sessions, Period.of(WEEK, dec(3)))))
    assert [m for m in app.markdown if without_time(m.value) == expected]
    download = app.get("download_button")[0].proto
    assert download.label == "Download as Markdown" and download.url.endswith(".md")
    app.radio(key="period").set_value(DAY).run()
    expected = without_time(to_markdown(build_summary(sessions, Period.of(DAY, dec(3)))))
    assert [m for m in app.markdown if without_time(m.value) == expected]


def test_an_empty_database_or_no_match_shows_a_message(sessions, tmp_path, page):
    """S008-4.5: an empty database, or filters no event passes: a message, not an error."""
    app = page()
    infos = [i.value for i in app.info]
    assert any(i.startswith("No event is on the map yet.") for i in infos) and "No event to list." in infos
    assert not app.get("iframe")
    assert any("No event was reported in this period." in m.value for m in app.markdown)

    assam(sessions, tmp_path)
    app = page()
    app.multiselect(key="confidences").select("medium").run()
    assert "No event passes these filters. Empty a filter to see more." in [i.value for i in app.info]
    assert "No event passes these filters." in [i.value for i in app.info]
    assert not app.get("iframe") and not app.exception


# ----------------------------------------------------------------------------- R5 ----

def test_html_shows_text_as_written():
    """S008-5.2: html() leaves no tag, attribute break-out or template-literal character, and reads as written."""
    escaped = html(NASTY)
    for raw in ("<", ">", '"', "'", "`", "$", "\\", "\n"):
        assert raw not in escaped
    assert html_lib.unescape(escaped) == " ".join(NASTY.split())


def test_nasty_text_adds_no_markup_to_the_map_or_the_page(sessions, tmp_path, page):
    """S008-5.2: on the map (popups and tooltips) and the page, text from articles and the LLM adds no HTML, script,
    image or link; only an article's own http(s) URL is a link."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    nasty = ingest_report(sessions, make_event(landmark=NASTY, summary=NASTY, date="2026-12-03"), published=dec(3),
                          outlet=NASTY, url="javascript:alert(1)").outcomes[0].event_id
    ingest_report(sessions, make_event(place="Haflong", district="Dima Hasao", date="2026-12-03"), published=dec(3),
                  outlet="Fine", url='https://example.org/a"><script>alert(3)</script>')

    app = page()
    shown = iframe_page(app)
    assert "<img src=x" not in shown and "<script>alert" not in shown and "${alert" not in shown
    assert "&lt;img src=x onerror=alert(1)&gt;" in shown and "&#36;{alert(1)}" in shown
    hrefs = re.findall(r'href=\\?"([^"\\]*)', shown)
    popup_links = [h for h in hrefs if "example.org" in h or "javascript" in h]
    assert popup_links == ["https://example.org/a%22%3E%3Cscript%3Ealert(3)%3C/script%3E"]

    app.selectbox(key="event").select(nasty).run()
    for m in app.markdown:
        bare = m.value.replace(md(NASTY), "")
        assert "**bold**" not in bare and "[x](javascript" not in bare and "<img" not in bare, m.value
    assert any(md(NASTY) in m.value for m in app.markdown)       # the timeline's heading, escaped
