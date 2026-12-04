"""Spec 003, R7: re-extracting stored articles after a model or prompt change."""

import io

import pytest
from sqlalchemy import func, select

from conftest import (
    ASSAM_EVENTS,
    ASSAM_HITS,
    ASSAM_PUBLISHED,
    ASSAM_TEXT,
    FailingExtractor,
    FakeExtractor,
    FakeSearch,
    make_event,
)
from disaster_tracker.cli import EXIT_FAILED, EXIT_INTERRUPTED, EXIT_OK, main
from disaster_tracker.config import load_settings
from disaster_tracker.db import init_db, make_engine, session_factory
from disaster_tracker.extract import PROMPT_VERSION
from disaster_tracker.llm_calls import LoggedExtractor
from disaster_tracker.models import Article, Event, LLMCall, Location, Report
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.reextract import outdated, reextract_article

OLD, NEW = "model-old", "model-new"
FIXED = [ASSAM_EVENTS[0], ASSAM_EVENTS[1], ASSAM_EVENTS[2]]                       # Morigaon deaths None
ZERO = [ASSAM_EVENTS[0], ASSAM_EVENTS[1].model_copy(update={"deaths": 0}), ASSAM_EVENTS[2]]


def logged(sessions, model, events, served=None):
    return LoggedExtractor(FakeExtractor(events, model=served or model), sessions, requested_model=model,
                           sleep=lambda _s: None)


def ingest(sessions, text, model, events=ZERO):
    return ingest_article(sessions, text, extractor=logged(sessions, model, events), search=FakeSearch(ASSAM_HITS),
                          meta=ArticleMeta(published_on=ASSAM_PUBLISHED))


def count(sessions, table):
    with sessions() as s:
        return s.scalar(select(func.count()).select_from(table))


def test_only_articles_answered_by_another_model_or_prompt_are_planned(sessions):
    """S003-7.1: judged by the call behind the reports, by spec 001 report fields, or by the newest logged answer."""
    a = ingest(sessions, "Floods in Dhemaji killed 6.", OLD).article_id                    # other model: planned
    b = ingest(sessions, "Floods in Morigaon displaced 8,500.", NEW).article_id            # up to date
    # Spec 001 style: no logged call; its recorded model and prompt decide.
    c = ingest_article(sessions, "A landslide near Haflong killed 3.", extractor=FakeExtractor(ZERO, model=NEW),
                       search=FakeSearch()).article_id
    d = ingest_article(sessions, "Floods in Majuli.", extractor=FakeExtractor(ZERO, model=NEW),
                       search=FakeSearch()).article_id
    with sessions.begin() as s:
        for r in s.scalars(select(Report).where(Report.article_id == d)):
            r.prompt_version = "000.9"
    # No reports: the newest logged answer decides; with no log at all, it is planned.
    e = ingest(sessions, "Shares rose.", NEW, events=[]).article_id
    f = ingest(sessions, "Shares fell.", OLD, events=[]).article_id
    with sessions.begin() as s:
        g = Article(text="Old text with no log.", fingerprint="g" * 64)
        s.add(g)
        s.flush()
        g = g.id

    planned, up_to_date = outdated(sessions, NEW)
    assert [p.article_id for p in planned] == [a, d, f, g]
    assert up_to_date == 3 and {b, c, e}.isdisjoint(p.article_id for p in planned)
    assert planned[0].was == f"{OLD}, prompt {PROMPT_VERSION}"
    assert planned[-1].was == "no record of the model or prompt"


def test_a_stored_answer_is_used_so_nothing_is_paid_twice(sessions):
    """S003-7.2: an answer already logged for the configured model and prompt is reused: no request."""
    article = ingest(sessions, ASSAM_TEXT, OLD).article_id
    new = logged(sessions, NEW, FIXED)
    new.extract(ASSAM_TEXT, ASSAM_PUBLISHED)    # e.g. answered during `dtrack eval`, with the same date
    calls_before = len(new.inner.calls)
    result = reextract_article(sessions, article, extractor=new, search=FakeSearch(ASSAM_HITS))
    assert result.cached and len(new.inner.calls) == calls_before
    assert outdated(sessions, NEW) == ([], 1)


def test_reports_and_events_are_replaced_as_ingest_makes_them(sessions):
    """S005-4.6: new reports (checked, geocoded, linked to their call); article and locations kept; old call kept."""
    article = ingest(sessions, ASSAM_TEXT, OLD).article_id
    with sessions() as s:
        old_call = s.scalars(select(LLMCall)).one().id
        locations = count(sessions, Location)
    new = logged(sessions, NEW, FIXED)
    result = reextract_article(sessions, article, extractor=new, search=FakeSearch(ASSAM_HITS))
    with sessions() as s:
        reports = s.scalars(select(Report).order_by(Report.id)).all()
        assert [r.article_id for r in reports] == [article] * 3
        new_call = s.scalars(select(LLMCall.id).where(LLMCall.id != old_call)).one()
        assert {r.llm_call_id for r in reports} == {new_call} and not result.cached
        morigaon = next(r for r in reports if r.place == "Morigaon")
        assert morigaon.deaths is None and morigaon.confidence == "high" and morigaon.flags == []
        assert all(r.geocode_status == "matched" for r in reports)
        assert s.get(LLMCall, old_call) is not None                               # the old answer stays traceable
    assert count(sessions, Event) == 3 and count(sessions, Report) == 3
    assert count(sessions, Location) == locations and count(sessions, Article) == 1


