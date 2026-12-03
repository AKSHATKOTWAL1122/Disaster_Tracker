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
