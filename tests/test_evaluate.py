"""Spec 003, R4: `dtrack eval` gets N answers per article and model, reuses the log, scores and records."""

import json
import shutil
from datetime import date
from pathlib import Path

from sqlalchemy import func, select

from conftest import ASSAM_EVENTS, FakeExtractor, Sleeps, make_event
from disaster_tracker.cli import EXIT_FAILED, EXIT_OK, main
from disaster_tracker.config import load_settings
from disaster_tracker.db import make_engine, session_factory
from disaster_tracker.evaluate import default_out_path, load_score_file
from disaster_tracker.extract import PROMPT_VERSION, Extraction, ExtractionError, prompt_fingerprint
from disaster_tracker.gold import load_gold
from disaster_tracker.models import Article, Event, LLMCall, Location, Report

SHIPPED = Path(__file__).resolve().parents[1] / "evaluation" / "gold"


def small_gold(tmp_path) -> Path:
    """Two shipped articles: Assam (3 events) and the market story (no events)."""
    folder = tmp_path / "gold"
    folder.mkdir()
    for name in ("assam-floods", "no-disaster"):
        for suffix in (".txt", ".json"):
            shutil.copy(SHIPPED / f"{name}{suffix}", folder / f"{name}{suffix}")
    return folder


def settings(db: str = "eval.db", key: str | None = None):
    env = {"DT_DATABASE_URL": f"sqlite:///{db}"}
    if key:
        env["GOOGLE_API_KEY"] = key
    return load_settings(env=env)


def run(args, extractor=None, db="eval.db", key=None, sleep=None):
    sleep = sleep if sleep is not None else Sleeps()     # an empty Sleeps() is falsy: test `is None`
    return main(["eval", *args], extractor=extractor, settings=settings(db, key), sleep=sleep)


def rows(db="eval.db"):
    with session_factory(make_engine(f"sqlite:///{db}"))() as s:
        return list(s.scalars(select(LLMCall).order_by(LLMCall.id)))


class Scripted:
    """Raises or returns the scripted outcomes in order, then repeats the last one."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[str] = []

    def extract(self, text, published_on=None):
        self.calls.append(text)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def test_eval_scores_every_model_and_prints_the_metrics(tmp_path, capsys):
    """S003-4.1: N answers per article for each model; accuracy, consistency, figures and wrong fields printed."""
    gold = small_gold(tmp_path)
    morigaon_zero = [ASSAM_EVENTS[0], ASSAM_EVENTS[1].model_copy(update={"deaths": 0}), ASSAM_EVENTS[2]]
    extractor = FakeExtractor(morigaon_zero)
    code = run(["--gold", str(gold), "--runs", "2", "--model", "model-a", "--model", "model-b",
                "--out", str(tmp_path / "s.json")], extractor)
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert len(extractor.calls) == 2 * 2 * 2                    # articles × runs × models
    assert "2 articles × 2 run(s) × 2 model(s) = 8 answers: 0 stored, 8 to request." in out
    for model in ("model-a", "model-b"):
        assert f"{model}: answered by fake-gemini-001 ×4" in out
    assert "field accuracy" in out and "events found 100.0%" in out
    assert "consistency: 2/2 articles identical in every run" in out
    assert "false zeros" in out
    assert "wrong: assam-floods / Morigaon / deaths: expected null, got 0 ×2 (2 of 2 runs)" in out
    # Its 6 and 12,000 aren't in the market story, so it is flagged: never current and unflagged (S011-3.2).
    assert ("extra event: no-disaster / Dhemaji (2 of 2 runs; current and unflagged in 0; flagged not_in_text ×2, "
            "old_date ×2)") in out


def test_answers_in_the_log_are_reused_and_only_missing_ones_requested(tmp_path, capsys):
    """S003-4.2: 2 runs, then 3 runs asks only for the third; a third eval needs no request and no API key."""
    gold = small_gold(tmp_path)
    extractor = FakeExtractor(ASSAM_EVENTS)
    assert run(["--gold", str(gold), "--runs", "2", "--out", "a.json"], extractor) == EXIT_OK
    assert len(extractor.calls) == 4
    assert run(["--gold", str(gold), "--runs", "3", "--out", "b.json"], extractor) == EXIT_OK
    assert len(extractor.calls) == 6
    assert "6 answers: 4 stored, 2 to request." in capsys.readouterr().out
    # No extractor and no key: GeminiExtractor would refuse to start, but nothing is missing.
    assert run(["--gold", str(gold), "--runs", "3", "--out", "c.json"]) == EXIT_OK
    assert load_score_file(Path("c.json"))["models"][0]["requests"] == {
        "made": 0, "reused": 6, "invalid_answers": 0, "input_tokens": 0, "output_tokens": 0}


def test_an_invalid_answer_counts_as_an_answer_with_no_events(tmp_path):
    """S003-4.2: a reply that doesn't fit the schema is scored as finding nothing, and reused, not re-asked."""
    gold = small_gold(tmp_path)
    extractor = Scripted(ExtractionError("bad json", model="fake-gemini-001"),
                         Extraction(events=[], model="fake-gemini-001"))
    assert run(["--gold", str(gold), "--runs", "1", "--out", "a.json"], extractor) == EXIT_OK
    entry = load_score_file(Path("a.json"))["models"][0]
    assert entry["requests"]["invalid_answers"] == 1 and entry["accuracy"]["event_recall"] == 0.0
    assert [r.status for r in rows()] == ["invalid", "ok"]
    assert run(["--gold", str(gold), "--runs", "1", "--out", "b.json"], extractor) == EXIT_OK
    assert len(extractor.calls) == 2                            # nothing asked again


