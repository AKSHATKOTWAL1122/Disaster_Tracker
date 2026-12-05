"""`dtrack eval`: accuracy and run-to-run consistency per model, recorded (spec 003, R4; design §10).

    plan(...)            how many answers are already in llm_calls and how many must be requested
    collect(...)         N answers per gold article for one model: stored ones first, then new requests
    score_model(...)     score every answer and summarise -> one model's entry in the score file
    score_file(...)      the whole record; write_score_file(); load_score_file()
    report(...) / compare(...)   what the CLI prints

Only `llm_calls` is written (by LoggedExtractor). Articles, reports, events and locations are
never touched (S003-4.7).
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import fingerprint
from disaster_tracker.extract import PROMPT_VERSION, ExtractionError, prompt_fingerprint
from disaster_tracker.gold import GoldSet
from disaster_tracker.llm_calls import INVALID, OK, LoggedExtractor, same_date
from disaster_tracker.models import LLMCall, utcnow
from disaster_tracker.schema import DisasterEvent
from disaster_tracker.scoring import AnswerScore, score_answer, summarize

SCORE_FORMAT = 1
DEFAULT_RUNS = 3
DEFAULT_SCORES_DIR = Path("evaluation") / "scores"
HEADLINE = ("field_accuracy", "event_recall", "event_precision")


@dataclass(frozen=True)
class Answer:
    """One logged answer to one gold article."""

    llm_call_id: int
    status: str                       # ok / invalid
    events: list[DisasterEvent]       # [] for an invalid answer (S003-4.2)
    served_model: str | None
    model_version: str | None
    input_tokens: int | None
    output_tokens: int | None


def logged_answers(sessions: sessionmaker[Session], text: str, model: str, limit: int,
                   published_on: date | None = None) -> list[Answer]:
    """Up to `limit` answers already in the log for this text, publication date, model asked for and prompt:
    oldest first (S003-4.2, S010-1.3)."""
    with sessions() as session:
        rows = session.scalars(
            select(LLMCall)
            .where(LLMCall.article_fingerprint == fingerprint(text), same_date(published_on),
                   LLMCall.requested_model == model,
                   LLMCall.prompt_version == PROMPT_VERSION, LLMCall.status.in_((OK, INVALID)))
            .order_by(LLMCall.id)
            .limit(limit)
        ).all()
    return [Answer(r.id, r.status, [DisasterEvent.model_validate(e) for e in r.events or []] if r.status == OK else [],
                   r.served_model, r.model_version, r.input_tokens, r.output_tokens) for r in rows]


def plan(sessions: sessionmaker[Session], gold: GoldSet, models: list[str], runs: int) -> dict[str, int]:
    """{model: answers still to request}. Nothing is sent."""
    return {m: sum(runs - len(logged_answers(sessions, a.text, m, runs, a.published)) for a in gold.articles)
            for m in models}


@dataclass
class Collected:
    model: str
    answers: dict[str, list[Answer]]          # gold article name -> N answers
    reused: int
    requested: int                            # llm_calls rows written, retries included
    warnings: list[str]


def collect(sessions: sessionmaker[Session], gold: GoldSet, model: str, runs: int,
            extractor: LoggedExtractor | None) -> Collected:
    """N answers per article. Stored first (S003-4.2); the rest requested, each logged and retried.

    An invalid answer (ExtractionError) is an answer. Any other failure is raised: the caller stops
    and writes no score file (S003-4.5). Answers received until then stay in the log.
    """
    answers: dict[str, list[Answer]] = {}
    reused = 0
    warnings: list[str] = []
    for article in gold.articles:
        stored = logged_answers(sessions, article.text, model, runs, article.published)
        reused += len(stored)
        for _ in range(runs - len(stored)):
            if extractor is None:
                raise RuntimeError(f"{model}: answers are missing and no extractor was given")
            try:
                result = extractor.request(article.text, article.published)     # the date goes too (S010-1.1)
                warnings.extend(w for w in result.warnings if w not in warnings)
            except ExtractionError:
                pass                       # its `invalid` row is the answer
        answers[article.name] = logged_answers(sessions, article.text, model, runs, article.published)
    if extractor is not None:
        warnings.extend(w for w in extractor.take_warnings() if w not in warnings)
    return Collected(model, answers, reused, extractor.requests_made if extractor else 0, warnings)


def score_model(gold: GoldSet, collected: Collected, runs: int) -> dict[str, Any]:
    """One model's entry in the score file (S003-4.4)."""
    scores: dict[str, list[AnswerScore]] = {
        a.name: [score_answer(a, answer.events, run) for run, answer in enumerate(collected.answers[a.name])]
        for a in gold.articles
    }
    summary = summarize(scores, runs)
    every = [answer for answers in collected.answers.values() for answer in answers]
    return {
        "requested_model": collected.model,
        "served_models": dict(Counter(a.served_model or "unknown" for a in every)),
        "model_versions": dict(Counter(a.model_version or "unknown" for a in every)),
        "requests": {
            "made": collected.requested, "reused": collected.reused,
            "invalid_answers": sum(a.status == INVALID for a in every),
            "input_tokens": sum(a.input_tokens or 0 for a in every),
            "output_tokens": sum(a.output_tokens or 0 for a in every),
        },
        "accuracy": summary.accuracy,
        "fields": summary.fields,
        "figures": summary.figures,
        "consistency": summary.consistency,
        "checks": summary.checks,
        "wrong": summary.wrong,
        "missed": summary.missed,
        "extra": summary.extra,
        "cells": summary.cells,
        "warnings": collected.warnings,
    }


