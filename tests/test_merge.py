"""Spec 005: merging reports into events."""

import itertools
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from conftest import ASSAM_HITS, FakeExtractor, FakeSearch, hit, load_assam_gazetteer, make_event
from disaster_tracker.cli import EXIT_OK, EXIT_USAGE, main
from disaster_tracker.config import ConfigError, load_settings
from disaster_tracker.merge import (
    MergeItem,
    MergeRules,
    join,
    link,
    merge_all,
    refresh,
    split,
)
from disaster_tracker.models import Article, Event, Location, Report
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.review import decide

GEOJSON = Path("data") / "disaster_events.geojson"
HITS = {
    **ASSAM_HITS,                                                               # Dhemaji: 27.48, 94.58 (relation 101)
    "Dhemaji town": [hit(27.50, 94.60, cls="place", typ="town", osm_type="node", osm_id=201)],     # 3.0 km away
    "Silapathar": [hit(27.59, 94.72, cls="place", typ="town", osm_type="node", osm_id=202)],      # 18.4 km away
    "Haflong": ASSAM_HITS["Haflong"],
}
TEXTS = (f"Article number {n}." for n in itertools.count(1))


def ingest(sessions, *events, published=None, hits=HITS, rules=None, text=None):
    return ingest_article(sessions, text or next(TEXTS), extractor=FakeExtractor(list(events)),
                          search=FakeSearch(hits), meta=ArticleMeta(published_on=published), rules=rules)


def dhemaji(**overrides):
    return make_event(**overrides)


def events_of(sessions) -> list[list[int]]:
    """Report IDs per event, by event ID."""
    with sessions() as s:
        return [sorted(r.id for r in e.reports) for e in s.scalars(select(Event).order_by(Event.id))]


def report(sessions, report_id) -> Report:
    with sessions() as s:
        r = s.get_one(Report, report_id)
        _ = r.event.reports, r.location
        return r


def event(sessions, event_id) -> Event:
    with sessions() as s:
        e = s.get_one(Event, event_id)
        _ = e.reports, e.location
        return e


def item(report_id=1, article_id=1, *, family="Flood", country="in", day=date(2025, 7, 4), lat=27.48, lon=94.58,
         district=None, eligible=True) -> MergeItem:
    return MergeItem(report_id, article_id, None, family, country, day, lat, lon, district, eligible)


# ----------------------------------------------------------------------------- R1 ----

def test_a_report_joins_the_event_it_describes_or_starts_one(sessions):
    """S005-1.1: a second article about the Dhemaji flood joins its event; a landslide elsewhere starts its own."""
    ingest(sessions, dhemaji(), published=date(2025, 7, 4))
    second = ingest(sessions, dhemaji(date="2025-07-05", deaths=8), published=date(2025, 7, 5))
    third = ingest(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                        date="2025-07-05", deaths=3, displaced=None))
    assert events_of(sessions) == [[1, 2], [3]]
    assert second.outcomes[0].event_id == 1 and third.outcomes[0].event_id == 2
    assert event(sessions, 1).deaths == 8


def test_the_nearest_then_closest_in_time_then_oldest_event_wins(sessions):
    """S005-1.2: nearest linked report first, then fewest days, then the oldest event; events are never joined."""
    ingest(sessions, dhemaji(place="Dhemaji town", date="2025-07-01"))                 # event 1, 3 km away
    ingest(sessions, dhemaji(date="2025-07-06"))                                       # event 2, 5 days later
    assert events_of(sessions) == [[1], [2]]
    ingest(sessions, dhemaji(date="2025-07-03"))      # 2 days and 3 km from #1; 3 days and 0 km from #2
    assert events_of(sessions) == [[1], [2, 3]]                                       # nearest wins

    ingest(sessions, dhemaji(date="2025-07-20"))                                      # event 3 (report 4)
    ingest(sessions, dhemaji(date="2025-07-25"))                                      # event 4 (report 5)
    ingest(sessions, dhemaji(date="2025-07-23"))      # 0 km from both: 3 days from report 4, 2 from report 5
    assert events_of(sessions)[2:] == [[4], [5, 6]]                                   # fewer days wins

    ingest(sessions, dhemaji(date="2025-08-10"))                                      # report 7
    ingest(sessions, dhemaji(date="2025-08-16"))                                      # report 8
    ingest(sessions, dhemaji(date="2025-08-13"))      # 0 km and 3 days from both
    assert events_of(sessions)[4:] == [[7, 9], [8]]                                   # the oldest event wins


