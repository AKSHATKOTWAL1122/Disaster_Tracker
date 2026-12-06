from datetime import date

import pytest
from sqlalchemy import func, select

from conftest import (
    ASSAM_EVENTS,
    ASSAM_HITS,
    ASSAM_TEXT,
    FailingExtractor,
    FakeExtractor,
    FakeSearch,
    hit,
    make_event,
)
from disaster_tracker.extract import PROMPT_VERSION
from disaster_tracker.models import Article, Event, Location, Report
from disaster_tracker.pipeline import ArticleMeta, EmptyArticleError, ingest_article
from disaster_tracker.schema import DisasterEvent


def count(sessions, model) -> int:
    with sessions() as s:
        return s.scalar(select(func.count()).select_from(model))


def ingest_assam(sessions, text=ASSAM_TEXT, **kwargs):
    extractor = kwargs.pop("extractor", FakeExtractor(ASSAM_EVENTS))
    search = kwargs.pop("search", FakeSearch(ASSAM_HITS))
    return ingest_article(sessions, text, extractor=extractor, search=search, **kwargs), extractor, search


def test_article_text_and_metadata_are_stored_verbatim(sessions):
    """S001-3.1: the full text exactly as given, plus URL, title, outlet and publication date."""
    raw = "  " + ASSAM_TEXT + "\n\n(Updated 5 pm)  "
    meta = ArticleMeta(url="https://News.example/assam-floods?utm_source=tw", title="Assam floods",
                       outlet="Example News", published_on=date(2025, 7, 4))
    result, _, _ = ingest_assam(sessions, raw, meta=meta)
    with sessions() as s:
        article = s.get(Article, result.article_id)
    assert article.text == raw
    assert (article.url, article.title, article.outlet, article.published_on) == (
        "https://News.example/assam-floods?utm_source=tw", "Assam floods", "Example News", date(2025, 7, 4))
    assert article.url_normalized == "https://news.example/assam-floods"
    assert len(article.fingerprint) == 64


def test_the_same_article_twice_costs_nothing_and_adds_nothing(sessions):
    """S001-3.3: a known fingerprint means no LLM call, no geocoding, nothing stored, and the original's ID."""
    first, extractor, search = ingest_assam(sessions)
    calls_after_first = len(search.calls)
    before = [count(sessions, m) for m in (Article, Report, Event, Location)]

    noisy_copy = ASSAM_TEXT.upper().replace("\n", "  \n ")
    again = ingest_article(sessions, noisy_copy, extractor=extractor, search=search)

    assert again.duplicate and again.article_id == first.article_id
    assert len(extractor.calls) == 1
    assert len(search.calls) == calls_after_first
    assert [count(sessions, m) for m in (Article, Report, Event, Location)] == before


def test_same_text_stored_by_another_process_mid_run_is_reported_as_duplicate(sessions):
    """S001-3.3: if another process saves the same text while we wait for the LLM, we report it, not crash."""
    from disaster_tracker.articles import fingerprint

    class RacingExtractor(FakeExtractor):
        def extract(self, text, published_on=None):
            with sessions.begin() as other:          # "another process" wins the race
                other.add(Article(text=text, fingerprint=fingerprint(text)))
            return super().extract(text)

    result = ingest_article(sessions, ASSAM_TEXT, extractor=RacingExtractor(ASSAM_EVENTS),
                            search=FakeSearch(ASSAM_HITS))
    assert result.duplicate
    assert count(sessions, Article) == 1 and count(sessions, Report) == 0


def test_an_article_with_no_events_is_kept_so_it_is_never_sent_again(sessions):
    """S001-3.5: zero events still stores the article; submitting it again doesn't call the LLM."""
    extractor = FakeExtractor([])
    text = "Sensex closes 300 points higher on strong IT earnings."
    result = ingest_article(sessions, text, extractor=extractor, search=FakeSearch())
    assert not result.duplicate and result.outcomes == ()
    assert count(sessions, Article) == 1 and count(sessions, Report) == 0

    assert ingest_article(sessions, text, extractor=extractor, search=FakeSearch()).duplicate
    assert len(extractor.calls) == 1


def test_each_report_links_one_article_and_one_event_and_holds_its_figures(sessions):
    """S001-4.2: every report links to exactly one article and one event, with the figures as stated."""
    result, _, _ = ingest_assam(sessions)
    with sessions() as s:
        reports = s.scalars(select(Report).order_by(Report.id)).all()
        assert len(reports) == 3
        assert {r.article_id for r in reports} == {result.article_id}
        assert len({r.event_id for r in reports}) == 3
        assert [(r.hazard_code, r.place, r.deaths, r.displaced) for r in reports] == [
            ("flood", "Dhemaji", 6, 12000), ("flood", "Morigaon", None, 8500), ("landslide", "Haflong", 3, None)]


