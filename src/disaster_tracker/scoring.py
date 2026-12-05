"""Scoring extracted events against a gold article, and summarising many runs (spec 003, R3, R4; design §8–9).

    name_key / contains     how place names are compared (in names.py since spec 011)
    pair(left, right)       which events describe the same thing, by shared names
    score_answer(gold, events, run)    one answer -> its cells (gold event x field), missed and extra events
    summarize(scores, runs)            all answers of one model -> the metrics in the score file

Pure functions: no database, no LLM. `dtrack reextract` reuses `pair` to show what changed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

from disaster_tracker.checks import FIGURES, SEVERITY, check_events, confidence, label
from disaster_tracker.names import contains, name_key  # moved there in spec 011; still importable here

if TYPE_CHECKING:
    from disaster_tracker.gold import GoldArticle, GoldEvent

TEXT_FIELDS = ("landmark", "place", "district", "state")          # place names: compared by name_key
EXACT_FIELDS = ("event_type", "country_code", "date")             # compared after trim + case-fold
SCORED_FIELDS = ("event_type", "landmark", "place", "district", "state", "country_code", "date",
                 "deaths", "displaced", "shelters_damaged", "is_current_event")
NOT_FOUND = "(not found)"                 # the value of a cell whose gold event wasn't found


def value_key(field_name: str, value: Any) -> Any:
    """A value as it is compared: names by key, codes and dates case-folded, the rest unchanged."""
    if value is None or value == "":
        return None
    if field_name in TEXT_FIELDS:
        return name_key(value)
    if field_name in EXACT_FIELDS:
        return str(value).strip().casefold()
    return value


# ------------------------------------------------------------------------- pairing ----

@dataclass(frozen=True)
class Side:
    """What pairing looks at: the hazard(s) and the location names of one event."""

    hazards: frozenset[str]
    names: frozenset[str]


def _names(values_by_field: dict[str, Iterable[str | None]]) -> frozenset[str]:
    """Landmark, place, district (and search names); else the state; else the country code (S003-3.1)."""
    for group in (("landmark", "place", "district", "search_names"), ("state",), ("country_code",)):
        keys = {name_key(v) for f in group for v in values_by_field.get(f, ()) if v}
        keys.discard("")
        if keys:
            return frozenset(keys)
    return frozenset()


def event_side(e: Any) -> Side:
    """An extracted event (a DisasterEvent, or anything with the same attributes)."""
    values = {f: [getattr(e, f, None)] for f in ("landmark", "place", "district", "state", "country_code")}
    values["search_names"] = list(getattr(e, "search_names", None) or [])
    return Side(frozenset({e.event_type}), _names(values))


def gold_side(g: GoldEvent) -> Side:
    values = {f: list(g.expected.get(f, ())) for f in ("landmark", "place", "district", "state", "country_code")}
    return Side(frozenset(v for v in g.expected.get("event_type", ()) if v), _names(values))


def pair(left: Sequence[Side], right: Sequence[Side]) -> list[tuple[int, int]]:
    """Pairs (i, j) that share a location name. Same hazard first, then more shared names (S003-3.1).

    Greedy: each event is used at most once. A name matches one that contains it as whole words.
    """
    candidates = []
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            shared = sum(1 for x in a.names if any(contains(x, y) or contains(y, x) for y in b.names))
            if shared:
                candidates.append((not (a.hazards & b.hazards), -shared, i, j))
    used_left: set[int] = set()
    used_right: set[int] = set()
    pairs = []
    for _, _, i, j in sorted(candidates):
        if i not in used_left and j not in used_right:
            used_left.add(i)
            used_right.add(j)
            pairs.append((i, j))
    return sorted(pairs)


# ------------------------------------------------------------------- one field ----

def field_correct(field_name: str, accepted: Sequence[Any], got: Any) -> bool:
    """S003-3.2: does `got` match one of the accepted values? `None` matches only `None`."""
    got = None if got == "" else got
    for a in accepted:
        if a is None or got is None:
            if a is None and got is None:
                return True
        elif field_name in TEXT_FIELDS:
            key, want = name_key(got), name_key(a)
            if key == want or contains(key, want):        # "Dhemaji district" is right for "Dhemaji"
                return True
        elif field_name in EXACT_FIELDS:
            if value_key(field_name, got) == value_key(field_name, a):
                return True
        elif type(a) is type(got) and a == got:           # True is not 1
            return True
    return False


def figure_outcome(accepted: Sequence[Any], got: Any, correct: bool) -> str:
    """S003-3.4: correct / missed / invented / wrong_number for one figure."""
    if correct:
        return "correct"
    if got is None:
        return "missed"
    if all(a is None for a in accepted):
        return "invented"
    return "wrong_number"


# ------------------------------------------------------------------ one answer ----

@dataclass(frozen=True)
class Cell:
    """One labelled field of one gold event, in one answer."""

    article: str
    event: str                     # the gold event's label
    field: str
    accepted: tuple[Any, ...]
    got: Any                       # NOT_FOUND if the gold event wasn't paired
    correct: bool
    flagged: bool = False          # a check lowering confidence flagged this field (S003-4.8)
    confidence: str | None = None  # the paired event's confidence

    @property
    def found(self) -> bool:
        return self.got is not NOT_FOUND and self.got != NOT_FOUND


@dataclass(frozen=True)
class AnswerScore:
    article: str
    run: int
    cells: tuple[Cell, ...]
    gold_events: int
    extracted: int
    paired: int
    missed: tuple[str, ...]          # gold event labels not found
    extra: tuple[str, ...]           # extracted events with no gold partner
    canonical: tuple                 # the answer's scored fields, for "identical answers" (S003-4.3)
    # Of the extra events, those current with high confidence: on the map with no flag (S011-3.2).
    extra_unflagged: tuple[str, ...] = ()
    extra_checks: tuple[tuple[str, ...], ...] = ()      # the checks that flagged each extra event (S011-3.2)


def canonical(events: Sequence[Any]) -> tuple:
    rows = [tuple(value_key(f, getattr(e, f, None)) for f in SCORED_FIELDS) for e in events]
    return tuple(sorted(rows, key=repr))


def score_answer(gold: GoldArticle, events: Sequence[Any], run: int = 0,
                 reference: date | None = None) -> AnswerScore:
    """Score one answer against one gold article (S003-3.1–3.5), with the checks run on it (S003-4.8)."""
    pairs = dict(pair([gold_side(g) for g in gold.events], [event_side(e) for e in events]))
    flags = check_events(events, gold.text, reference or gold.published or date.today())
    cells = []
    for gi, g in enumerate(gold.events):
        ei = pairs.get(gi)
        for f, accepted in g.expected.items():
            if ei is None:
                cells.append(Cell(gold.name, g.label, f, accepted, NOT_FOUND, False))
                continue
            got = getattr(events[ei], f, None)
            flagged = any(fl.field == f and SEVERITY[fl.check] is not None for fl in flags[ei])
            cells.append(Cell(gold.name, g.label, f, accepted, got, field_correct(f, accepted, got),
                              flagged, confidence(flags[ei])))
    paired_extracted = set(pairs.values())
    return AnswerScore(
        article=gold.name, run=run, cells=tuple(cells), gold_events=len(gold.events), extracted=len(events),
        paired=len(pairs),
        missed=tuple(g.label for gi, g in enumerate(gold.events) if gi not in pairs),
        extra=tuple(label(e) for ei, e in enumerate(events) if ei not in paired_extracted),
        canonical=canonical(events),
        extra_unflagged=tuple(label(e) for ei, e in enumerate(events) if ei not in paired_extracted
                              and getattr(e, "is_current_event", False) and confidence(flags[ei]) == "high"),
        extra_checks=tuple(tuple(sorted({f.check for f in flags[ei]})) for ei in range(len(events))
                           if ei not in paired_extracted),
    )


# -------------------------------------------------------------- one model, N runs ----

def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _mean(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(sum(present) / len(present), 4) if present else None


def _jsonable(value: Any) -> Any:
    return NOT_FOUND if value is NOT_FOUND else value


@dataclass
class Summary:
    accuracy: dict[str, Any] = field(default_factory=dict)
    fields: dict[str, Any] = field(default_factory=dict)
    figures: dict[str, Any] = field(default_factory=dict)
    consistency: dict[str, Any] | None = None
    checks: dict[str, Any] = field(default_factory=dict)
    wrong: list[dict[str, Any]] = field(default_factory=list)
    missed: list[dict[str, Any]] = field(default_factory=list)
    extra: list[dict[str, Any]] = field(default_factory=list)
    cells: list[dict[str, Any]] = field(default_factory=list)


def summarize(scores: dict[str, list[AnswerScore]], runs: int) -> Summary:
    """All answers of one model: {article name: [score of run 0, run 1, ...]} -> the metrics (S003-3.3–4.3, 4.8)."""
    s = Summary()
    every = [a for answers in scores.values() for a in answers]

    # Headline numbers, per run, then their mean (S003-3.3).
    per_run = []
    for r in range(runs):
        answers = [a[r] for a in scores.values() if len(a) > r]
        cells = [c for a in answers for c in a.cells]
        per_run.append({
            "field_accuracy": _ratio(sum(c.correct for c in cells), len(cells)),
            "event_recall": _ratio(sum(a.paired for a in answers), sum(a.gold_events for a in answers)),
            "event_precision": _ratio(sum(a.paired for a in answers), sum(a.extracted for a in answers)),
        })
    s.accuracy = {k: _mean([p[k] for p in per_run]) for k in ("field_accuracy", "event_recall", "event_precision")}
    s.accuracy["per_run"] = per_run

    # Per field, over paired events only, all runs together.
    found_cells = [c for a in every for c in a.cells if c.found]
    for f in SCORED_FIELDS:
        cells = [c for c in found_cells if c.field == f]
        if cells:
            s.fields[f] = {"correct": sum(c.correct for c in cells), "scored": len(cells),
                           "accuracy": _ratio(sum(c.correct for c in cells), len(cells))}

    # Figures: correct, wrong number, missed, invented, false zeros (S003-3.4).
    for f in FIGURES:
        counts = Counter({"correct": 0, "wrong_number": 0, "missed": 0, "invented": 0, "false_zero": 0})
        for c in found_cells:
            if c.field == f:
                outcome = figure_outcome(c.accepted, c.got, c.correct)
                counts[outcome] += 1
                if outcome == "invented" and c.got == 0:
                    counts["false_zero"] += 1
        s.figures[f] = dict(counts)

    # Consistency (S003-4.3).
    by_cell: dict[tuple[str, str, str], list[Cell]] = defaultdict(list)
    for a in every:
        for c in a.cells:
            by_cell[(c.article, c.event, c.field)].append(c)
    if runs >= 2:
        complete = [answers for answers in scores.values() if len(answers) >= 2]
        identical = sum(1 for answers in complete if len({a.canonical for a in answers}) == 1)
        agreeing = sum(1 for cells in by_cell.values()
                       if len({repr(value_key(c.field, c.got)) if c.found else NOT_FOUND for c in cells}) == 1)
        per_field = {}
        for f in SCORED_FIELDS:
            group = [cells for key, cells in by_cell.items() if key[2] == f]
            if group:
                same = sum(1 for cells in group
                           if len({repr(value_key(f, c.got)) if c.found else NOT_FOUND for c in cells}) == 1)
                per_field[f] = _ratio(same, len(group))
        s.consistency = {"identical_articles": identical, "articles": len(complete),
                         "identical_share": _ratio(identical, len(complete)),
                         "cells_agreeing": agreeing, "cells": len(by_cell),
                         "cell_agreement": _ratio(agreeing, len(by_cell)), "per_field": per_field}

    # Do the checks catch the wrong figures? Is high confidence more accurate? (S003-4.8)
    figure_cells = [c for c in found_cells if c.field in FIGURES]
    wrong = [c for c in figure_cells if not c.correct]
    right = [c for c in figure_cells if c.correct]
    by_level = {}
    for level in ("high", "medium", "low"):
        group = [c for c in figure_cells if c.confidence == level]
        by_level[level] = {"figures": len(group), "correct": sum(c.correct for c in group),
                           "accuracy": _ratio(sum(c.correct for c in group), len(group))}
    s.checks = {"wrong_figures": len(wrong), "wrong_figures_flagged": sum(c.flagged for c in wrong),
                "right_figures": len(right), "right_figures_flagged": sum(c.flagged for c in right),
                "by_confidence": by_level}

    # What went wrong, cell by cell (S003-3.5), and every cell for --compare (S003-4.4).
    for (article, event, f), cells in by_cell.items():
        given = [_jsonable(c.got) for c in cells]
        s.cells.append({"article": article, "event": event, "field": f, "accepted": list(cells[0].accepted),
                        "got": given, "correct": sum(c.correct for c in cells), "runs": len(cells)})
        # A gold event that wasn't found is listed under `missed`, not field by field.
        wrong_found = [c for c in cells if c.found and not c.correct]
        bad = Counter(repr(c.got) for c in wrong_found)
        if bad:
            values = {repr(c.got): c.got for c in wrong_found}
            s.wrong.append({"article": article, "event": event, "field": f, "accepted": list(cells[0].accepted),
                            "given": [{"value": values[k], "runs": n} for k, n in bad.most_common()],
                            "wrong_runs": sum(bad.values()), "runs": len(cells)})
    for kind, attr in (("missed", "missed"), ("extra", "extra")):
        counter = Counter((a.article, name) for a in every for name in getattr(a, attr))
        getattr(s, kind).extend({"article": art, "event": name, "runs": n}
                                for (art, name), n in sorted(counter.items()))
    unflagged = Counter((a.article, name) for a in every for name in a.extra_unflagged)
    checks: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for a in every:
        for name, names in zip(a.extra, a.extra_checks, strict=False):
            checks[(a.article, name)].update(names)
    for entry in s.extra:                                                              # S011-3.2
        key = (entry["article"], entry["event"])
        entry["unflagged"] = unflagged[key]
        entry["checks"] = dict(sorted(checks[key].items()))
    return s
