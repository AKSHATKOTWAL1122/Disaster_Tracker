"""Spec 010: event dates from the publication date. The request, the stored answers, the callers, the
old-date check and feed dates."""

import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from conftest import ASSAM_EVENTS, ASSAM_HITS, ASSAM_TEXT, FakeExtractor, FakeSearch, make_event
from disaster_tracker import extract
from disaster_tracker.checks import MAX_CURRENT_AGE, check_events, confidence, needs_review
from disaster_tracker.cli import main
from disaster_tracker.extract import GeminiExtractor, prompt_fingerprint, request_text
from disaster_tracker.feeds import entry_date
from disaster_tracker.gold import load_gold
from disaster_tracker.llm_calls import LoggedExtractor
from disaster_tracker.models import Article, LLMCall
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.reextract import outdated, reextract_article
from disaster_tracker.schema import EventList

GOLD = Path(__file__).resolve().parents[1] / "evaluation" / "gold"
FRIDAY = date(2026, 12, 4)


class FakeRunnable:
    def __init__(self):
        self.received: list = []

    def invoke(self, messages):
        self.received.append(messages)
        return {"raw": SimpleNamespace(response_metadata={}), "parsed": EventList(events=[]), "parsing_error": None}


def logged(sessions, events=ASSAM_EVENTS):
    inner = FakeExtractor(events)
    return LoggedExtractor(inner, sessions, requested_model="m", sleep=lambda _s: None), inner


def calls(sessions) -> list[LLMCall]:
    with sessions() as s:
        return list(s.scalars(select(LLMCall).order_by(LLMCall.id)))


# ------------------------------------------------------------------ the request ----

def test_the_date_line_goes_before_the_unchanged_text():
    """S010-1.1: 'Published: <weekday>, <YYYY-MM-DD>', a blank line, the text; the weekday in English."""
    assert request_text("Floods in Dhemaji.", FRIDAY) == "Published: Friday, 2026-12-04\n\nFloods in Dhemaji."
    assert request_text("x", date(2027, 1, 2)).startswith("Published: Saturday, 2027-01-02\n\n")
    assert request_text("x", date(2026, 9, 7)).startswith("Published: Monday, ")


def test_the_weekday_doesnt_follow_the_machines_language(monkeypatch):
    """S010-1.1: the weekday comes from a fixed English list, not from the locale."""
    import locale

    try:
        locale.setlocale(locale.LC_TIME, "de_DE.UTF-8")
    except locale.Error:
        pytest.skip("no German locale on this machine")
    try:
        assert request_text("x", FRIDAY).startswith("Published: Friday,")
    finally:
        locale.setlocale(locale.LC_TIME, "C")


def test_gemini_is_sent_the_date_line_and_the_text():
    """S010-1.1, S010-1.2: the human message carries the date line when there is a date, the bare text when not."""
    runnable = FakeRunnable()
    gemini = GeminiExtractor("m", "key", runnable=runnable)
    gemini.extract("Floods in Dhemaji.", published_on=FRIDAY)
    gemini.extract("Floods in Dhemaji.")
    assert runnable.received[0][1] == ("human", "Published: Friday, 2026-12-04\n\nFloods in Dhemaji.")
    assert runnable.received[1][1] == ("human", "Floods in Dhemaji.")
    assert runnable.received[0][0] == runnable.received[1][0]           # the same system prompt


def test_without_a_date_the_text_is_sent_alone():
    """S010-1.2: no publication date, no line."""
    assert request_text("Floods in Dhemaji.", None) == "Floods in Dhemaji."


def test_the_fingerprint_covers_the_date_lines_wording(monkeypatch):
    """S010-1.4: changing the date line changes the fingerprint, so it needs a new prompt version."""
    before = prompt_fingerprint()
    monkeypatch.setattr(extract, "DATE_LINE", "Date: {date} ({weekday})")
    assert prompt_fingerprint() != before


# -------------------------------------------------------------- stored answers ----