def test_each_report_gets_its_own_event_with_copied_values(sessions):
    """S005-1.4, S005-3.6: one article's reports get an event each, with exactly the report's values."""
    ingest_assam(sessions)
    with sessions() as s:
        for report in s.scalars(select(Report)):
            event = report.event
            assert len(event.reports) == 1
            assert (event.hazard_code, event.event_date, event.deaths, event.displaced, event.shelters_damaged,
                    event.is_current, event.summary, event.location_id, event.place, event.district) == (
                report.hazard_code, report.event_date, report.deaths, report.displaced, report.shelters_damaged,
                report.is_current, report.summary, report.location_id, report.place, report.district)


def test_reports_matching_the_same_osm_object_share_one_location(sessions):
    """S001-4.4: same osm_type + osm_id -> one locations row, within one article and across articles."""
    same_place = {"Dhemaji": [hit(27.48, 94.58, osm_id=101)], "Dhemaji town": [hit(27.48, 94.58, osm_id=101)]}
    two_events = [make_event(), make_event(place="Dhemaji town", deaths=1, summary="Another report in Dhemaji.")]
    ingest_article(sessions, "article one", extractor=FakeExtractor(two_events), search=FakeSearch(same_place))
    ingest_article(sessions, "article two", extractor=FakeExtractor([make_event()]), search=FakeSearch(same_place))
    assert count(sessions, Report) == 3
    assert count(sessions, Location) == 1
    with sessions() as s:
        assert {r.location_id for r in s.scalars(select(Report))} == {1}


def test_missing_figures_stay_null(sessions):
    """S001-4.5: a figure the article doesn't state is NULL, not 0, in reports and events."""
    ingest_assam(sessions)
    with sessions() as s:
        morigaon = s.scalars(select(Report).where(Report.place == "Morigaon")).one()
        assert morigaon.deaths is None and morigaon.shelters_damaged is None
        assert morigaon.event.deaths is None
        zero = s.scalar(select(func.count()).select_from(Report).where(Report.deaths == 0))
    assert zero == 0


def test_llm_failure_stores_nothing_and_the_article_can_be_resubmitted(sessions):
    """S001-4.6: if the LLM call fails, nothing is stored, and the same text works afterwards."""
    with pytest.raises(TimeoutError):
        ingest_assam(sessions, extractor=FailingExtractor())
    assert [count(sessions, m) for m in (Article, Report, Event, Location)] == [0, 0, 0, 0]

    result, _, _ = ingest_assam(sessions)
    assert not result.duplicate and len(result.outcomes) == 3


def test_database_failure_midway_rolls_back_the_whole_article(sessions):
    """S001-4.6: if a database write fails halfway, the article and the reports already written are undone."""
    bad = DisasterEvent.model_construct(**{**make_event(place="Morigaon").model_dump(), "event_type": "tornado"})
    extractor = FakeExtractor([make_event(), bad])           # second event violates the hazard foreign key
    with pytest.raises(Exception, match="(?i)foreign key"):
        ingest_article(sessions, ASSAM_TEXT, extractor=extractor, search=FakeSearch(ASSAM_HITS))
    assert [count(sessions, m) for m in (Article, Report, Event, Location)] == [0, 0, 0, 0]


def test_geocoding_errors_do_not_stop_the_article_being_saved(sessions):
    """S001-6.5: an error while geocoding is recorded on the report, and the article is saved."""
    search = FakeSearch({"Dhemaji": ASSAM_HITS["Dhemaji"]}, fail_on={"Haflong"})
    result, _, _ = ingest_assam(sessions, search=search)
    with sessions() as s:
        statuses = {r.place: (r.geocode_status, r.location_id is not None, r.geocode_error)
                    for r in s.scalars(select(Report))}
    assert statuses["Dhemaji"][:2] == ("matched", True)
    assert statuses["Morigaon"][:2] == ("not_found", False)
    assert statuses["Haflong"][0] == "error" and "Nominatim unreachable" in statuses["Haflong"][2]
    assert count(sessions, Article) == 1


def test_reports_record_the_match_details(sessions):
    """S001-6.6: the report keeps the precision and query; the location keeps coordinates and OSM identity."""
    ingest_assam(sessions)
    with sessions() as s:
        haflong = s.scalars(select(Report).where(Report.place == "Haflong")).one()
        assert (haflong.geocode_status, haflong.geocode_precision, haflong.geocode_query) == (
            "matched", "local", "Haflong")
        loc = haflong.location
        assert (loc.lat, loc.lon, loc.osm_type, loc.osm_id, loc.feature_class, loc.feature_type) == (
            25.17, 93.02, "node", 103, "place", "town")
        assert loc.display_name == "Haflong, Dima Hasao, Assam, India"