def test_how_a_report_got_its_event_is_recorded(sessions, cli_settings, tmp_path):
    """S005-1.3: new / merged, with a note naming the report, article, distance and days; 'same district' links."""
    ingest(sessions, dhemaji())
    ingest(sessions, dhemaji(place="Dhemaji town", date="2025-07-05"))
    assert (report(sessions, 1).merge_status, report(sessions, 1).merge_note) == ("new", None)
    assert report(sessions, 2).merge_status == "merged"
    assert report(sessions, 2).merge_note == "3.0 km from report #1 (article #1), 1 day apart"

    load_assam_gazetteer(sessions, tmp_path)
    from disaster_tracker.cli import _locator  # the gazetteer gives the next reports their district codes

    located = ingest_article(sessions, "Silapathar flood.", extractor=FakeExtractor([dhemaji(place="Silapathar")]),
                             search=FakeSearch(HITS), locator=_locator(sessions, FakeSearch(HITS), None))
    assert located.outcomes[0].event_id != 1                     # 18 km, and report 1 has no district code yet
    main(["locate"], search=FakeSearch(HITS), settings=cli_settings)   # codes for all; merged again (S005-4.4)
    assert events_of(sessions) == [[1, 2, 3]]
    # The nearest linked report is named: report 2 (Dhemaji town) is 15.5 km away, report 1 18.4 km.
    assert report(sessions, 3).merge_note == ("same district Dhemaji (IND.4.7_1) as report #2 (article #2), "
                                              "15.5 km apart, 1 day apart")


def test_reports_of_one_article_are_never_merged(sessions):
    """S005-1.4: two Dhemaji floods in one article stay two events; a later report joins only one of them."""
    ingest(sessions, dhemaji(), dhemaji(place="Dhemaji town", deaths=2))
    assert events_of(sessions) == [[1], [2]]
    ingest(sessions, dhemaji(place="Dhemaji town", date="2025-07-05"), dhemaji(date="2025-07-05"))
    assert events_of(sessions) == [[1, 4], [2, 3]]
    with sessions.begin() as s:
        assert merge_all(s, MergeRules()).changes == ()             # `dtrack merge` agrees


def test_an_event_holding_one_of_the_articles_reports_takes_no_other(sessions):
    """S005-1.4: B's Dhemaji town report joins A's event, so B's Dhemaji report, 0 km from A's, can't join it too."""
    ingest(sessions, dhemaji(date="2025-08-01"))                                         # article A: report 1
    ingest(sessions, dhemaji(place="Dhemaji town", date="2025-08-01"), dhemaji(date="2025-08-01"))  # B: 2, 3
    assert events_of(sessions) == [[1, 2], [3]]
    with sessions.begin() as s:
        assert merge_all(s, MergeRules()).changes == ()


# ----------------------------------------------------------------------------- R2 ----

@pytest.mark.parametrize(("other", "linked"), [
    (item(2, 2), True),
    (item(2, 1), False),                                                  # (a) same article
    (item(2, 2, family="Mass movement (wet)"), False),                    # (b) another hazard family
    (item(2, 2, family=None), False),                                     # (b) `other`: no EM-DAT type
    (item(2, 2, country="np"), False),                                    # (c) another country
    (item(2, 2, day=date(2025, 7, 7)), True),                             # (d) 3 days
    (item(2, 2, day=date(2025, 7, 8)), False),                            # (d) 4 days
    (item(2, 2, lat=27.55, lon=94.62), True),                             # (e) 8.7 km
    (item(2, 2, lat=27.59, lon=94.72), False),                            # (e) 18.4 km
    (item(2, 2, lat=27.59, lon=94.72, district=("gadm", "IND.4.7_1")), True),    # (e) same district
    (item(2, 2, lat=27.59, lon=94.72, district=("gadm", "IND.4.8_1")), False),   # (e) another district
])
def test_the_link_rule(other, linked):
    """S005-2.1: different articles, same EM-DAT type and country, ≤ 3 days, ≤ 10 km or the same district."""
    me = item(district=("gadm", "IND.4.7_1"))
    assert (link(me, other, MergeRules()) is not None) is linked
    assert (link(other, me, MergeRules()) is not None) is linked


