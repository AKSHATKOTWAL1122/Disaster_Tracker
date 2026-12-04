"""Spec 003, R5 and R6.1–6.2: sanity checks, confidence and review status."""

from datetime import date

import pytest
from sqlalchemy import select

from conftest import ASSAM_EVENTS, ASSAM_HITS, ASSAM_TEXT, FakeExtractor, FakeSearch, make_event
from disaster_tracker.checks import check_events, confidence, needs_review, numbers_in
from disaster_tracker.models import Event, Report
from disaster_tracker.pipeline import ArticleMeta, ingest_article

TODAY = date(2025, 7, 4)


def checks(events, text=ASSAM_TEXT, reference=TODAY) -> list[set[tuple[str, str]]]:
    return [{(f.check, f.field) for f in flags} for flags in check_events(events, text, reference)]


@pytest.mark.parametrize(("text", "number"), [
    ("nearly 12,000 residents", 12000),
    ("1,20,000 people", 120000),             # Indian grouping
    ("over 1.2 lakh people", 120000),
    ("1.15 lakh", 115000),                    # not 114999.99999999999
    ("nearly two lakh people", 200000),
    ("3 crore", 30_000_000),
    ("1.5 million", 1_500_000),
    ("12 thousand", 12000),
    ("Forty-five houses", 45),
    ("eleven people", 11),
    ("two hundred and fifty families", 250),
    ("a dozen homes", 12),
    ("three lakh twenty thousand", 320000),
])
def test_numbers_are_found_in_digits_words_and_lakh(text, number):
    """S003-5.1: digits with Western or Indian grouping, words, and multipliers all count as stated numbers."""
    assert number in numbers_in(text)


def test_a_decimal_without_a_multiplier_is_not_a_count():
    """S003-5.1: 46.2°C is not the number 46 or 2, and '2 lakh' does not state 2."""
    assert numbers_in("Safdarjung recorded 46.2°C") == set()
    assert numbers_in("2 lakh people") == {200000}


def test_a_figure_not_in_the_article_is_flagged_and_a_stated_one_is_not():
    """S003-5.1: 6 and 12,000 are in the Assam text; 25 is not."""
    flagged = checks([make_event(deaths=6, displaced=12000), make_event(deaths=25, displaced=None)])
    assert flagged[0] == set()
    assert flagged[1] == {("not_in_text", "deaths")}


def test_every_zero_is_flagged():
    """S003-5.2: deaths = 0 is flagged so a person can confirm the article says none."""
    morigaon = ASSAM_EVENTS[1].model_copy(update={"deaths": 0})
    assert ("zero_figure", "deaths") in checks([morigaon])[0]
    assert ("not_in_text", "deaths") not in checks([morigaon])[0]


def test_a_total_of_other_events_is_flagged():
    """S003-5.3: 9 deaths next to 6 + 3 in the same article is a total counted twice."""
    text = "Floods have killed nine people: six in Lakhimpur and three in Dhemaji."
    events = [make_event(place="Upper Assam", deaths=9, displaced=None),
              make_event(place="Lakhimpur", deaths=6, displaced=None),
              make_event(place="Dhemaji", deaths=3, displaced=None)]
    flags = check_events(events, text, TODAY)
    assert [{f.check for f in fl} for fl in flags] == [{"total_of_others"}, set(), set()]
    assert "= 6 + 3" in flags[0][0].message and "Lakhimpur, Dhemaji" in flags[0][0].message


def test_a_figure_equal_to_one_other_event_is_not_a_total():
    """S003-5.3: the sum needs two or more other events; two places with 6 deaths each are not a total."""
    text = "Six died in Dhemaji and six in Lakhimpur."
    events = [make_event(place="Dhemaji", deaths=6, displaced=None), make_event(place="Lakhimpur", deaths=6,
                                                                                displaced=None)]
    assert checks(events, text) == [set(), set()]


@pytest.mark.parametrize(("event_date", "expected"), [
    ("2025-07-04", set()),
    ("2025-07", set()),
    ("2025-07-05", {("future_date", "date")}),
    ("2025-08", {("future_date", "date")}),
    ("2025-13-01", {("bad_date", "date")}),
    ("2025-02-30", {("bad_date", "date")}),
    ("July 2025", {("bad_date", "date")}),
])
def test_dates_after_publication_or_malformed_are_flagged(event_date, expected):
    """S003-5.4: a date after the reference date is future_date; a malformed or impossible one is bad_date."""
    assert checks([make_event(date=event_date)]) == [expected]


@pytest.mark.parametrize(("field", "value", "flagged"), [
    ("deaths", 99, False), ("deaths", 100, True),
    ("displaced", 99_999, False), ("displaced", 100_000, True),
    ("shelters_damaged", 9_999, False), ("shelters_damaged", 10_000, True),
])
def test_large_figures_are_flagged_for_review(field, value, flagged):
    """S003-5.5: deaths ≥ 100, displaced ≥ 100,000, shelters damaged ≥ 10,000."""
    text = f"Officials counted {value:,}."
    found = checks([make_event(**{"deaths": None, "displaced": None, field: value})], text)[0]
    assert (("large_figure", field) in found) is flagged


def test_confidence_comes_from_the_most_serious_flag():
    """S005-3.5: low beats medium beats high; a large figure alone keeps high confidence."""
    text = "Six died; 1,20,000 moved."
    [high, large, medium, low] = check_events([
        make_event(deaths=6, displaced=None),
        make_event(deaths=None, displaced=120000),
        make_event(deaths=0, displaced=None),
        make_event(deaths=0, displaced=12),
    ], text, TODAY)
    assert [confidence(f) for f in (high, large, medium, low)] == ["high", "high", "medium", "low"]


