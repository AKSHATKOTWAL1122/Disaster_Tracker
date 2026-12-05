"""Spec 003, R8: constitution rule 8 as a check. The current prompt and default model must have a recorded score.

Score files are written by `uv run dtrack eval` into evaluation/scores/ and committed. These tests only
read them: they make no request.
"""

import json
from pathlib import Path

from disaster_tracker.config import DEFAULT_MODEL
from disaster_tracker.extract import PROMPT_VERSION, prompt_fingerprint
from disaster_tracker.gold import load_gold

ROOT = Path(__file__).resolve().parents[1]
SCORES = ROOT / "evaluation" / "scores"
GOLD = load_gold(ROOT / "evaluation" / "gold")
BASELINE_PROMPT = "001.1"            # the prompt before spec 003's fix


def recorded() -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(SCORES.glob("*.json"))]


def entry(record: dict, model: str) -> dict | None:
    return next((m for m in record["models"] if m["requested_model"] == model), None)


def current_scores() -> list[dict]:
    """Default-model entries recorded with the current prompt, the shipped gold set and ≥ 2 runs."""
    return [entry(r, DEFAULT_MODEL) for r in recorded()
            if r["prompt_fingerprint"] == prompt_fingerprint() and r["gold"]["fingerprint"] == GOLD.fingerprint
            and r["runs"] >= 2 and entry(r, DEFAULT_MODEL) is not None]


def test_the_current_prompt_and_default_model_have_a_recorded_score():
    """S003-8.1: no merge of a prompt, schema, model or gold change without a recorded `dtrack eval` score."""
    assert current_scores(), (
        f"No score in {SCORES.relative_to(ROOT)} for prompt {PROMPT_VERSION} ({prompt_fingerprint()}), "
        f"model {DEFAULT_MODEL}, gold set {GOLD.fingerprint} and at least 2 runs. Constitution rule 8: run "
        "`uv run dtrack eval --compare <the previous score file>` and commit the score file it writes.")


def test_the_recorded_score_has_no_false_zero_for_deaths():
    """S003-8.2: the known defect (deaths 0 for 'no deaths have been reported') is gone, as measured."""
    scores = current_scores()
    assert scores, "no recorded score for the current prompt (see S003-8.1)"
    assert all(s["figures"]["deaths"]["false_zero"] == 0 for s in scores), [
        w for s in scores for w in s["wrong"] if w["field"] == "deaths"]


def test_the_baseline_before_the_fix_stays_recorded():
    """S003-8.3: the score of prompt 001.1 with the default model is kept, so the fix can be compared."""
    assert any(r["prompt_version"] == BASELINE_PROMPT and entry(r, DEFAULT_MODEL) for r in recorded())


def test_the_guard_reads_real_score_files():
    """S003-8.1: the check must not pass by finding nothing: there are score files, and each one is readable."""
    records = recorded()
    assert records
    for r in records:
        assert {"prompt_version", "prompt_fingerprint", "gold", "runs", "models"} <= set(r)


EARLIER_SCORE = SCORES / "2026-12-05_prompt-003.1.json"     # prompt 003.1 on spec 006's 17 gold articles


def field_accuracy(model: dict, articles: set[str] | None = None) -> dict[str, float]:
    """Accuracy per field, from a score file's cells: over all its articles, or only these."""
    totals: dict[str, list[int]] = {}
    for cell in model["cells"]:
        if articles is not None and cell["article"] not in articles:
            continue
        right_runs = totals.setdefault(cell["field"], [0, 0])
        right_runs[0] += cell["correct"]
        right_runs[1] += cell["runs"]
    return {field: right / runs for field, (right, runs) in totals.items() if runs}