def test_hazards_of_one_emdat_type_are_one_family(sessions):
    """S005-2.1: flood, flash flood and cloudburst merge; a landslide doesn't; `other` never does."""
    ingest(sessions, dhemaji())
    ingest(sessions, dhemaji(event_type="flash_flood"))
    ingest(sessions, dhemaji(event_type="cloudburst"))
    ingest(sessions, dhemaji(event_type="landslide"))
    ingest(sessions, dhemaji(event_type="other"))
    ingest(sessions, dhemaji(event_type="other"))
    assert events_of(sessions) == [[1, 2, 3], [4], [5], [6]]
    assert event(sessions, 1).hazard_code == "flood"


def test_settings_change_the_distance_and_the_days(sessions):
    """S005-2.1: DT_MERGE_KM and DT_MERGE_DAYS are the limits."""
    ingest(sessions, dhemaji(), rules=MergeRules(km=2, days=0))
    ingest(sessions, dhemaji(place="Dhemaji town"), rules=MergeRules(km=2, days=0))         # 3.0 km
    ingest(sessions, dhemaji(date="2025-07-05"), rules=MergeRules(km=2, days=0))            # 1 day
    assert events_of(sessions) == [[1], [2], [3]]
    with sessions.begin() as s:
        merge_all(s, MergeRules(km=3, days=1))
    assert events_of(sessions) == [[1, 2, 3]]


def test_rejected_and_location_flagged_reports_link_to_nothing(sessions, tmp_path):
    """S005-2.2: a rejected report, or one outside its named district (unless accepted), pulls nothing in."""
    load_assam_gazetteer(sessions, tmp_path)
    from disaster_tracker.cli import _locator

    def ingest_located(event):
        return ingest_article(sessions, next(TEXTS), extractor=FakeExtractor([event]), search=FakeSearch(HITS),
                              locator=_locator(sessions, FakeSearch(HITS), None))

    ingest_located(make_event(place="Morigaon", district="Nagaon", deaths=None, displaced=8500))    # outside Nagaon
    assert "outside_district" in {f["check"] for f in report(sessions, 1).flags}
    ingest_located(make_event(place="Morigaon", district="Morigaon", deaths=None, displaced=8500))
    assert events_of(sessions) == [[1], [2]]

    decide(sessions, {1: "accepted"})
    with sessions.begin() as s:
        merge_all(s, MergeRules())
    assert events_of(sessions) == [[1, 2]]

    decide(sessions, {1: "rejected"})
    with sessions.begin() as s:
        merge_all(s, MergeRules())
    assert sorted(events_of(sessions)) == [[1], [2]]


@pytest.mark.parametrize("changes", [
    {"date": "2025-07"},                                         # a month
    {"date": None},                                              # no date
    {"place": "Nowhere", "district": None},                      # no point (not found)
    {"place": None, "district": None},                           # state only: precision region
])
def test_vague_reports_keep_an_event_of_their_own(sessions, changes):
    """S005-2.3: only a month or no date, no point, or a region point: linked to nothing."""
    hits = {**HITS, "Assam": [hit(26.2, 92.9, osm_id=300)]}
    ingest(sessions, dhemaji(**changes), hits=hits)
    ingest(sessions, dhemaji(**changes), hits=hits)
    assert events_of(sessions) == [[1], [2]]


def test_merge_settings_are_read_and_checked(sessions, cli_settings, capsys):
    """S005-2.4: DT_MERGE_KM above 0 and DT_MERGE_DAYS a whole number, default 10 and 3; bad values exit 2."""
    defaults = load_settings(env={})
    assert (defaults.merge_km, defaults.merge_days) == (10.0, 3)
    custom = load_settings(env={"DT_MERGE_KM": "2.5", "DT_MERGE_DAYS": "0"})
    assert (custom.merge_km, custom.merge_days) == (2.5, 0)
    for name, value in [("DT_MERGE_KM", "ten"), ("DT_MERGE_KM", "0"), ("DT_MERGE_KM", "-1"),
                        ("DT_MERGE_KM", "inf"), ("DT_MERGE_DAYS", "1.5"), ("DT_MERGE_DAYS", "-2")]:
        with pytest.raises(ConfigError, match=name):
            load_settings(env={name: value})

    import os
    os.environ["DT_MERGE_DAYS"] = "a week"
    try:
        assert main(["merge"]) == EXIT_USAGE
    finally:
        del os.environ["DT_MERGE_DAYS"]
    assert "DT_MERGE_DAYS" in capsys.readouterr().err


# ----------------------------------------------------------------------------- R3 ----