def test_the_score_file_records_everything_needed_to_compare_later(tmp_path):
    """S003-4.4: prompt, gold set, runs and, per model, served models, versions, requests, metrics and cells."""
    gold = small_gold(tmp_path)
    extractor = FakeExtractor(ASSAM_EVENTS)
    extractor.model_version = lambda name: "fake-001-2026"       # the optional version lookup
    assert run(["--gold", str(gold), "--runs", "2", "--out", "s.json"], extractor) == EXIT_OK
    record = json.loads(Path("s.json").read_text())
    assert record["prompt_version"] == PROMPT_VERSION and record["prompt_fingerprint"] == prompt_fingerprint()
    assert record["gold"] == {"path": str(gold), "fingerprint": load_gold(gold).fingerprint, "articles": 2,
                              "events": 3}
    assert record["runs"] == 2
    (entry,) = record["models"]
    assert entry["requested_model"] == "gemini-3.1-flash-lite"
    assert entry["served_models"] == {"fake-gemini-001": 4}
    assert entry["model_versions"] == {"fake-001-2026": 4}
    assert entry["requests"]["made"] == 4
    assert entry["accuracy"]["field_accuracy"] == 1.0 and len(entry["accuracy"]["per_run"]) == 2
    assert {"fields", "figures", "consistency", "checks", "wrong", "missed", "extra", "cells"} <= set(entry)
    morigaon_deaths = next(c for c in entry["cells"] if c["event"] == "Morigaon" and c["field"] == "deaths")
    assert morigaon_deaths == {"article": "assam-floods", "event": "Morigaon", "field": "deaths",
                               "accepted": [None], "got": [None, None], "correct": 2, "runs": 2}


def test_the_default_score_file_name_never_overwrites(tmp_path):
    """S003-4.4: evaluation/scores/DATE_prompt-VERSION.json, then -2, -3."""
    first = default_out_path(tmp_path, date(2026, 12, 3))
    assert first.name == f"2026-12-03_prompt-{PROMPT_VERSION}.json"
    first.write_text("{}")
    second = default_out_path(tmp_path, date(2026, 12, 3))
    assert second.name == f"2026-12-03_prompt-{PROMPT_VERSION}-2.json"


def test_a_failed_request_stops_without_a_score_and_keeps_what_was_received(tmp_path, capsys):
    """S003-4.5: a timeout on every retry exits 1, writes no score file, and keeps the answers already logged."""
    gold = small_gold(tmp_path)
    extractor = Scripted(Extraction(events=list(ASSAM_EVENTS), model="m"), TimeoutError("Gemini is down"))
    sleeps = Sleeps()
    assert run(["--gold", str(gold), "--runs", "1", "--out", "s.json"], extractor, sleep=sleeps) == EXIT_FAILED
    assert not Path("s.json").exists()
    assert "no score was written" in capsys.readouterr().err
    assert [r.status for r in rows()] == ["ok", "error", "error", "error", "error"] and sleeps == [2, 4, 8]


def test_compare_shows_changes_and_cells_that_changed_side(tmp_path, capsys):
    """S003-4.6: old → new for the headline numbers, and the cells that went right → wrong and back."""
    gold = small_gold(tmp_path)
    before = [ASSAM_EVENTS[0], ASSAM_EVENTS[1].model_copy(update={"deaths": 0}), ASSAM_EVENTS[2]]
    after = [ASSAM_EVENTS[0].model_copy(update={"deaths": 60}), ASSAM_EVENTS[1], ASSAM_EVENTS[2]]
    assert run(["--gold", str(gold), "--runs", "1", "--out", "old.json"], FakeExtractor(before), db="a.db") == 0
    capsys.readouterr()
    assert run(["--gold", str(gold), "--runs", "1", "--out", "new.json", "--compare", "old.json"],
               FakeExtractor(after), db="b.db") == EXIT_OK
    out = capsys.readouterr().out
    assert "false zeros 1 → 0" in out and "field_accuracy" in out
    assert "now right: assam-floods / Morigaon / deaths (expected null; was 0; now null)" in out
    assert "now WRONG: assam-floods / Dhemaji / deaths (expected 6; was 6; now 60)" in out
    assert "NOT COMPARABLE" not in out


def test_compare_warns_when_the_gold_sets_differ(tmp_path, capsys):
    """S003-4.6: score files made with different gold sets are flagged as not comparable."""
    gold = small_gold(tmp_path)
    assert run(["--gold", str(gold), "--runs", "1", "--out", "old.json"], FakeExtractor(ASSAM_EVENTS)) == 0
    record = json.loads(Path("old.json").read_text())
    record["gold"]["fingerprint"] = "0000000000000000"
    Path("old.json").write_text(json.dumps(record))
    assert run(["--gold", str(gold), "--runs", "1", "--out", "new.json", "--compare", "old.json"]) == EXIT_OK
    assert "NOT COMPARABLE: the two score files used different gold sets" in capsys.readouterr().out


def test_eval_writes_nothing_but_the_llm_log(tmp_path):
    """S003-4.7: articles, reports, events and locations stay empty."""
    gold = small_gold(tmp_path)
    extractor = FakeExtractor([*ASSAM_EVENTS, make_event(place="Guwahati")])
    assert run(["--gold", str(gold), "--runs", "2", "--out", "s.json"], extractor) == EXIT_OK
    with session_factory(make_engine("sqlite:///eval.db"))() as s:
        assert [s.scalar(select(func.count()).select_from(t)) for t in (Article, Report, Event, Location)] == [0] * 4
        assert s.scalar(select(func.count()).select_from(LLMCall)) == 4
