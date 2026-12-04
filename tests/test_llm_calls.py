"""Spec 002, R1–R4: LoggedExtractor stores answers, retries, logs every request and warns on model changes."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

import disaster_tracker.llm_calls as llm_calls_module
from conftest import ASSAM_EVENTS, ASSAM_TEXT, FakeExtractor, Sleeps, google_error, make_event
from disaster_tracker.extract import PROMPT_VERSION, Extraction, ExtractionError
from disaster_tracker.llm_calls import LoggedExtractor
from disaster_tracker.models import LLMCall

REQUESTED = "gemini-3.1-flash-lite"
RAW = {"content": '{"events": [...]}', "response_metadata": {"model_name": REQUESTED},
       "usage_metadata": {"input_tokens": 812, "output_tokens": 240, "total_tokens": 1052}}


class ScriptedExtractor:
    """Raises or returns the scripted outcomes in order; records every text it was asked about."""

    def __init__(self, *outcomes: BaseException | Extraction):
        self.outcomes = list(outcomes)
        self.calls: list[str] = []

    def extract(self, text: str, published_on=None) -> Extraction:
        self.calls.append(text)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def answer(model: str = REQUESTED, events=None) -> Extraction:
    return Extraction(events=list(ASSAM_EVENTS if events is None else events), model=model, raw=RAW)


class Clock:
    """A monotonic clock that moves 1.5 s every time it is read."""

    def __init__(self):
        self.t = 100.0

    def __call__(self) -> float:
        self.t += 1.5
        return self.t


def logged(sessions, inner, *, requested=REQUESTED, sleeps=None, now=None) -> LoggedExtractor:
    kwargs = {"now": now} if now else {}
    return LoggedExtractor(inner, sessions, requested_model=requested, sleep=sleeps if sleeps is not None else Sleeps(),
                           clock=Clock(), **kwargs)


def rows(sessions) -> list[LLMCall]:
    with sessions() as s:
        return list(s.scalars(select(LLMCall).order_by(LLMCall.id)))


# --------------------------------------------------------------------- R1 retries ----

def test_transient_failures_are_retried_with_2_4_8_second_waits(sessions):
    """S002-1.1: a 503, a 429 and a timeout, then success: 4 requests, waits of 2, 4 and 8 s."""
    sleeps = Sleeps()
    inner = ScriptedExtractor(google_error(503), google_error(429), TimeoutError("slow"), answer())
    result = logged(sessions, inner, sleeps=sleeps).extract(ASSAM_TEXT)
    assert len(inner.calls) == 4 and sleeps == [2, 4, 8]
    assert [e.place for e in result.events] == ["Dhemaji", "Morigaon", "Haflong"]


def test_permanent_failures_are_not_retried(sessions):
    """S002-1.2: a bad API key (401) gets one request and no wait."""
    sleeps = Sleeps()
    inner = ScriptedExtractor(google_error(401))
    with pytest.raises(Exception, match="401"):
        logged(sessions, inner, sleeps=sleeps).extract(ASSAM_TEXT)
    assert len(inner.calls) == 1 and sleeps == []


def test_an_answer_that_does_not_fit_the_schema_is_not_retried(sessions):
    """S002-1.2: an invalid answer is not asked for again."""
    inner = ScriptedExtractor(ExtractionError("did not match", raw={"content": "nonsense"}, model=REQUESTED))
    with pytest.raises(ExtractionError):
        logged(sessions, inner).extract(ASSAM_TEXT)
    assert len(inner.calls) == 1


def test_when_every_attempt_fails_the_error_says_how_many(sessions):
    """S002-1.6: four timeouts: the last error is raised, noting that 4 attempts were made."""
    inner = ScriptedExtractor(*(TimeoutError(f"timeout {n}") for n in range(1, 5)))
    with pytest.raises(TimeoutError, match="timeout 4") as caught:
        logged(sessions, inner).extract(ASSAM_TEXT)
    assert caught.value.__notes__ == ["gave up after 4 attempts"]


# ------------------------------------------------------------------------- R2 log ----

def test_every_request_gets_a_row_with_everything_needed_to_trace_it(sessions):
    """S002-2.1: one llm_calls row per request, retries included, with input, answer, models, tokens and timing."""
    started = datetime(2026, 12, 3, 9, 30, tzinfo=UTC)
    inner = ScriptedExtractor(TimeoutError("slow"), answer(model="gemini-3.5-flash-lite"))
    result = logged(sessions, inner, now=lambda: started).extract(ASSAM_TEXT)

    failed, ok = rows(sessions)
    assert (failed.attempt, failed.status, failed.served_model, failed.events) == (1, "error", None, None)
    assert failed.error == "TimeoutError: slow"
    assert (ok.attempt, ok.status, ok.id) == (2, "ok", result.llm_call_id)
    assert len(ok.article_fingerprint) == 64 and ok.input_text == ASSAM_TEXT
    assert (ok.requested_model, ok.served_model, ok.prompt_version) == (REQUESTED, "gemini-3.5-flash-lite",
                                                                       PROMPT_VERSION)
    assert ok.raw_output == RAW
    assert [e["place"] for e in ok.events] == ["Dhemaji", "Morigaon", "Haflong"]
    assert ok.events[1]["deaths"] is None                       # "not reported" survives the round trip
    assert (ok.input_tokens, ok.output_tokens, ok.duration_ms) == (812, 240, 1500)
    assert ok.started_at.replace(tzinfo=UTC) == started and ok.error is None


def test_an_invalid_answer_is_logged_with_what_came_back(sessions):
    """S002-2.1: a reply that doesn't fit the schema is logged as `invalid`, with the raw reply and the model."""
    inner = ScriptedExtractor(ExtractionError("did not match", raw={"content": "nonsense"}, model="gemini-3.6-flash"))
    with pytest.raises(ExtractionError):
        logged(sessions, inner).extract(ASSAM_TEXT)
    (row,) = rows(sessions)
    assert (row.status, row.served_model, row.raw_output, row.events) == (
        "invalid", "gemini-3.6-flash", {"content": "nonsense"}, None)
    assert row.error == "ExtractionError: did not match"