def mem_report(report_id, *, published=date(2025, 7, 4), precision="local", lat=27.48, lon=94.58, **fields):
    """A report in memory (no database), with its article and location."""
    article = Article(id=report_id, text="x", fingerprint=str(report_id), published_on=published,
                      ingested_at=datetime(2026, 12, 5, 3, 0, tzinfo=UTC))
    values = dict(hazard_code="flood", landmark=None, place=f"place {report_id}", district="Dhemaji",
                  state="Assam", country="India", country_code="in", event_date="2025-07-04", deaths=None,
                  displaced=None, shelters_damaged=None, is_current=True, summary=f"summary {report_id}",
                  confidence="high", flags=[], review_status=None, geocode_precision=precision,
                  admin_source=None, admin1_code=None, admin2_code=None)
    values.update(fields)
    location = Location(geocoder="nominatim", lat=lat, lon=lon, osm_id=report_id) if precision else None
    return Report(id=report_id, article=article, article_id=report_id, location=location, **values)


def refreshed(*reports) -> Event:
    e = Event()
    e.reports = list(reports)
    refresh(e)
    return e


def test_rejected_reports_stop_counting_and_dates_come_from_the_article(sessions):
    """S005-3.1: values from the reports not rejected (all, if every one is); reported date: published, else saved."""
    e = refreshed(mem_report(1, deaths=6), mem_report(2, deaths=60, published=date(2025, 7, 5),
                                                       review_status="rejected"))
    assert (e.deaths, e.deaths_max, e.last_reported_on) == (6, 6, date(2025, 7, 4))
    e = refreshed(mem_report(1, deaths=6, review_status="rejected"), mem_report(2, deaths=60, review_status="rejected"))
    assert (e.deaths, e.deaths_max) == (60, 60)
    e = refreshed(mem_report(1, published=None, event_date="2025-07-03"))
    assert e.last_reported_on == date(2025, 7, 3)                            # no publication date: the event's
    e = refreshed(mem_report(1, published=None, event_date="2025-07"))
    assert e.last_reported_on == date(2026, 12, 5)                           # no full date either: saved (UTC)
    e = refreshed(mem_report(1, published=None, event_date="2025-07-03", deaths=6),     # an old article loaded today
                  mem_report(2, published=date(2025, 7, 5), event_date="2025-07-05", deaths=8))
    assert e.deaths == 8


def test_the_latest_and_the_highest_figure(sessions):
    """S005-3.2: latest stated by reported date (then saved last), highest stated; never reported stays NULL."""
    e = refreshed(
        mem_report(1, published=date(2025, 7, 6), deaths=5),                                   # a correction
        mem_report(2, published=date(2025, 7, 4), deaths=6, displaced=12000),
        mem_report(3, published=date(2025, 7, 5), deaths=None, displaced=15000),
    )
    assert (e.deaths, e.deaths_max) == (5, 6)
    assert (e.displaced, e.displaced_max) == (15000, 15000)
    assert (e.shelters_damaged, e.shelters_damaged_max) == (None, None)
    e = refreshed(mem_report(1, deaths=3), mem_report(2, deaths=4))                  # same day: saved last wins
    assert e.deaths == 4


def test_the_point_comes_from_the_most_precise_unflagged_report(sessions):
    """S005-3.3: a point, no unaccepted outside_* flag, best precision, earliest on a tie; names and codes with it."""
    doubtful = [{"check": "outside_district", "field": "district", "message": ""}]
    e = refreshed(mem_report(1, precision="district", place=None, admin2_code="A"),
                  mem_report(2, precision="local", place="Dhemaji town", admin2_code="B", flags=doubtful),
                  mem_report(3, precision="landmark", landmark="NH 515", place="Silapathar", admin2_code="C"),
                  mem_report(4, precision="landmark", place="later", admin2_code="D"),
                  mem_report(5, precision=None, place="no point"))
    assert (e.location.osm_id, e.landmark, e.place, e.admin2_code) == (3, "NH 515", "Silapathar", "C")
    e = refreshed(mem_report(1, precision="district"),
                  mem_report(2, precision="local", flags=doubtful, review_status="accepted"))
    assert e.location.osm_id == 2                                              # accepted: no longer doubtful
    e = refreshed(mem_report(1, precision=None, place="nowhere"))
    assert (e.location, e.place) == (None, "nowhere")