def test_a_stored_answer_is_reused_only_for_the_same_date(sessions):
    """S010-1.3: same text and date: stored; another date, or none: asked again; none matches only none."""
    extractor, inner = logged(sessions)
    extractor.extract(ASSAM_TEXT, FRIDAY)
    assert extractor.extract(ASSAM_TEXT, FRIDAY).cached
    assert not extractor.extract(ASSAM_TEXT, date(2025, 12, 4)).cached
    assert not extractor.extract(ASSAM_TEXT).cached
    assert extractor.extract(ASSAM_TEXT).cached
    assert extractor.extract(ASSAM_TEXT, date(2025, 12, 4)).cached
    assert inner.dates == [FRIDAY, date(2025, 12, 4), None]


def test_each_call_records_the_date_and_the_exact_message(sessions):
    """S010-1.3: llm_calls.published_on, and input_text as sent; the fingerprint is still the article's."""
    from disaster_tracker.articles import fingerprint

    extractor, _ = logged(sessions)
    extractor.extract(ASSAM_TEXT, FRIDAY)
    extractor.extract(ASSAM_TEXT)
    dated, undated = calls(sessions)
    assert (dated.published_on, dated.input_text) == (FRIDAY, request_text(ASSAM_TEXT, FRIDAY))
    assert (undated.published_on, undated.input_text) == (None, ASSAM_TEXT)
    assert dated.article_fingerprint == undated.article_fingerprint == fingerprint(ASSAM_TEXT)


def test_eval_sends_the_gold_date_and_reuses_answers_only_for_it(tmp_path, cli_settings, capsys):
    """S010-1.1, S010-1.3: `dtrack eval` sends each gold article's `published`; a stored answer for the same
    text without that date is not reused."""
    import shutil

    folder = tmp_path / "gold"
    folder.mkdir()
    for suffix in (".txt", ".json"):
        shutil.copy(GOLD / f"wayanad-weekdays{suffix}", folder / f"wayanad-weekdays{suffix}")
    text = (folder / "wayanad-weekdays.txt").read_text("utf-8")
    sessions_extractor = FakeExtractor([])
    from disaster_tracker.db import make_engine, session_factory

    sessions = session_factory(make_engine(cli_settings.database_url))
    main(["export"], settings=cli_settings)                              # creates the tables
    LoggedExtractor(sessions_extractor, sessions, requested_model=cli_settings.llm_model).extract(text)  # no date
    extractor = FakeExtractor([])
    code = main(["eval", "--gold", str(folder), "--runs", "1", "--out", str(tmp_path / "s.json")],
                extractor=extractor, settings=cli_settings, sleep=lambda _s: None)
    assert code == 0 and extractor.dates == [date(2026, 7, 31)]
    assert "1 answers: 0 stored, 1 to request." in capsys.readouterr().out


# -------------------------------------------------------------------- callers ----

def test_ingest_sends_the_publication_date_and_saves_the_text_alone(sessions):
    """S010-1.1: ingest passes the article's date; the article saved is its text alone."""
    extractor = FakeExtractor(ASSAM_EVENTS)
    result = ingest_article(sessions, ASSAM_TEXT, extractor=extractor, search=FakeSearch(ASSAM_HITS),
                            meta=ArticleMeta(published_on=FRIDAY))
    ingest_article(sessions, "Another flood story.", extractor=extractor, search=FakeSearch(ASSAM_HITS))
    assert extractor.dates == [FRIDAY, None] and extractor.calls[0] == ASSAM_TEXT
    with sessions() as s:
        assert s.get(Article, result.article_id).text == ASSAM_TEXT


def test_the_checks_read_the_article_not_the_date_line(sessions):
    """S010-1.1: a figure found only in the date line (4 in 2026-12-04) is still not in the article."""
    events = [make_event(place="Dhemaji", deaths=4, date="2026-12-04")]
    result = ingest_article(sessions, "Floods hit Dhemaji district today, officials said.",
                            extractor=FakeExtractor(events), search=FakeSearch(ASSAM_HITS),
                            meta=ArticleMeta(published_on=FRIDAY))
    assert [f.check for f in result.outcomes[0].flags if f.field == "deaths"] == ["not_in_text"]