def test_the_log_is_kept_when_the_article_is_not_saved(sessions):
    """S002-2.2: rows are saved at once: a failed extraction leaves its 4 attempts in the log, and nothing else."""
    from disaster_tracker.models import Article

    inner = ScriptedExtractor(*(google_error(503) for _ in range(4)))
    with pytest.raises(Exception, match="503"):
        logged(sessions, inner).extract(ASSAM_TEXT)
    assert [r.status for r in rows(sessions)] == ["error"] * 4
    with sessions() as s:
        assert s.scalars(select(Article)).all() == []


# ----------------------------------------------------------------- R3 stored answers ----

def test_the_same_text_is_answered_from_the_log_without_a_request(sessions):
    """S002-3.1: an `ok` answer for the same text, model asked for and prompt version is reused: no request."""
    inner = FakeExtractor(ASSAM_EVENTS, model=REQUESTED)
    extractor = logged(sessions, inner)
    first = extractor.extract(ASSAM_TEXT)
    again = extractor.extract("  " + ASSAM_TEXT.upper() + "\n")       # same fingerprint: case and spaces ignored
    assert len(inner.calls) == 1 and len(rows(sessions)) == 1
    assert again.cached and not first.cached
    assert again.llm_call_id == first.llm_call_id
    assert again.events == first.events


def test_a_different_model_or_prompt_version_is_asked_again(sessions, monkeypatch):
    """S002-3.2: a stored answer is only reused for the same requested model and prompt version."""
    inner = FakeExtractor(ASSAM_EVENTS, model=REQUESTED)
    logged(sessions, inner).extract(ASSAM_TEXT)

    logged(sessions, inner, requested="gemini-3.5-flash").extract(ASSAM_TEXT)
    assert len(inner.calls) == 2

    monkeypatch.setattr(llm_calls_module, "PROMPT_VERSION", "999.1")
    logged(sessions, inner).extract(ASSAM_TEXT)
    assert len(inner.calls) == 3


def test_failed_and_invalid_calls_are_never_reused(sessions):
    """S002-3.3: after an `error` and an `invalid` call, the next extraction asks again."""
    inner = ScriptedExtractor(google_error(401), ExtractionError("did not match"), answer())
    extractor = logged(sessions, inner)
    for expected in (Exception, ExtractionError):
        with pytest.raises(expected):
            extractor.extract(ASSAM_TEXT)
    result = extractor.extract(ASSAM_TEXT)
    assert not result.cached and len(inner.calls) == 3
    assert [r.status for r in rows(sessions)] == ["error", "invalid", "ok"]