def test_reports_record_model_and_prompt_version(sessions):
    """S001-2.3: each saved report carries the model that served it and the prompt version."""
    ingest_assam(sessions, extractor=FakeExtractor(ASSAM_EVENTS, model="gemini-2.5-flash-001"))
    with sessions() as s:
        assert {(r.llm_model, r.prompt_version) for r in s.scalars(select(Report))} == {
            ("gemini-2.5-flash-001", PROMPT_VERSION)}


def test_blank_text_is_rejected_before_any_call(sessions):
    """S001-1.3: empty or whitespace-only text raises, with no external call and nothing stored."""
    extractor, search = FakeExtractor(ASSAM_EVENTS), FakeSearch(ASSAM_HITS)
    for blank in ["", "   \n\t  "]:
        with pytest.raises(EmptyArticleError):
            ingest_article(sessions, blank, extractor=extractor, search=search)
    assert extractor.calls == [] and search.calls == []
    assert count(sessions, Article) == 0


# ------------------------------------------------------------------ spec 002 ----

def logged(sessions, inner, requested="gemini-3.1-flash-lite"):
    from conftest import Sleeps
    from disaster_tracker.llm_calls import LoggedExtractor

    return LoggedExtractor(inner, sessions, requested_model=requested, sleep=Sleeps())


def test_each_report_links_to_the_llm_call_it_came_from(sessions):
    """S002-2.3: every saved report points at the llm_calls row whose answer produced it."""
    from disaster_tracker.models import LLMCall

    result, _, _ = ingest_assam(sessions, extractor=logged(sessions, FakeExtractor(ASSAM_EVENTS)))
    with sessions() as s:
        (call,) = s.scalars(select(LLMCall)).all()
        assert {r.llm_call_id for r in s.scalars(select(Report))} == {call.id}
    assert call.status == "ok" and not result.cached


def test_after_an_interrupted_run_the_stored_answer_is_reused_and_credited_to_its_model(sessions):
    """S002-3.4: Control+C during geocoding, then a re-run: no new request, the output says the answer was
    stored, and reports record the model that answered originally and link to that call."""
    from disaster_tracker.models import LLMCall

    inner = FakeExtractor(ASSAM_EVENTS, model="gemini-3.5-flash-lite")
    extractor = logged(sessions, inner, requested="gemini-2.5-flash")

    def interrupted_search(query, country_code):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        ingest_article(sessions, ASSAM_TEXT, extractor=extractor, search=interrupted_search)
    assert count(sessions, Article) == 0

    result = ingest_article(sessions, ASSAM_TEXT, extractor=extractor, search=FakeSearch(ASSAM_HITS))
    assert len(inner.calls) == 1
    assert result.cached and result.model == "gemini-3.5-flash-lite" and result.warnings == ()
    with sessions() as s:
        (call,) = s.scalars(select(LLMCall)).all()
        assert {(r.llm_model, r.llm_call_id) for r in s.scalars(select(Report))} == {("gemini-3.5-flash-lite", call.id)}


def test_a_database_failure_keeps_the_logged_answer_for_next_time(sessions):
    """S002-2.2: the article's transaction rolls back, but the llm_calls row was saved before it, so a fixed
    re-run doesn't pay again."""
    from disaster_tracker.models import LLMCall

    bad = DisasterEvent.model_construct(**{**make_event(place="Morigaon").model_dump(), "event_type": "tornado"})
    with pytest.raises(Exception, match="(?i)foreign key"):
        ingest_article(sessions, ASSAM_TEXT, extractor=logged(sessions, FakeExtractor([make_event(), bad])),
                       search=FakeSearch(ASSAM_HITS))
    assert [count(sessions, m) for m in (Article, Report, Event)] == [0, 0, 0]
    assert count(sessions, LLMCall) == 1


# ------------------------------------------------------------------ spec 006 ----

def test_every_new_article_gets_its_language(sessions):
    """S006-6.1: ingest detects the text's language (ISO 639-1) and saves it; a given language is kept."""
    from pathlib import Path

    hindi = (Path(__file__).resolve().parents[1] / "evaluation" / "gold" / "hi-bihar-flood.txt").read_text("utf-8")
    english, _, _ = ingest_assam(sessions)
    local, _, _ = ingest_assam(sessions, hindi)
    given, _, _ = ingest_assam(sessions, "Some text that is new.", meta=ArticleMeta(language="xx"))
    numbers, _, _ = ingest_assam(sessions, "12,000 / 45 / 2025-07-04")
    with sessions() as s:
        assert [s.get(Article, r.article_id).language for r in (english, local, given, numbers)] == [
            "en", "hi", "xx", None]


def test_the_llm_gets_the_text_in_its_own_language(sessions):
    """S006-6.2: the article is sent unchanged: no translation, the same text that is saved."""
    hebrew = "שני מטיילים נהרגו לאחר שנסחפו בשיטפון בנחל צין."
    result, extractor, _ = ingest_assam(sessions, hebrew)
    assert extractor.calls == [hebrew]
    with sessions() as s:
        assert s.get(Article, result.article_id).text == hebrew