def test_dates_hazard_current_flag_and_summary(sessions):
    """S005-3.4: earliest and latest full date (else months), last reported, most common hazard, any current,
    latest summary."""
    e = refreshed(mem_report(1, event_date="2025-07-04", hazard_code="flash_flood", is_current=False),
                  mem_report(2, event_date="2025-07", hazard_code="flood", published=date(2025, 7, 9)),
                  mem_report(3, event_date="2025-07-06", hazard_code="flood", published=date(2025, 7, 7)),
                  mem_report(4, event_date="2025-07-02", hazard_code="flash_flood"))
    assert (e.event_date, e.end_date, e.last_reported_on) == ("2025-07-02", "2025-07-06", date(2025, 7, 9))
    assert (e.hazard_code, e.is_current, e.summary) == ("flash_flood", True, "summary 2")    # tie: earliest saved
    e = refreshed(mem_report(1, event_date="2025-08"), mem_report(2, event_date="2025-07"),
                  mem_report(3, event_date=None))
    assert (e.event_date, e.end_date) == ("2025-07", "2025-08")
    e = refreshed(mem_report(1, event_date="2025-13-40", is_current=False))
    assert (e.event_date, e.end_date, e.is_current) == ("2025-13-40", "2025-13-40", False)


def test_the_event_takes_the_lowest_confidence(sessions):
    """S005-3.5: the event's confidence is the lowest of its counted reports; none when none was checked."""
    assert refreshed(mem_report(1, confidence="high"), mem_report(2, confidence="medium")).confidence == "medium"
    assert refreshed(mem_report(1, confidence="high"), mem_report(2, confidence="low",
                                                                  review_status="rejected")).confidence == "high"
    assert refreshed(mem_report(1, confidence=None), mem_report(2, confidence="low")).confidence == "low"
    assert refreshed(mem_report(1, confidence=None)).confidence is None


def test_an_event_with_one_report_has_that_reports_values(sessions):
    """S005-3.6: every value as the report gives it, as before spec 005."""
    r = mem_report(1, event_date="2025-07-04", deaths=6, displaced=12000, shelters_damaged=None, confidence="medium",
                   admin_source="gadm", admin1_code="IND.4_1", admin2_code="IND.4.7_1", landmark="Jiadhal")
    e = refreshed(r)
    columns = ("hazard_code", "landmark", "place", "district", "state", "country", "country_code", "deaths",
               "displaced", "shelters_damaged", "is_current", "summary", "confidence", "admin_source", "admin1_code",
               "admin2_code")
    assert [getattr(e, c) for c in columns] == [getattr(r, c) for c in columns]
    assert (e.event_date, e.end_date, e.location, e.deaths_max, e.displaced_max) == (
        "2025-07-04", "2025-07-04", r.location, 6, 12000)


# ----------------------------------------------------------------------------- R4 ----

def as_before_spec005(sessions):
    """Give every report an event of its own, with no merge status: a database as spec 004 left it."""
    with sessions.begin() as s:
        for r in s.scalars(select(Report).order_by(Report.id)):
            e = Event(hazard_code=r.hazard_code, country=r.country, is_current=r.is_current, summary=r.summary)
            s.add(e)
            s.flush()
            r.event_id, r.merge_status, r.merge_note = e.id, None, None
        s.flush()
        for e in s.scalars(select(Event)):
            s.expire(e, ["reports"])
            if not e.reports:
                s.delete(e)


def test_merge_gives_what_saving_one_by_one_gave(sessions, cli_settings, capsys):
    """S005-4.1: `dtrack merge` on unmerged reports gives the events ingest made, needs no key; again, a no-op."""
    ingest(sessions, dhemaji())
    ingest(sessions, dhemaji(place="Dhemaji town", date="2025-07-05"), make_event(
        event_type="landslide", place="Haflong", district="Dima Hasao", date="2025-07-05"))
    ingest(sessions, dhemaji(date="2025-07-07"))
    ingest(sessions, dhemaji(date="2025-07-20"))
    saved = events_of(sessions)
    with sessions() as s:
        notes = [(r.merge_status, r.merge_note) for r in s.scalars(select(Report).order_by(Report.id))]
    assert saved == [[1, 2, 4], [3], [5]]

    as_before_spec005(sessions)
    assert len(events_of(sessions)) == 5
    assert main(["merge"], settings=cli_settings) == EXIT_OK          # conftest: no key, no network
    assert sorted(events_of(sessions)) == sorted(saved)
    with sessions() as s:
        assert [(r.merge_status, r.merge_note) for r in s.scalars(select(Report).order_by(Report.id))] == notes
    with sessions.begin() as s:
        assert merge_all(s, MergeRules()).changes == ()


