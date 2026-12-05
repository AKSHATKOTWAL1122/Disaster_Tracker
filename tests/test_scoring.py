"""Spec 003, R3, R4.3 and R4.8: pairing, field scores, figure counts, consistency, checks against the gold set."""

from datetime import date
from pathlib import Path

import pytest

from conftest import ASSAM_EVENTS, ASSAM_TEXT, make_event
from disaster_tracker.gold import GoldArticle, GoldEvent
from disaster_tracker.scoring import (
    NOT_FOUND,
    contains,
    event_side,
    field_correct,
    name_key,
    pair,
    score_answer,
    summarize,
)

ASSAM_GOLD = GoldArticle(
    name="assam", text=ASSAM_TEXT, published=date(2025, 7, 4), source="synthetic", note=None, covers=(),
    labels_json="{}",
    events=(
        GoldEvent("Dhemaji", {"event_type": ("flood",), "district": ("Dhemaji",), "deaths": (6,),
                              "displaced": (12000,)}),
        GoldEvent("Morigaon", {"event_type": ("flood",), "place": ("Morigaon", None), "deaths": (None,),
                               "displaced": (8500,), "shelters_damaged": (None,)}),
        GoldEvent("Haflong", {"event_type": ("landslide",), "place": ("Haflong",), "date": ("2025-07-03",),
                              "deaths": (3,), "is_current_event": (True,)}),
    ),
)
DHEMAJI, MORIGAON, HAFLONG = ASSAM_EVENTS


def cell(score, event, field):
    return next(c for c in score.cells if c.event == event and c.field == field)


def test_name_keys_ignore_case_punctuation_and_spacing():
    """S003-3.1: Ze'elim = zeelim; dashes become spaces; containment is by whole words."""
    assert name_key("Kibbutz  Ze'elim") == "kibbutz zeelim"
    assert name_key("Kochi–Munnar Road (NH-85)") == "kochi munnar road nh 85"
    assert contains("upper assam", "assam") and not contains("assamese", "assam")


def test_events_pair_by_shared_names_whatever_their_order():
    """S003-3.1: extracted events are matched to gold events by place names, not by position."""
    score = score_answer(ASSAM_GOLD, [HAFLONG, DHEMAJI, MORIGAON])
    assert score.paired == 3 and score.missed == () and score.extra == ()
    assert cell(score, "Haflong", "deaths").got == 3


def test_search_names_and_contained_names_pair_events():
    """S003-3.1: a search name, or a longer name containing the gold name, is enough to pair."""
    renamed = MORIGAON.model_copy(update={"place": "Marigaon town", "district": None, "landmark": None,
                                          "search_names": ["Morigaon"]})
    assert score_answer(ASSAM_GOLD, [renamed]).paired == 1


def test_the_same_hazard_wins_when_two_events_share_a_place():
    """S003-3.1: a flood and a landslide at Haflong pair with the gold landslide by hazard first."""
    flood_at_haflong = HAFLONG.model_copy(update={"event_type": "flood", "deaths": 9})
    pairs = pair([event_side(HAFLONG)], [event_side(flood_at_haflong), event_side(HAFLONG)])
    assert pairs == [(0, 1)]


def test_each_event_is_paired_at_most_once():
    """S003-3.1: two extracted Dhemaji events can't both be the gold Dhemaji event; one is extra."""
    score = score_answer(ASSAM_GOLD, [DHEMAJI, DHEMAJI.model_copy(update={"deaths": 60})])
    assert score.paired == 1 and score.extra == ("Dhemaji",)
    assert cell(score, "Dhemaji", "deaths").got == 6


@pytest.mark.parametrize(("field", "accepted", "got", "correct"), [
    ("place", ("Dhemaji",), "Dhemaji district", True),       # the answer contains the gold name
    ("place", ("Dima Hasao",), "Hasao", False),                # not the other way round
    ("place", ("Ze'elim",), "zeelim", True),
    ("place", ("Morigaon", None), None, True),
    ("place", ("Morigaon",), None, False),
    ("date", ("2025-07-03",), " 2025-07-03 ", True),
    ("country_code", ("in",), "IN", True),
    ("deaths", (None,), 0, False),                             # null only matches null
    ("deaths", (0,), None, False),
    ("deaths", (6,), 6, True),
    ("is_current_event", (True,), 1, False),                   # True is not 1
])
def test_a_field_is_correct_when_it_matches_an_accepted_value(field, accepted, got, correct):
    """S003-3.2: names as in 3.1, other text exactly after case and spacing, figures exactly; null only null."""
    assert field_correct(field, accepted, got) is correct


def test_field_accuracy_counts_every_field_of_a_missed_event_as_wrong():
    """S003-3.3: missing Haflong (5 labelled fields) costs 5 of 14; an extra event lowers precision only."""
    extra = make_event(place="Guwahati", district="Kamrup", deaths=None, displaced=None)
    score = score_answer(ASSAM_GOLD, [DHEMAJI, MORIGAON, extra])
    summary = summarize({"assam": [score]}, runs=1)
    assert summary.accuracy["field_accuracy"] == round(9 / 14, 4)
    assert summary.accuracy["event_recall"] == round(2 / 3, 4)
    assert summary.accuracy["event_precision"] == round(2 / 3, 4)
    assert summary.fields["deaths"] == {"correct": 2, "scored": 2, "accuracy": 1.0}   # over paired events only