def test_batch_sends_each_articles_date(cli_settings, tmp_path):
    """S010-1.1: `dtrack batch` passes a JSON Lines article's `published`."""
    lines = [{"text": ASSAM_TEXT, "published": "2026-12-04"}, {"text": "Floods in Haflong."}]
    path = tmp_path / "a.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    extractor = FakeExtractor([])
    assert main(["batch", str(path)], extractor=extractor, search=FakeSearch(), settings=cli_settings,
                sleep=lambda _s: None) == 0
    assert extractor.dates == [FRIDAY, None]


def test_fetch_sends_each_pages_date(sessions):
    """S010-1.1: `dtrack fetch` passes the item's (or page's) publication date."""
    from disaster_tracker.feeds import FeedItem
    from test_fetch import FLOOD, PAPER, fetch, html

    _, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem("https://paper.example/1", "Floods",
                                                                   published_on=FRIDAY)]},
                            {"https://paper.example/1": html("Floods", FLOOD)})
    assert extractor.dates == [FRIDAY]


def test_reextract_sends_the_stored_publication_date(sessions):
    """S010-5.1, S010-1.3: the article's stored date goes with it; an answer to its text without that date is
    neither planned as stored nor reused."""
    old = FakeExtractor(ASSAM_EVENTS, model="old")
    article = ingest_article(sessions, ASSAM_TEXT, extractor=old, search=FakeSearch(ASSAM_HITS),
                             meta=ArticleMeta(published_on=FRIDAY)).article_id
    new, inner = logged(sessions)
    new.extract(ASSAM_TEXT)                              # the same text, no date: e.g. a pasted copy
    planned, _ = outdated(sessions, "m")
    assert [p.stored for p in planned] == [False]
    result = reextract_article(sessions, article, extractor=new, search=FakeSearch(ASSAM_HITS))
    assert not result.cached and inner.dates == [None, FRIDAY]
    assert [c.published_on for c in calls(sessions)] == [None, FRIDAY]


# ---------------------------------------------------------------------- check ----

def flags_for(**event):
    return [f.check for f in check_events([make_event(**event)], "Floods.", FRIDAY)[0] if f.field == "date"]


def test_a_current_event_dated_long_before_its_article_is_flagged_low():
    """S010-3.1: more than 30 days before the publication date -> old_date, low confidence, to review."""
    assert MAX_CURRENT_AGE == 30
    assert flags_for(date="2024-12-04", is_current_event=True) == ["old_date"]
    assert flags_for(date="2026-11-03", is_current_event=True) == ["old_date"]          # 31 days
    assert flags_for(date="2026-11-04", is_current_event=True) == []                    # 30 days
    flags = check_events([make_event(date="2024-12-04", is_current_event=True, deaths=None, displaced=None)],
                         "Floods.", FRIDAY)[0]
    assert [f.check for f in flags] == ["old_date"] and confidence(flags) == "low" and needs_review(flags)
    assert "730 days before 2026-12-04" in flags[0].message and "marked current" in flags[0].message


def test_a_month_only_date_counts_from_the_months_last_day():
    """S010-3.1: '2026-11' ends on 30 November, 4 days before; '2026-10' ends 34 days before."""
    assert flags_for(date="2026-11", is_current_event=True) == []
    assert flags_for(date="2026-10", is_current_event=True) == ["old_date"]


def test_a_past_event_is_never_flagged_old():
    """S010-3.1: an anniversary is old on purpose."""
    assert flags_for(date="2025-07", is_current_event=False) == []
    assert flags_for(date="1984-12-03", is_current_event=False) == []


def test_without_a_publication_date_the_save_day_is_the_reference(sessions):
    """S010-3.1: as for future_date, the day the article was saved."""
    from datetime import UTC, datetime

    result = ingest_article(sessions, "Floods in Dhemaji.", extractor=FakeExtractor([make_event(date="2024-12-04")]),
                            search=FakeSearch(ASSAM_HITS), now=lambda: datetime(2026, 12, 5, tzinfo=UTC))
    date_flags = [f for f in result.outcomes[0].flags if f.field == "date"]
    assert [f.check for f in date_flags] == ["old_date"] and "before 2026-12-05" in date_flags[0].message