def test_each_event_keeps_its_id_for_the_group_with_most_of_its_reports(sessions):
    """S005-4.2: report 1 is rejected; {2, 3} keep event #1, report 1 gets a new event; empty events go."""
    for day in ("2025-07-04", "2025-07-05", "2025-07-06"):
        ingest(sessions, dhemaji(date=day))
    ingest(sessions, dhemaji(date="2025-09-01"))
    assert events_of(sessions) == [[1, 2, 3], [4]]
    decide(sessions, {1: "rejected"})
    with sessions.begin() as s:
        result = merge_all(s, MergeRules())
    with sessions() as s:
        ids = {e.id: sorted(r.id for r in e.reports) for e in s.scalars(select(Event))}
    assert ids[1] == [2, 3] and ids[2] == [4] and [1] in ids.values() and len(ids) == 3
    assert report(sessions, 2).merge_status == "new"                  # it starts the group now

    as_before_spec005(sessions)
    with sessions.begin() as s:
        result = merge_all(s, MergeRules())
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Event)) == 3 == result.events
    assert result.merged_events == 1 and result.reports == 4


def test_merge_prints_what_changed_and_exports(sessions, cli_settings, capsys):
    """S005-4.3: changed events old → new, removed events, the counts; both layers exported; exit 0."""
    ingest(sessions, dhemaji())
    ingest(sessions, dhemaji(date="2025-07-05"))
    as_before_spec005(sessions)                                        # events 2 and 3, one report each
    capsys.readouterr()
    assert main(["merge"], settings=cli_settings) == EXIT_OK
    out = capsys.readouterr().out
    assert "event #2: reports 1 → 1, 2" in out          # SQLite gives a new row the highest deleted ID again
    assert "event #3: removed (its reports 2 are in other events now)" in out
    assert "2 report(s) in 1 event(s); 1 event(s) merge more than one report." in out
    assert len(json.loads(cli_settings.geojson_path.read_text())["features"]) == 1
    assert cli_settings.landmarks_path.exists()