def test_review_is_needed_below_high_confidence_or_for_a_large_figure():
    """S003-6.2: pending when not high, or when a figure is large."""
    text = "Six died; 1,20,000 moved."
    [high, large, medium] = check_events([make_event(deaths=6, displaced=None),
                                          make_event(deaths=None, displaced=120000),
                                          make_event(deaths=0, displaced=None)], text, TODAY)
    assert [needs_review(f) for f in (high, large, medium)] == [False, True, True]


def test_checks_are_stored_on_the_report_and_never_change_a_value(sessions):
    """S003-5.6, S005-3.5, S003-6.2: flags, confidence and review status are saved; the figures stay as given."""
    doubtful = ASSAM_EVENTS[1].model_copy(update={"deaths": 0, "displaced": 85000})
    ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor([ASSAM_EVENTS[0], doubtful]),
                   search=FakeSearch(ASSAM_HITS), meta=ArticleMeta(published_on=date(2025, 7, 4)))
    with sessions() as s:
        dhemaji, morigaon = s.scalars(select(Report).order_by(Report.id)).all()
        events = s.scalars(select(Event).order_by(Event.id)).all()
    assert (dhemaji.confidence, dhemaji.flags, dhemaji.review_status) == ("high", [], None)
    assert (morigaon.deaths, morigaon.displaced) == (0, 85000)          # rule 4: flagged, not fixed
    assert {(f["check"], f["field"]) for f in morigaon.flags} == {("zero_figure", "deaths"),
                                                                    ("not_in_text", "displaced")}
    assert all(f["message"] for f in morigaon.flags)
    assert (morigaon.confidence, morigaon.review_status) == ("low", "pending")
    assert [e.confidence for e in events] == ["high", "low"]


def test_without_a_publication_date_the_day_saved_is_the_reference(sessions):
    """S003-5.4: with no published date, a date after the day the article was saved is in the future."""
    from datetime import UTC, datetime

    future = make_event(date="2025-07-10", deaths=6, displaced=12000)
    ingest_article(sessions, ASSAM_TEXT, extractor=FakeExtractor([future]), search=FakeSearch(ASSAM_HITS),
                   now=lambda: datetime(2025, 7, 4, 12, tzinfo=UTC))
    with sessions() as s:
        (report,) = s.scalars(select(Report)).all()
    assert [f["check"] for f in report.flags] == ["future_date"]


# ------------------------------------------------------------------ spec 006 ----

@pytest.mark.parametrize(("text", "number"), [
    ("25 हजार से अधिक लोग प्रभावित", 25000),
    ("करीब 1.5 लाख लोग राहत शिविरों में", 150000),
    ("डूबने से चार लोगों की मौत", 4),
    ("दो लाख पचास हज़ार लोग", 250000),          # Hindi words with Indian multipliers, nukta or not
    ("दोनों गांवों में", 2),                       # दो + नों
    ("तीनों गांवों में", 3),                       # तीन + ों
    ("१,५०० लोगों को निकाला गया", 1500),          # Devanagari digits
    ("सागर में तीन करोड़ का नुकसान", 30000000),
    ("সাগরদ্বীপে দুজনের মৃত্যু হয়েছে", 2),        # Bengali counting word জন + case ending
    ("আট হাজার মানুষকে সরানো হয়েছে", 8000),
    ("প্রায় ৪০ হাজার মানুষকে", 40000),            # Bengali digits with a multiplier
    ("১,২০০টি কাঁচা বাড়ি", 1200),
    ("ধেমাজি জিলাত তিনিজন লোকৰ মৃত্যু", 3),       # Assamese
    ("১২ হাজাৰ লোকে সাহায্য শিবিৰত", 12000),
    ("৫০০টা ঘৰ ক্ষতিগ্ৰস্ত", 500),
    ("שני מטיילים נהרגו", 2),                    # Hebrew
    ("ושלושה נעדרים", 3),                        # prefix ו "and"
    ("כ-3,000 תושבים פונו", 3000),
    ("שלושת אלפים תושבים", 3000),
])
def test_numbers_in_hindi_bengali_assamese_and_hebrew_are_found(text, number):
    """S006-6.3: other scripts' digits, and Hindi, Bengali, Assamese and Hebrew number words and multipliers."""
    assert number in numbers_in(text)


def test_a_figure_stated_in_hindi_is_not_flagged():
    """S006-6.3: the gold Hindi article's figures pass not_in_text; one that isn't stated is still flagged."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "evaluation" / "gold" / "hi-bihar-flood.txt").read_text("utf-8")
    events = [make_event(place="Kusheshwar Asthan", deaths=4, displaced=150000, date="2025-08-12"),
              make_event(place="Sitamarhi", deaths=7, displaced=12000, shelters_damaged=300, date="2025-08-12")]
    flags = check_events(events, text, date(2025, 8, 12))
    assert [f.check for f in flags[0] if f.check == "not_in_text"] == []       # 150,000 is also a large_figure
    assert [(f.check, f.field) for f in flags[1]] == [("not_in_text", "deaths")]


def test_english_number_parsing_is_unchanged_by_other_scripts():
    """S006-6.3: an English text gives the same numbers as before; accented letters don't break a number."""
    assert numbers_in("two hundred and fifty people near Négev, 1.2 lakh evacuated") == {250, 120000}
    assert numbers_in("Safdarjung recorded 46.2°C") == set()