# ----------------------------------------------------------------- feed dates ----

@pytest.mark.parametrize(("raw", "expected"), [
    ("Fri, 05 Dec 2026 01:30:00 +0530", date(2026, 12, 5)),       # 20:00 UTC on the 4th
    ("Fri, 04 Dec 2026 23:38:59 +0530", date(2026, 12, 4)),
    ("Thu, 04 Dec 2026 23:30:00 -0500", date(2026, 12, 4)),       # 04:30 UTC on the 5th
    ("Thu, 04 Dec 2026 22:00:00 -0000", date(2026, 12, 4)),       # offset unknown: as written
    ("Thu, 04 Dec 2026 22:00:00 GMT", date(2026, 12, 4)),
    ("2026-12-05T01:30:00+05:30", date(2026, 12, 5)),             # Atom
    ("2026-12-03T10:00:00Z", date(2026, 12, 3)),
])
def test_a_feed_date_is_the_publishers_own(raw, expected):
    """S010-4.1: the date at the entry's own UTC offset, not the UTC date; without an offset, as written."""
    assert entry_date({"published": raw}) == expected


def test_an_unusual_date_falls_back_to_feedparsers():
    """S010-4.1: a format neither RFC 822 nor ISO 8601: feedparser's parsed date, as before."""
    import time

    stamp = time.strptime("2026-12-04", "%Y-%m-%d")
    assert entry_date({"published": "4th of December", "published_parsed": stamp}) == FRIDAY
    assert entry_date({"updated": "2026-12-04T09:00:00+02:00"}) == FRIDAY
    assert entry_date({}) is None


def test_an_rss_feed_item_gets_the_local_date():
    """S010-4.1: through list_rss, an IST item just after midnight keeps its own date."""
    from conftest import FakeClock, FakeResponse, FakeWeb
    from disaster_tracker.feeds import list_rss
    from disaster_tracker.sources import RssSource
    from disaster_tracker.web import PoliteFetcher

    feed = ("<?xml version='1.0'?><rss version='2.0'><channel><title>P</title><item><title>Floods</title>"
            "<link>https://p.example/1</link><pubDate>Sat, 05 Dec 2026 01:30:00 +0530</pubDate></item>"
            "</channel></rss>")
    clock = FakeClock()
    fetcher = PoliteFetcher("ua", opener=FakeWeb({"https://p.example/rss": FakeResponse(feed, "application/rss+xml")}),
                            clock=clock, sleep=clock.sleep)
    assert list_rss(RssSource("P", "https://p.example/rss"), fetcher)[0].published_on == date(2026, 12, 5)


# ------------------------------------------------------------------- gold set ----

def test_the_gold_set_has_articles_dated_only_relatively():
    """S010-2.2: synthetic, no dateline, no year for their events; English and another language; weekdays,
    today, last night, and a day and month in the previous year."""
    from disaster_tracker.language import detect

    gold = load_gold(GOLD)
    relative = [a for a in gold.articles if "relative-date" in a.covers]
    assert {detect(a.text) for a in relative} >= {"en", "he", "hi"}
    for article in relative:
        assert article.source == "synthetic" and article.published is not None
        assert not re.search(r"\b(19|20)\d\d\b", article.text), article.name      # no year written
        assert all(e.expected.get("date") for e in article.events), article.name    # every event has a date
    texts = " ".join(a.text for a in relative)
    for words in ("Wednesday", "Thursday", "This morning", "29 December", "אמש", "היום", "मंगलवार", "आज"):
        assert words in texts
    years = {(a.published.year, d[:4]) for a in relative for e in a.events for d in e.expected["date"] if d}
    assert any(int(y) == p - 1 for p, y in years)                                   # the previous year