def test_locate_and_regeocode_merge_again(sessions, cli_settings, tmp_path):
    """S005-4.4: once `dtrack locate` places a report and `dtrack regeocode` fixes one, they join their events."""
    ingest(sessions, make_event(place="Bhuragaon", district="Morigaon", displaced=8500, deaths=None), hits={})
    ingest(sessions, make_event(place="Morigaon", district="Morigaon", displaced=8500, deaths=None))
    assert events_of(sessions) == [[1], [2]]
    load_assam_gazetteer(sessions, tmp_path)
    assert main(["locate"], search=FakeSearch(HITS), settings=cli_settings) == EXIT_OK
    assert events_of(sessions) == [[1, 2]]                           # the district point is 6.8 km away

    ingest_article(sessions, "Haflong again.", extractor=FakeExtractor([make_event(
        event_type="landslide", place="Haflong", district="Dima Hasao")]), search=FakeSearch(fail_on={"Haflong"}))
    ingest(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao"))
    assert events_of(sessions)[1:] == [[3], [4]]
    main(["regeocode"], search=FakeSearch(HITS), settings=cli_settings)
    assert events_of(sessions)[1:] == [[3, 4]]


def test_reextract_keeps_events_other_articles_share(sessions):
    """S005-4.6: the article's old report goes; the shared event stays and is recomputed; the new report merges."""
    from disaster_tracker.reextract import reextract_article

    ingest(sessions, dhemaji(deaths=6), published=date(2025, 7, 4))
    second = ingest(sessions, dhemaji(deaths=9), published=date(2025, 7, 5)).article_id
    ingest(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao"))
    assert events_of(sessions) == [[1, 2], [3]] and event(sessions, 1).deaths == 9

    reextract_article(sessions, second, extractor=FakeExtractor([dhemaji(deaths=7)]), search=FakeSearch(HITS))
    assert events_of(sessions) == [[1, 4], [3]]
    assert (event(sessions, 1).deaths, event(sessions, 1).deaths_max) == (7, 7)

    reextract_article(sessions, second, extractor=FakeExtractor([]), search=FakeSearch(HITS))
    assert events_of(sessions) == [[1], [3]] and event(sessions, 1).deaths == 6


def test_a_review_decision_recomputes_the_event(sessions):
    """S005-4.7: rejecting a report takes its figures out of its event's values at once."""
    ingest(sessions, dhemaji(deaths=6), published=date(2025, 7, 4))
    ingest(sessions, dhemaji(deaths=600), published=date(2025, 7, 5))
    assert (event(sessions, 1).deaths, event(sessions, 1).deaths_max) == (600, 600)
    decide(sessions, {2: "rejected"})
    assert (event(sessions, 1).deaths, event(sessions, 1).deaths_max) == (6, 6)
    assert events_of(sessions) == [[1, 2]]                              # moved only by `dtrack merge`


# ----------------------------------------------------------------------------- R5 ----

def test_split_puts_each_report_in_an_event_of_its_own(sessions):
    """S005-5.1: a merged report gets a new event; a report already alone keeps its event."""
    ingest(sessions, dhemaji())
    ingest(sessions, dhemaji(date="2025-07-05", deaths=9))
    ingest(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao"))
    placed = split(sessions, [2, 3])
    assert placed[3] == 2 and placed[2] not in (1, 2)
    assert events_of(sessions) == [[1], [3], [2]]
    assert event(sessions, 1).deaths == 6 and event(sessions, placed[2]).deaths == 9


def test_join_puts_reports_in_an_event_whatever_the_rules(sessions):
    """S005-5.2: a landslide 270 km away, of the same article, goes into the flood event when a person says so."""
    ingest(sessions, dhemaji(), make_event(event_type="landslide", place="Haflong", district="Dima Hasao", deaths=3))
    join(sessions, 1, [2])
    assert events_of(sessions) == [[1, 2]]
    assert (event(sessions, 1).deaths, event(sessions, 1).deaths_max) == (3, 6)       # same day: saved last


def test_a_persons_decision_is_frozen(sessions, cli_settings, capsys):
    """S005-5.3: touched events' reports become manual; merge leaves them; new reports can join; bad IDs: exit 2."""
    ingest(sessions, dhemaji())
    ingest(sessions, dhemaji(date="2025-07-05"))
    capsys.readouterr()
    assert main(["events", "split", "2"], settings=cli_settings) == EXIT_OK
    assert "report #2 is now alone in event #2." in capsys.readouterr().out
    assert cli_settings.geojson_path.exists()
    with sessions() as s:
        reports = s.scalars(select(Report).order_by(Report.id)).all()
        assert [r.merge_status for r in reports] == ["manual", "manual"]
        assert reports[1].merge_note.startswith("split from event #1 by a person on ")
        assert reports[0].merge_note.startswith("event changed by a person on ")
    with sessions.begin() as s:
        assert merge_all(s, MergeRules()).changes == ()               # the split stays
    ingest(sessions, dhemaji(date="2025-07-06"))                      # a new report can still join
    assert events_of(sessions) == [[1], [2, 3]]

    before = events_of(sessions)
    assert main(["events", "join", "1", "2", "99"], settings=cli_settings) == EXIT_USAGE
    assert main(["events", "join", "77", "2"], settings=cli_settings) == EXIT_USAGE
    assert main(["events", "split", "98"], settings=cli_settings) == EXIT_USAGE
    err = capsys.readouterr().err
    assert "no report with ID 99. Nothing was changed." in err and "no event with ID 77" in err
    assert events_of(sessions) == before

    assert main(["events", "join", "1", "2", "3"], settings=cli_settings) == EXIT_OK
    assert events_of(sessions) == [[1, 2, 3]]                         # event #2 was left empty: deleted
    with sessions() as s:
        assert s.get(Event, 2) is None


# ----------------------------------------------------------------------------- R6 ----

def test_events_lists_the_merged_ones(sessions, cli_settings, capsys):
    """S005-6.1: one line per event with more than one report, with figures latest and highest; then the counts."""
    ingest(sessions, dhemaji(deaths=7, displaced=12000), published=date(2025, 7, 4))
    ingest(sessions, dhemaji(date="2025-07-06", deaths=6, displaced=None), published=date(2025, 7, 6))
    ingest(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao"))
    capsys.readouterr()
    assert main(["events"], settings=cli_settings) == EXIT_OK
    out = capsys.readouterr().out
    assert ("#1 flood | Dhemaji, Dhemaji, Assam, India | 2025-07-04 → 2025-07-06 | 2 reports | "
            "deaths 6 (highest 7) | displaced 12,000") in out
    assert "#2 landslide" not in out
    assert "2 event(s); 1 merge more than one report." in out


def test_events_show_prints_the_timeline(sessions, cli_settings, capsys):
    """S005-6.2: the values, then one line per report by reported date; an unknown ID exits 2."""
    ingest_article(sessions, "Later story.", extractor=FakeExtractor([dhemaji(deaths=8, date="2025-07-05")]),
                   search=FakeSearch(HITS), meta=ArticleMeta(published_on=date(2025, 7, 6), outlet="Assam Tribune"))
    ingest_article(sessions, "Earlier story.", extractor=FakeExtractor([dhemaji(deaths=6)]), search=FakeSearch(HITS),
                   meta=ArticleMeta(published_on=date(2025, 7, 4), url="https://news.example/a"))
    capsys.readouterr()
    assert main(["events", "show", "1"], settings=cli_settings) == EXIT_OK
    out = capsys.readouterr().out
    assert "event #1: flood | Dhemaji, Dhemaji, Assam, India | 2025-07-04 → 2025-07-05" in out
    assert "  deaths: 8" in out and "  displaced: 12,000" in out and "shelters damaged: not reported" in out
    early = out.index("2025-07-04  report #2 (article #2, https://news.example/a) | deaths 6, displaced 12,000 | "
                      "merged: 0.0 km from report #1 (article #1), 1 day apart")
    late = out.index("2025-07-06  report #1 (article #1, Assam Tribune) | deaths 8, displaced 12,000 | new")
    assert early < late
    assert main(["events", "show", "9"], settings=cli_settings) == EXIT_USAGE


def test_ingest_and_batch_say_where_each_report_went(sessions, cli_settings, capsys, tmp_path):
    """S005-6.3: ingest prints a new or joined event with the note; batch counts reports that joined."""
    from conftest import ASSAM_EVENTS, ASSAM_TEXT

    (tmp_path / "a.txt").write_text(ASSAM_TEXT, encoding="utf-8")
    main(["ingest", str(tmp_path / "a.txt")], extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(HITS),
         settings=cli_settings)
    assert "  event: new #1" in capsys.readouterr().out
    (tmp_path / "b.txt").write_text("Follow-up on the Dhemaji floods.", encoding="utf-8")
    main(["ingest", str(tmp_path / "b.txt")], extractor=FakeExtractor([dhemaji(date="2025-07-05")]),
         search=FakeSearch(HITS), settings=cli_settings)
    assert ("  event: joined #1 (now 2 reports): 0.0 km from report #1 (article #1), 1 day apart"
            in capsys.readouterr().out)

    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "c.txt").write_text("Third story on Assam.", encoding="utf-8")
    main(["batch", str(folder)], extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(HITS),
         settings=cli_settings)
    assert "3 event(s), 3 mapped, 3 joined existing events" in capsys.readouterr().out


def test_the_map_shows_the_merged_event(sessions, tmp_path):
    """S005-6.4: new properties; precision from the point report; review_status pending > accepted > none."""
    from disaster_tracker.export import LEGACY_PROPERTIES, NEW_PROPERTIES, export_geojson

    ingest(sessions, dhemaji(place=None, deaths=6), published=date(2025, 7, 4),             # district precision
           text="Six died and 12,000 moved in Dhemaji.")
    ingest(sessions, dhemaji(place="Dhemaji town", deaths=0), published=date(2025, 7, 5),   # local; zero: pending
           text="Dhemaji town: no one died, 12,000 moved.")
    path = tmp_path / "events.geojson"
    export_geojson(sessions, path)
    (feature,) = json.loads(path.read_text())["features"]
    p = feature["properties"]
    assert set(p) == set(LEGACY_PROPERTIES) | set(NEW_PROPERTIES)
    assert (p["id"], p["report_count"], p["article_ids"], p["article_id"]) == (1, 2, "1,2", 1)
    assert (p["deaths"], p["deaths_max"], p["displaced"], p["displaced_max"]) == (0, 6, 12000, 12000)
    assert (p["date"], p["end_date"], p["last_reported"]) == ("2025-07-04", "2025-07-04", "2025-07-05")
    assert (p["precision"], p["geocoded_from"], p["place"]) == ("local", "Dhemaji town -> place/town", "Dhemaji town")
    assert feature["geometry"]["coordinates"] == [94.60, 27.50]
    assert (p["review_status"], p["confidence"]) == ("pending", "medium")

    decide(sessions, {2: "accepted"})
    export_geojson(sessions, path)
    assert json.loads(path.read_text())["features"][0]["properties"]["review_status"] == "accepted"
    decide(sessions, {2: "rejected"})
    export_geojson(sessions, path)
    p = json.loads(path.read_text())["features"][0]["properties"]
    assert (p["review_status"], p["deaths"], p["precision"], p["confidence"]) == (None, 6, "district", "high")