def test_the_local_language_fix_is_measured_and_costs_no_field_anything():
    """S006-6.6: the shipped prompt's score has no deaths false zero, the Hindi null is right in every run, and no
    field is less accurate than with prompt 003.1 on the same gold set: spec 006's 17 articles, compared on
    those even after later specs add more (the current prompt keeps the fix)."""
    record = json.loads(EARLIER_SCORE.read_text(encoding="utf-8"))
    earlier = entry(record, DEFAULT_MODEL)
    articles = {c["article"] for c in earlier["cells"]}                 # the article with no event has no cell
    assert record["prompt_version"] == "003.1" and record["gold"]["articles"] == 17 and len(articles) == 16
    assert earlier["figures"]["deaths"]["false_zero"] > 0          # the defect was there, measured
    scores = current_scores()
    assert scores, "no recorded score for the current prompt (see S003-8.1)"
    before = field_accuracy(earlier)
    for score in scores:
        assert score["figures"]["deaths"]["false_zero"] == 0
        sitamarhi = next(c for c in score["cells"] if (c["article"], c["event"], c["field"]) ==
                         ("hi-bihar-flood", "Sitamarhi", "deaths"))
        assert sitamarhi["correct"] == sitamarhi["runs"], sitamarhi["got"]
        after = field_accuracy(score, articles)
        assert {f: (before[f], after.get(f)) for f in before if after.get(f, 0) < before[f]} == {}


DATES_BASELINE = SCORES / "2026-12-05_prompt-006.3_gold-21.json"     # prompt 006.3 on spec 010's gold set


def test_relative_dates_are_right_and_cost_no_field_anything():
    """S010-2.3: the shipped prompt's score has every date of the relative-date gold articles right in every run,
    no deaths false zero, and no field less accurate than prompt 006.3's on the same gold set."""
    record = json.loads(DATES_BASELINE.read_text(encoding="utf-8"))
    earlier = entry(record, DEFAULT_MODEL)
    articles = {c["article"] for c in earlier["cells"]}
    relative = {a.name for a in GOLD.articles if "relative-date" in a.covers}
    assert record["prompt_version"] == "006.3" and relative and relative <= articles
    assert any(c["correct"] < c["runs"] for c in earlier["cells"]
               if c["article"] in relative and c["field"] == "date")              # the defect was there, measured
    scores = current_scores()
    assert scores, "no recorded score for the current prompt (see S003-8.1)"
    before = field_accuracy(earlier)
    for score in scores:
        dates = [c for c in score["cells"] if c["article"] in relative and c["field"] == "date"]
        assert dates and all(c["correct"] == c["runs"] for c in dates), [
            (c["article"], c["event"], c["got"]) for c in dates if c["correct"] < c["runs"]]
        assert score["figures"]["deaths"]["false_zero"] == 0
        after = field_accuracy(score, articles)
        assert {f: (before[f], after.get(f)) for f in before if after.get(f, 0) < before[f]} == {}


SPEC_010_SCORE = SCORES / "2026-12-05_prompt-010.2.json"         # prompt 010.2 on spec 010's 21 articles


def test_no_extra_event_reaches_the_map_unflagged():
    """S011-3.2: the shipped prompt's score records, per extra event, the runs it was current with high
    confidence: none. The extra events of the link-line articles are flagged link_line in every run. No field
    is less accurate than prompt 010.2's on spec 010's 21 articles."""
    record = json.loads(SPEC_010_SCORE.read_text(encoding="utf-8"))
    earlier = entry(record, DEFAULT_MODEL)
    articles = {c["article"] for c in earlier["cells"]}
    assert record["prompt_version"] == "010.2" and record["gold"]["articles"] == 21
    linked = {a.name for a in GOLD.articles if "link-lines" in a.covers}
    scores = current_scores()
    assert scores, "no recorded score for the current prompt (see S003-8.1)"
    before = field_accuracy(earlier)
    for score in scores:
        assert all("unflagged" in e and "checks" in e for e in score["extra"]), "a score from before spec 011"
        assert [e for e in score["extra"] if e["unflagged"]] == []
        assert all(e["checks"].get("link_line") == e["runs"] for e in score["extra"] if e["article"] in linked)
        after = field_accuracy(score, articles)
        assert {f: (before[f], after.get(f)) for f in before if after.get(f, 0) < before[f]} == {}