def score_file(gold: GoldSet, runs: int, models: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    return {
        "format": SCORE_FORMAT,
        "created_at": (now or utcnow()).isoformat(timespec="seconds"),
        "prompt_version": PROMPT_VERSION,
        "prompt_fingerprint": prompt_fingerprint(),
        "gold": {"path": str(gold.path), "fingerprint": gold.fingerprint, "articles": len(gold.articles),
                 "events": gold.events},
        "runs": runs,
        "models": models,
    }


def default_out_path(folder: Path, today: date) -> Path:
    """evaluation/scores/DATE_prompt-VERSION.json, then -2, -3, … if taken (S003-4.4)."""
    stem = f"{today.isoformat()}_prompt-{PROMPT_VERSION}"
    path, n = folder / f"{stem}.json", 2
    while path.exists():
        path, n = folder / f"{stem}-{n}.json", n + 1
    return path


def write_score_file(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def load_score_file(path: Path) -> dict[str, Any]:
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("format") != SCORE_FORMAT or "models" not in record:
        raise ValueError(f"{path} is not a score file written by dtrack eval")
    return record


# ------------------------------------------------------------------------- printing ----

def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _show(value: Any) -> str:
    return "null" if value is None else str(value)


def _accepted(values: list[Any]) -> str:
    return " or ".join(_show(v) for v in values)


def report(record: dict[str, Any]) -> list[str]:
    """The printed summary of a score file (S003-4.1)."""
    gold = record["gold"]
    lines = [f"Prompt {record['prompt_version']} ({record['prompt_fingerprint']}) · gold set {gold['path']}: "
             f"{gold['articles']} articles, {gold['events']} events (fingerprint {gold['fingerprint']}) · "
             f"{record['runs']} run(s) per article"]
    for m in record["models"]:
        acc, req = m["accuracy"], m["requests"]
        served = ", ".join(f"{name} ×{n}" for name, n in m["served_models"].items())
        versions = ", ".join(f"{v} ×{n}" for v, n in m["model_versions"].items())
        lines += ["", f"{m['requested_model']}: answered by {served}; versions {versions}",
                  f"  field accuracy {_pct(acc['field_accuracy'])} · events found {_pct(acc['event_recall'])} · "
                  f"extracted events that match a gold event {_pct(acc['event_precision'])}"]
        if (c := m["consistency"]) is not None:
            lines.append(f"  consistency: {c['identical_articles']}/{c['articles']} articles identical in every run · "
                         f"{_pct(c['cell_agreement'])} of cells agree")
        lines.append(f"  requests: {req['made']} made, {req['reused']} answers reused, "
                     f"{req['invalid_answers']} invalid · {req['input_tokens']:,} in / "
                     f"{req['output_tokens']:,} out tokens")
        lines.append(f"  {'figure':18}{'correct':>9}{'wrong':>7}{'missed':>8}{'invented':>10}{'false zeros':>13}")
        for f, n in m["figures"].items():
            lines.append(f"  {f:18}{n['correct']:>9}{n['wrong_number']:>7}{n['missed']:>8}{n['invented']:>10}"
                         f"{n['false_zero']:>13}")
        lines.append("  fields: " + " · ".join(f"{f} {_pct(v['accuracy'])}" for f, v in m["fields"].items()))
        ch = m["checks"]
        lines.append(f"  checks: flagged {ch['wrong_figures_flagged']} of {ch['wrong_figures']} wrong figures, "
                     f"{ch['right_figures_flagged']} of {ch['right_figures']} right ones · figure accuracy by "
                     "confidence: " + " · ".join(f"{level} {_pct(v['accuracy'])} ({v['figures']})"
                                                  for level, v in ch["by_confidence"].items()))
        for w in m["wrong"]:
            given = ", ".join(f"{_show(g['value'])} ×{g['runs']}" for g in w["given"])
            lines.append(f"  wrong: {w['article']} / {w['event']} / {w['field']}: expected {_accepted(w['accepted'])}, "
                         f"got {given} ({w['wrong_runs']} of {w['runs']} runs)")
        for kind, label in (("missed", "not found"), ("extra", "extra event")):
            for e in m[kind]:
                # Score files from before spec 011 don't say how many runs were unflagged (S011-3.2).
                unflagged = f"; current and unflagged in {e['unflagged']}" if "unflagged" in e else ""
                if e.get("checks"):
                    unflagged += "; flagged " + ", ".join(f"{c} ×{n}" for c, n in e["checks"].items())
                lines.append(f"  {label}: {e['article']} / {e['event']} ({e['runs']} of {record['runs']} runs"
                             f"{unflagged})")
        for warning in m.get("warnings", []):
            lines.append(f"  warning: {warning}")
    return lines


def _majority_right(cell: dict[str, Any]) -> bool:
    return cell["correct"] * 2 > cell["runs"]


def compare(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Old → new for each model in both files, and the cells that changed side (S003-4.6)."""
    lines = [f"Compared with prompt {old['prompt_version']} ({old['created_at']}):"]
    if old["gold"]["fingerprint"] != new["gold"]["fingerprint"]:
        lines.append("  NOT COMPARABLE: the two score files used different gold sets "
                     f"({old['gold']['fingerprint']} vs {new['gold']['fingerprint']}).")
    old_models = {m["requested_model"]: m for m in old["models"]}
    for m in new["models"]:
        before = old_models.get(m["requested_model"])
        if before is None:
            lines.append(f"  {m['requested_model']}: not in the old file")
            continue
        changes = [f"{k} {_pct(before['accuracy'][k])} → {_pct(m['accuracy'][k])}" for k in HEADLINE]
        zeros = lambda x: sum(f["false_zero"] for f in x["figures"].values())  # noqa: E731
        changes.append(f"false zeros {zeros(before)} → {zeros(m)}")
        if before["consistency"] and m["consistency"]:
            changes.append(f"cell agreement {_pct(before['consistency']['cell_agreement'])} → "
                           f"{_pct(m['consistency']['cell_agreement'])}")
        lines.append(f"  {m['requested_model']}: " + " · ".join(changes))
        old_cells = {(c["article"], c["event"], c["field"]): c for c in before["cells"]}
        for c in m["cells"]:
            was = old_cells.get((c["article"], c["event"], c["field"]))
            if was is None or _majority_right(was) == _majority_right(c):
                continue
            direction = "now right" if _majority_right(c) else "now WRONG"
            lines.append(f"    {direction}: {c['article']} / {c['event']} / {c['field']} "
                         f"(expected {_accepted(c['accepted'])}; was {', '.join(map(_show, was['got']))}; "
                         f"now {', '.join(map(_show, c['got']))})")
    return lines


def run_eval(sessions: sessionmaker[Session], gold: GoldSet, models: list[str], runs: int,
             make_extractor: Callable[[str], LoggedExtractor], missing: dict[str, int]) -> dict[str, Any]:
    """Collect and score every model. Raises on a failed request (S003-4.5); nothing is written then."""
    entries = []
    for model in models:
        extractor = make_extractor(model) if missing[model] else None
        entries.append(score_model(gold, collect(sessions, gold, model, runs, extractor), runs))
    return score_file(gold, runs, entries)