def test_a_failure_leaves_the_article_as_it_was(sessions, monkeypatch):
    """S005-4.6: if the LLM or the save fails, the article keeps its old reports and events."""
    article = ingest(sessions, ASSAM_TEXT, OLD).article_id
    failing = LoggedExtractor(FailingExtractor(PermissionError("bad key")), sessions, requested_model=NEW,
                              sleep=lambda _s: None)
    with pytest.raises(PermissionError):
        reextract_article(sessions, article, extractor=failing, search=FakeSearch(ASSAM_HITS))

    import disaster_tracker.reextract as module

    def broken_save(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(module, "save_reports", broken_save)
    with pytest.raises(RuntimeError):
        reextract_article(sessions, article, extractor=logged(sessions, NEW, FIXED), search=FakeSearch(ASSAM_HITS))
    with sessions() as s:
        assert sorted(r.deaths if r.deaths is not None else -1 for r in s.scalars(select(Report))) == [0, 3, 6]
    assert count(sessions, Event) == 3


# ------------------------------------------------------------------------------ CLI ----

def settings(model):
    return load_settings(env={"DT_LLM_MODEL": model})


def cli_ingest(monkeypatch, text, model, events=ZERO):
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert main(["ingest"], extractor=FakeExtractor(events, model=model), search=FakeSearch(ASSAM_HITS),
                settings=settings(model)) == EXIT_OK


def test_reextract_prints_what_changed_and_a_summary(monkeypatch, capsys):
    """S003-7.4: changed figures old → new, added and removed events, counts, GeoJSON, exit 0."""
    cli_ingest(monkeypatch, ASSAM_TEXT, OLD)
    cli_ingest(monkeypatch, "Floods in Majuli.", NEW, events=[make_event(place="Majuli", deaths=None,
                                                                          displaced=None)])
    capsys.readouterr()
    new_answer = [*FIXED[:2], make_event(place="Silchar", district="Cachar", deaths=None, displaced=None)]
    code = main(["reextract"], extractor=FakeExtractor(new_answer, model=NEW), search=FakeSearch(ASSAM_HITS),
                settings=settings(NEW))
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "[1/1] article #1: 3 event(s)" in out
    assert "    Morigaon: deaths 0 → None" in out
    assert "    removed: landslide at Haflong" in out and "    added: flood at Silchar" in out
    assert "1 re-extracted with model-new, prompt" in out and "1 already up to date, 0 failed, 0 not attempted" in out
    assert "current mapped event(s) in data/disaster_events.geojson" in out


def test_reextract_stops_after_three_failures_in_a_row(monkeypatch, capsys):
    """S003-7.4: a dead LLM stops the run after 3 failures; failed articles keep their old reports; exit 1."""
    for text in ("Floods in Dhemaji killed 6.", "Floods in Morigaon.", "Floods in Majuli.", "Floods in Jorhat."):
        cli_ingest(monkeypatch, text, OLD)
    code = main(["reextract"], extractor=FailingExtractor(PermissionError("bad key")), search=FakeSearch(),
                settings=settings(NEW), sleep=lambda _s: None)
    out, err = capsys.readouterr()
    assert code == EXIT_FAILED
    assert out.count("FAILED, left as it was") == 3 and "0 re-extracted" in out and "1 not attempted" in out
    assert "Stopped after 3 failures in a row" in err


def test_control_c_keeps_finished_articles(monkeypatch, capsys):
    """S003-7.4: Control+C during the second article keeps the first one re-extracted; exit 130."""
    cli_ingest(monkeypatch, "Floods in Dhemaji killed 6.", OLD)
    cli_ingest(monkeypatch, "Floods in Morigaon.", OLD)

    class InterruptSecond(FakeExtractor):
        def extract(self, text, published_on=None):
            if len(self.calls) == 1:
                raise KeyboardInterrupt
            return super().extract(text, published_on)

    code = main(["reextract"], extractor=InterruptSecond(FIXED, model=NEW), search=FakeSearch(ASSAM_HITS),
                settings=settings(NEW))
    assert code == EXIT_INTERRUPTED
    engine = make_engine("sqlite:///data/disaster_tracker.db")
    init_db(engine)
    assert outdated(session_factory(engine), NEW)[1] == 1                 # the first one is done


def test_dry_run_lists_and_counts_requests_but_changes_nothing(monkeypatch, capsys):
    """S003-7.5: --dry-run prints the plan and how many need a request; no request, no change."""
    cli_ingest(monkeypatch, ASSAM_TEXT, OLD)
    cli_ingest(monkeypatch, "Floods in Majuli.", OLD)
    sessions = session_factory(make_engine("sqlite:///data/disaster_tracker.db"))
    logged(sessions, NEW, FIXED).extract(ASSAM_TEXT)            # one already has an answer for the new model
    capsys.readouterr()
    extractor = FakeExtractor(FIXED, model=NEW)
    assert main(["reextract", "--dry-run"], extractor=extractor, settings=settings(NEW)) == EXIT_OK
    out = capsys.readouterr().out
    assert f"article #1: was {OLD}, prompt {PROMPT_VERSION} (stored answer)" in out
    assert f"article #2: was {OLD}, prompt {PROMPT_VERSION} (needs a request)" in out
    assert "2 article(s) to re-extract with model-new" in out and "(1 need a new request)" in out
    assert extractor.calls == []
    with sessions() as s:
        assert {r.llm_model for r in s.scalars(select(Report))} == {OLD}