# ------------------------------------------------------------------ R4 model warnings ----

def test_warns_when_a_different_model_answers(sessions):
    """S002-4.1: asked for one model, another answered: the warning names both."""
    result = logged(sessions, ScriptedExtractor(answer(model="gemini-3.5-flash-lite")),
                    requested="gemini-2.5-flash").extract(ASSAM_TEXT)
    assert result.warnings == (
        "asked for gemini-2.5-flash, but gemini-3.5-flash-lite answered. Reports record gemini-3.5-flash-lite.",)


def test_no_warning_when_the_model_asked_for_answers(sessions):
    """S002-4.1: the model that answered is the one asked for, and nothing changed: no warning."""
    extractor = logged(sessions, ScriptedExtractor(answer(), answer()))
    assert extractor.extract("article one").warnings == ()
    assert extractor.extract("article two").warnings == ()


def test_warns_when_the_answering_model_changes_between_runs(sessions):
    """S002-4.2: last time Y answered, now Z did: the warning names both models and when Y answered."""
    yesterday = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
    logged(sessions, ScriptedExtractor(answer(model="gemini-3.5-flash-lite")), requested="gemini-2.5-flash",
           now=lambda: yesterday).extract("article one")

    result = logged(sessions, ScriptedExtractor(answer(model="gemini-3.6-flash")),
                    requested="gemini-2.5-flash").extract("article two")
    assert result.warnings[1] == (
        "the model answering gemini-2.5-flash has changed: gemini-3.5-flash-lite answered on 2026-12-02, "
        "gemini-3.6-flash answered now. Figures from the two may not be comparable.")


def test_a_stored_answer_brings_no_warnings(sessions):
    """S002-4.2: reusing a stored answer makes no request, so there is nothing new to warn about."""
    extractor = logged(sessions, FakeExtractor([make_event()], model="gemini-3.5-flash-lite"),
                       requested="gemini-2.5-flash")
    assert extractor.extract(ASSAM_TEXT).warnings
    assert extractor.extract(ASSAM_TEXT).warnings == ()


# ------------------------------------------------------------------ spec 003: model version ----

class Versions:
    """A fake model list: name -> version, counting the lookups; a name mapped to an exception raises it."""

    def __init__(self, **versions):
        self.versions = versions
        self.asked: list[str] = []

    def __call__(self, name: str) -> str | None:
        self.asked.append(name)
        value = self.versions[name.replace("-", "_").replace(".", "_")]
        if isinstance(value, BaseException):
            raise value
        return value


def test_each_row_records_the_listed_version_of_the_model_that_answered(sessions):
    """S003-1.1: the version of the *served* model is recorded, looked up once per name per run."""
    versions = Versions(gemini_3_5_flash_lite="3.5-flash-lite-07-2026")
    inner = ScriptedExtractor(answer("gemini-3.5-flash-lite"), answer("gemini-3.5-flash-lite"),
                              ExtractionError("bad", model="gemini-3.5-flash-lite"))
    extractor = LoggedExtractor(inner, sessions, requested_model="gemini-2.5-flash", sleep=Sleeps(), clock=Clock(),
                                versions=versions)
    first = extractor.extract("article one")
    extractor.extract("article two")
    with pytest.raises(ExtractionError):
        extractor.extract("article three")
    assert first.model_version == "3.5-flash-lite-07-2026"
    assert [(r.status, r.model_version) for r in rows(sessions)] == [
        ("ok", "3.5-flash-lite-07-2026"), ("ok", "3.5-flash-lite-07-2026"), ("invalid", "3.5-flash-lite-07-2026")]
    assert versions.asked == ["gemini-3.5-flash-lite"]


def test_the_gemini_extractor_asks_the_model_list():
    """S003-1.1: GeminiExtractor.model_version reads models.get(name).version through the library's client."""
    from types import SimpleNamespace

    from disaster_tracker.extract import GeminiExtractor

    asked = []
    extractor = GeminiExtractor("gemini-3.1-flash-lite", "not-a-real-key")
    models = SimpleNamespace(get=lambda model: asked.append(model) or SimpleNamespace(version="3.1-flash-lite-05-2026"))
    extractor.llm = SimpleNamespace(client=SimpleNamespace(models=models))
    assert extractor.model_version("gemini-3.1-flash-lite") == "3.1-flash-lite-05-2026"
    assert asked == ["gemini-3.1-flash-lite"]