def test_figures_are_counted_as_correct_wrong_missed_invented_and_false_zero():
    """S003-3.4: Morigaon 0 is a false zero; Dhemaji deaths None is missed; 7 is a wrong number."""
    answer = [DHEMAJI.model_copy(update={"deaths": None, "displaced": 7}),
              MORIGAON.model_copy(update={"deaths": 0, "shelters_damaged": 40}), HAFLONG]
    figures = summarize({"assam": [score_answer(ASSAM_GOLD, answer)]}, runs=1).figures
    assert figures["deaths"] == {"correct": 1, "wrong_number": 0, "missed": 1, "invented": 1, "false_zero": 1}
    assert figures["displaced"] == {"correct": 1, "wrong_number": 1, "missed": 0, "invented": 0, "false_zero": 0}
    assert figures["shelters_damaged"] == {"correct": 0, "wrong_number": 0, "missed": 0, "invented": 1,
                                           "false_zero": 0}


def test_wrong_fields_missed_and_extra_events_are_listed():
    """S003-3.5: each wrong field with its accepted values and what was given; missed and extra events by name."""
    extra = make_event(place="Guwahati", district="Kamrup", deaths=None, displaced=None)
    answers = [score_answer(ASSAM_GOLD, [DHEMAJI, MORIGAON.model_copy(update={"deaths": 0}), extra], run=r)
               for r in range(2)]
    summary = summarize({"assam": answers}, runs=2)
    assert summary.wrong == [{"article": "assam", "event": "Morigaon", "field": "deaths", "accepted": [None],
                              "given": [{"value": 0, "runs": 2}], "wrong_runs": 2, "runs": 2}]
    assert summary.missed == [{"article": "assam", "event": "Haflong", "runs": 2}]
    # Since spec 011 an extra entry also says in how many runs it was current with high confidence.
    assert summary.extra == [{"article": "assam", "event": "Guwahati", "runs": 2, "unflagged": 2, "checks": {}}]


def test_consistency_counts_identical_answers_and_agreeing_cells():
    """S003-4.3: one article answered the same twice, one not; a missed event is one value of its cells."""
    other = GoldArticle(name="other", text="Six died in Dhemaji.", published=None, source=None, note=None,
                        covers=(), labels_json="{}",
                        events=(GoldEvent("Dhemaji", {"event_type": ("flood",), "place": ("Dhemaji",),
                                                      "deaths": (6,)}),))
    scores = {
        "assam": [score_answer(ASSAM_GOLD, [DHEMAJI, MORIGAON, HAFLONG], r) for r in range(2)],
        "other": [score_answer(other, [DHEMAJI], 0), score_answer(other, [], 1)],
    }
    c = summarize(scores, runs=2).consistency
    assert (c["identical_articles"], c["articles"]) == (1, 2)
    assert (c["cells_agreeing"], c["cells"]) == (14, 17)      # the 3 'other' cells: found once, missed once
    assert summarize(scores, runs=1).consistency is None


def test_consistency_compares_values_not_correctness():
    """S003-4.3: two different wrong answers disagree, even though both are wrong."""
    a = score_answer(ASSAM_GOLD, [DHEMAJI.model_copy(update={"deaths": 7}), MORIGAON, HAFLONG], 0)
    b = score_answer(ASSAM_GOLD, [DHEMAJI.model_copy(update={"deaths": 8}), MORIGAON, HAFLONG], 1)
    c = summarize({"assam": [a, b]}, runs=2).consistency
    assert c["cells_agreeing"] == c["cells"] - 1 and c["per_field"]["deaths"] == round(2 / 3, 4)


def test_checks_are_scored_against_the_gold_set():
    """S003-4.8: a wrong figure that a check flags is counted, and accuracy is given per confidence level."""
    answer = [DHEMAJI, MORIGAON.model_copy(update={"deaths": 0}), HAFLONG.model_copy(update={"deaths": 30})]
    checks = summarize({"assam": [score_answer(ASSAM_GOLD, answer)]}, runs=1).checks
    assert (checks["wrong_figures"], checks["wrong_figures_flagged"]) == (2, 2)   # zero_figure, not_in_text
    assert (checks["right_figures"], checks["right_figures_flagged"]) == (4, 0)
    assert checks["by_confidence"]["high"] == {"figures": 2, "correct": 2, "accuracy": 1.0}
    assert checks["by_confidence"]["medium"]["accuracy"] == round(2 / 3, 4)   # Morigaon: 0 wrong, 2 right
    assert checks["by_confidence"]["low"]["accuracy"] == 0.0


def test_scoring_the_shipped_assam_labels_with_a_correct_answer_is_perfect():
    """S003-3.3: the conftest's correct Assam extraction scores 100% against the shipped labels."""
    from disaster_tracker.gold import load_gold

    gold = load_gold(Path(__file__).resolve().parents[1] / "evaluation" / "gold")
    assam = next(a for a in gold.articles if a.name == "assam-floods")
    score = score_answer(assam, ASSAM_EVENTS)
    assert all(c.correct for c in score.cells), [c for c in score.cells if not c.correct]
    assert NOT_FOUND not in [c.got for c in score.cells]
