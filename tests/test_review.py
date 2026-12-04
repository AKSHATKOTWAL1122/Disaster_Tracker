"""Spec 003, R6.3–6.5: the review queue, accept and reject, and what the map shows."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import select

from conftest import ASSAM_EVENTS, ASSAM_HITS, ASSAM_TEXT, FakeExtractor, FakeSearch
from disaster_tracker.cli import EXIT_OK, EXIT_USAGE, main
from disaster_tracker.db import init_db, make_engine, session_factory
from disaster_tracker.export import export_geojson
from disaster_tracker.models import Report
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.review import decide, pending_reports

URL = "https://news.example/assam"
GEOJSON = Path("data") / "disaster_events.geojson"
# Morigaon with deaths 0 (medium) and Haflong with 30 deaths, which the article doesn't say (low).
DOUBTFUL = [ASSAM_EVENTS[0], ASSAM_EVENTS[1].model_copy(update={"deaths": 0}),
            ASSAM_EVENTS[2].model_copy(update={"deaths": 30})]


def ingest(sessions, events=DOUBTFUL):
    return ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor(events), search=FakeSearch(ASSAM_HITS),
                          meta=ArticleMeta(url=URL, published_on=date(2025, 7, 4)))


def test_dates_are_checked_against_the_articles_publication_date(sessions):
    """S003-5.4: at ingest, a date after the article's publication date is flagged, even if it's before today."""
    later = [ASSAM_EVENTS[0].model_copy(update={"date": "2025-07-10"})]
    # Saved within a month of the event, so the old-date check (spec 010) has nothing to say.
    saved_on = lambda: datetime(2025, 7, 20, tzinfo=UTC)          # noqa: E731
    (published,) = ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor(later), search=FakeSearch(ASSAM_HITS),
                                  meta=ArticleMeta(published_on=date(2025, 7, 4)), now=saved_on).outcomes
    assert [f.check for f in published.flags] == ["future_date"] and published.confidence == "low"
    # No publication date: the day it was saved is the limit, and 2025-07-10 is before it.
    (undated,) = ingest_article(sessions, ASSAM_TEXT + " Updated.", extractor=FakeExtractor(later),
                                search=FakeSearch(ASSAM_HITS), now=saved_on).outcomes
    assert undated.flags == () and undated.confidence == "high"


def cli_sessions_with_tables():
    """The database `dtrack` uses by default (cwd is a temp folder in every test)."""
    engine = make_engine("sqlite:///data/disaster_tracker.db")
    init_db(engine)
    return session_factory(engine)


def test_the_queue_lists_pending_reports_with_reasons_and_sentences(sessions):
    """S003-6.3: oldest first, with IDs, URL, place, figures, confidence, flag messages and the article's sentences."""
    ingest(sessions)
    queue = pending_reports(sessions)
    assert [q.report_id for q in queue] == [2, 3]                       # Dhemaji is high: not queued
    morigaon = queue[0]
    assert (morigaon.article_id, morigaon.url, morigaon.hazard) == (1, URL, "flood")
    assert morigaon.where == "Brahmaputra, Morigaon, Morigaon, Assam, India"
    assert morigaon.figures == {"deaths": 0, "displaced": 8500, "shelters damaged": None}
    assert morigaon.confidence == "medium"
    assert any("deaths is 0" in m for m in morigaon.messages)
    assert morigaon.sentences == ("In Morigaon, rising waters of the Brahmaputra have displaced about 8,500 people, "
                                  "though no deaths have been reported.",)
    assert queue[1].confidence == "low" and "deaths 30 does not appear" in queue[1].messages[0]


def test_dtrack_review_prints_the_queue_without_an_api_key(capsys):
    """S003-6.3: `dtrack review` needs no key and shows each pending report."""
    ingest(cli_sessions_with_tables())
    assert main(["review"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "report #2 (article #1 | https://news.example/assam)" in out
    assert "    ! deaths is 0." in out and "  > In Morigaon, rising waters" in out
    assert "2 report(s) to review." in out


def test_accept_and_reject_set_the_status_and_time(sessions):
    """S003-6.4: decisions are recorded with the time; accepted and rejected reports leave the queue."""
    ingest(sessions)
    when = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    decide(sessions, {2: "accepted", 3: "rejected"}, now=lambda: when)
    with sessions() as s:
        reports = {r.id: r for r in s.scalars(select(Report))}
    assert (reports[2].review_status, reports[3].review_status) == ("accepted", "rejected")
    assert reports[2].reviewed_at.replace(tzinfo=UTC) == when
    assert pending_reports(sessions) == []


def test_an_unknown_id_changes_nothing(capsys):
    """S003-6.4: one unknown ID: nothing is accepted or rejected, exit status 2."""
    sessions = cli_sessions_with_tables()
    ingest(sessions)
    assert main(["review", "--accept", "2", "--reject", "3", "99"]) == EXIT_USAGE
    assert "no report with ID 99. Nothing was changed." in capsys.readouterr().err
    assert len(pending_reports(sessions)) == 2


def test_rejecting_takes_the_event_off_the_map_but_keeps_it(capsys):
    """S003-6.4, S003-6.5: --reject re-exports the GeoJSON without that event; the report stays in the database."""
    sessions = cli_sessions_with_tables()
    ingest(sessions)
    assert main(["review", "--reject", "3", "--accept", "2"]) == EXIT_OK
    features = json.loads(GEOJSON.read_text())["features"]
    assert sorted(f["properties"]["place"] for f in features) == ["Dhemaji", "Morigaon"]
    with sessions() as s:
        assert s.get(Report, 3).review_status == "rejected" and s.get(Report, 3).deaths == 30


def test_features_carry_confidence_and_review_status(sessions, tmp_path):
    """S003-6.5: each feature has `confidence` and `review_status`; an accepted doubtful event stays mapped."""
    ingest(sessions)
    decide(sessions, {2: "accepted"})
    path = tmp_path / "map.geojson"
    export_geojson(sessions, path)
    props = {f["properties"]["place"]: f["properties"] for f in json.loads(path.read_text())["features"]}
    assert {p: (v["confidence"], v["review_status"]) for p, v in props.items()} == {
        "Dhemaji": ("high", None), "Morigaon": ("medium", "accepted"), "Haflong": ("low", "pending")}


def test_a_sentence_ends_at_the_danda():
    """S006-6.4: Hindi, Bengali and Assamese end sentences with । ; each is shown on its own."""
    from disaster_tracker.review import sentences_naming

    text = "दरभंगा में बाढ़ आई है। Sitamarhi में 12 हजार लोग निकाले गए। बाकी इलाके सुरक्षित हैं।"
    assert sentences_naming(text, ["Sitamarhi"]) == ("Sitamarhi में 12 हजार लोग निकाले गए।",)


def test_without_a_sentence_naming_the_place_the_sentences_stating_its_figures_are_shown():
    """S006-6.4: the LLM names places in Latin script; in a Hindi article the figures find the sentences."""
    from pathlib import Path

    from disaster_tracker.review import sentences_naming

    text = (Path(__file__).resolve().parents[1] / "evaluation" / "gold" / "hi-bihar-flood.txt").read_text("utf-8")
    found = sentences_naming(text, [None, "Sitamarhi", "Sitamarhi"], [None, 12000, 300])
    assert found == ("वहां 12 हजार लोगों को सुरक्षित स्थानों पर पहुंचाया गया है और 300 कच्चे मकान क्षतिग्रस्त हुए हैं।",)
    assert sentences_naming(text, ["Sitamarhi"], [None, None, None]) == ()