def test_a_failed_version_lookup_warns_once_and_keeps_the_answer(sessions):
    """S003-1.2: no version recorded, one warning per model name, and the answer is still used."""
    versions = Versions(gemini_3_1_flash_lite=ConnectionError("no route"))
    extractor = LoggedExtractor(ScriptedExtractor(answer(), answer()), sessions, requested_model=REQUESTED,
                                sleep=Sleeps(), clock=Clock(), versions=versions)
    first = extractor.extract("article one")
    second = extractor.extract("article two")
    assert [e.place for e in first.events] == ["Dhemaji", "Morigaon", "Haflong"]
    assert [r.model_version for r in rows(sessions)] == [None, None]
    assert [w for w in first.warnings if "version" in w] == [
        "couldn't look up the version of gemini-3.1-flash-lite, so it isn't recorded (ConnectionError: no route)."]
    assert second.warnings == () and versions.asked == ["gemini-3.1-flash-lite"]


def test_warns_when_the_version_behind_a_model_name_changes(sessions):
    """S003-1.3: same name, new listed version -> a warning naming both versions and the earlier date."""
    yesterday = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    LoggedExtractor(ScriptedExtractor(answer()), sessions, requested_model=REQUESTED, sleep=Sleeps(), clock=Clock(),
                    now=lambda: yesterday, versions=Versions(gemini_3_1_flash_lite="3.1-flash-lite-05-2026")
                    ).extract("article one")
    today = LoggedExtractor(ScriptedExtractor(answer()), sessions, requested_model=REQUESTED, sleep=Sleeps(),
                            clock=Clock(), versions=Versions(gemini_3_1_flash_lite="3.1-flash-lite-11-2026"))
    result = today.extract("article two")
    assert result.warnings == (
        "the version of gemini-3.1-flash-lite has changed: 3.1-flash-lite-05-2026 answered on 2026-12-02, "
        "3.1-flash-lite-11-2026 answered now. Figures from the two may not be comparable.",)


def test_no_version_warning_against_rows_without_a_version(sessions):
    """S003-1.3: rows logged before spec 003 have no version, so upgrading gives no false warning."""
    logged(sessions, ScriptedExtractor(answer())).extract("article one")          # no lookup: no version
    result = LoggedExtractor(ScriptedExtractor(answer()), sessions, requested_model=REQUESTED, sleep=Sleeps(),
                             clock=Clock(), versions=Versions(gemini_3_1_flash_lite="3.1-flash-lite-05-2026")
                             ).extract("article two")
    assert result.warnings == ()


def test_ingest_shows_the_model_version_also_for_a_stored_answer(sessions, capsys, monkeypatch):
    """S003-1.4: the printed model line carries the version; a stored answer shows the version recorded with it."""
    import io

    from conftest import ASSAM_HITS, FakeSearch
    from disaster_tracker.cli import main
    from disaster_tracker.config import load_settings

    extractor = FakeExtractor(ASSAM_EVENTS, model=REQUESTED)
    extractor.model_version = lambda name: "3.1-flash-lite-05-2026"
    settings = load_settings(env={"DT_DATABASE_URL": "sqlite:///v.db"})
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest"], extractor=extractor, search=FakeSearch(ASSAM_HITS), settings=settings) == 0
    assert "(model gemini-3.1-flash-lite (3.1-flash-lite-05-2026), prompt" in capsys.readouterr().out

    from disaster_tracker.db import make_engine, session_factory
    from disaster_tracker.models import Article, Event, Report
    with session_factory(make_engine("sqlite:///v.db")).begin() as s:   # keep the log, forget the article
        for model in (Report, Event, Article):
            s.query(model).delete()
    extractor.model_version = lambda name: "should not be asked"
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest"], extractor=extractor, search=FakeSearch(ASSAM_HITS), settings=settings) == 0
    out = capsys.readouterr().out
    assert "stored one" in out and "(model gemini-3.1-flash-lite (3.1-flash-lite-05-2026), prompt" in out
