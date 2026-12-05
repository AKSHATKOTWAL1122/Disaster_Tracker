"""Spec 011: links to other stories. Link lines, their removal from fetched pages, and the link_line check."""

import re
import unicodedata
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import ASSAM_HITS, FakeExtractor, FakeSearch, make_event
from disaster_tracker.checks import SEVERITY, check_events, confidence, needs_review
from disaster_tracker.feeds import FeedItem
from disaster_tracker.gold import load_gold
from disaster_tracker.links import LINK_MARKERS, MAX_LINK_LINE, is_link_line, remove_link_lines
from disaster_tracker.models import Article, Report
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.scoring import score_answer, summarize
from test_fetch import FLOOD, PAPER, RW, fetch, html, items, url

GOLD = load_gold(Path(__file__).resolve().parents[1] / "evaluation" / "gold")
FRIDAY = date(2026, 8, 14)
LUCKNOW = "Also Read: Rajnath takes stock of flood-hit areas in Lucknow, directs officials to expedite relief"
AIRSHOW = ("The airshow comes as the government steps up efforts to boost defence production and exports. Officials "
           "said more than 800 companies have registered, and the ministry expects record attendance this year. The "
           "event will run for five days at the Yelahanka air base, with flying displays every afternoon. Foreign "
           "delegations from thirty countries are expected, and several agreements may be signed during the show.")


# --------------------------------------------------------------- link lines ----

@pytest.mark.parametrize("line", [
    LUCKNOW, "ALSO READ | Cyclone nears Odisha coast", "► Also read - Rain lashes Mumbai", "Read More:",
    "Related: Assam floods", "  See also — Floods in Bihar", "Must Read: Landslide in Wayanad", "Also Watch",
    "यह भी पढ़ें: बिहार में बाढ़", "ये भी पढ़ें-", "আরও পড়ুন:", "আরো পড়ুন", "লগতে পঢ়ক:", "קראו עוד:", "עוד בנושא",
])
def test_a_line_starting_with_a_marker_is_a_link_line(line):
    """S011-1.1: a marker after any spaces, bullets or symbols, then a colon, dash, bar or the line's end."""
    assert is_link_line(line)


@pytest.mark.parametrize("line", [
    "Related to this, the minister said relief would reach every village.",      # no separator
    "He also read the report before the meeting.",                                # the marker isn't first
    "Also Readings of the river gauge were taken hourly.",
    "Officials said: also read the advisory.",
    "Also Read: " + "x" * 290,                                                     # 301 characters
    "", "   ",
])
def test_other_lines_are_not_link_lines(line):
    """S011-1.1: the separator tells a link from a sentence; a long paragraph is never a link line."""
    assert not is_link_line(line)


def test_a_link_line_is_at_most_300_characters():
    """S011-1.1: 300 characters is a link line, 301 is a paragraph."""
    assert MAX_LINK_LINE == 300
    assert is_link_line("Also Read: " + "x" * 289) and not is_link_line("Also Read: " + "x" * 290)


def test_every_language_with_hazard_words_has_markers_and_case_is_ignored():
    """S011-1.1: English, Hindi, Bengali, Assamese and Hebrew; any case; nukta letters in either spelling."""
    from disaster_tracker.relevance import HAZARD_WORDS

    assert set(LINK_MARKERS) == set(HAZARD_WORDS)
    assert is_link_line("aLsO rEaD: x")
    precomposed = "यह भी पढ़ें:".replace("ढ़", "ढ़")                 # ढ़ as one code point
    assert precomposed != unicodedata.normalize("NFC", precomposed) and is_link_line(precomposed)
    assert is_link_line(unicodedata.normalize("NFD", "আরও পড়ুন:"))


def test_removal_keeps_every_other_line_unchanged():
    """S011-1.2: the line after a marker that stands alone is kept; paragraphs stay one blank line apart."""
    text = "First paragraph.\n\nAlso Read: Floods in Kullu\n\nSecond paragraph.\nআরও পড়ুন:\nThe next line stays."
    cleaned, removed = remove_link_lines(text)
    assert cleaned == "First paragraph.\n\nSecond paragraph.\nThe next line stays."
    assert removed == ("Also Read: Floods in Kullu", "আরও পড়ুন:")
    assert remove_link_lines("No links.\n\nAt all.") == ("No links.\n\nAt all.", ())
    # A lone marker after a blank line, the article going on right below it: that line stays.
    assert remove_link_lines("Para.\n\nআরও পড়ুন:\nNext line.") == ("Para.\n\nNext line.", ("আরও পড়ুন:",))


# ------------------------------------------------------------- dtrack fetch ----

def page(*paragraphs: str) -> bytes:
    return html("Aero India", "</p><p>".join(paragraphs))


def test_a_fetched_page_loses_its_link_lines_before_the_llm(sessions):
    """S011-1.2: the article saved, and the text sent, have no link line; everything else is there."""
    pages = {url(1): page(FLOOD, "Also Read: Cyclone nears Odisha coast", "Rescue teams reached the villages.")}
    _, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, pages)
    (sent,) = extractor.calls
    assert "Odisha" not in sent and FLOOD in sent and "Rescue teams reached the villages." in sent
    with sessions() as s:
        assert s.scalars(select(Article)).one().text == sent


def test_a_page_whose_only_hazard_word_is_in_a_link_is_irrelevant(sessions):
    """S011-1.2: removal comes before the hazard-word filter, so the Aero India page costs no request."""
    pages = {url(1): page(AIRSHOW, LUCKNOW, AIRSHOW.replace("airshow", "exhibition"))}
    _, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, pages)
    row = items(sessions)[url(1)]
    assert extractor.calls == [] and row.status == "irrelevant"
    assert row.detail == ('no hazard word; removed 1 link line: "Also Read: Rajnath takes stock of flood-hit areas '
                          'in Lucknow, directs officials…"')


def test_the_length_floor_counts_the_text_without_link_lines(sessions):
    """S011-1.2: a page long enough only with its links is no_text."""
    links = [f"Also Read: Floods story number {n} from elsewhere in the state today" for n in range(8)]
    pages = {url(1): page("Floods hit the district.", *links)}
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, pages)
    row = items(sessions)[url(1)]
    assert row.status == "no_text" and row.detail.startswith("only 35 characters of main text; removed 8 link lines")


def test_a_reliefweb_body_loses_its_link_lines_too(sessions):
    """S011-1.2: ReliefWeb's listed text is a main text like a page's."""
    body = FLOOD + "\n\nRead more: Cyclone nears Odisha coast\n\nThe response continues."
    _, _, extractor = fetch(sessions, [RW], {"ReliefWeb": [FeedItem(url("rw"), "Assam: Floods", "ASDMA",
                                                                    date(2026, 12, 3), body)]}, {})
    assert extractor.calls == ["Assam: Floods\n\n" + FLOOD + "\n\nThe response continues."]


def test_the_detail_quotes_what_was_removed(sessions, capsys):
    """S011-1.3: how many, each quoted and cut to 80 characters; `dtrack sources` shows it."""
    pages = {url(1): page(FLOOD, LUCKNOW, "আরও পড়ুন:", "Rescue teams reached the villages.")}
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, pages)
    row = items(sessions)[url(1)]
    assert row.status == "ingested"
    assert row.detail == ('hazard word: flood; removed 2 link lines: "Also Read: Rajnath takes stock of flood-hit '
                          'areas in Lucknow, directs officials…", "আরও পড়ুন:"')
    assert len(re.findall(r'"([^"]*)"', row.detail)[0]) <= 80


def test_a_page_without_link_lines_has_the_detail_as_before(sessions):
    """S011-1.3: nothing removed, nothing said."""
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, {url(1): page(FLOOD)})
    assert items(sessions)[url(1)].detail == "hazard word: flood"


# --------------------------------------------------------------------- check ----

CHAMOLI = ("Two people were killed when a cloudburst struck Ghat in Chamoli district early on Thursday.\n\n"
           "Also Read: Flash flood sweeps away bridge in Kullu, three tourists missing\n\n"
           "Rescue teams are clearing the road to Ghat.\n\n"
           "Also Read: Chamoli tourism board opens winter trek bookings")


def link_checks(text=CHAMOLI, **event):
    fields = dict(place=None, district=None, state=None, deaths=None, displaced=None, date=None) | event
    return [f for f in check_events([make_event(**fields)], text, FRIDAY)[0] if f.check == "link_line"]


def test_an_event_named_only_on_a_link_line_is_flagged_low():
    """S011-2.1: low confidence, so it goes to review; the message quotes the line."""
    (flag,) = link_checks(place="Kullu", district="Kullu")
    assert SEVERITY["link_line"] == "low" and confidence([flag]) == "low" and needs_review([flag])
    assert flag.field == "place"
    assert flag.message == ('Kullu is named only in a link to another story ("Also Read: Flash flood sweeps away '
                            'bridge in Kullu, three tourists missing"). Is this event in the article?')
    assert link_checks(landmark="Kullu")                                         # a landmark counts too
    assert link_checks(district="KULLU")                                         # any case


def test_a_possessive_on_the_link_line_still_names_the_place():
    """S011-2.1: "off Japan's coast" names Japan (the Delhi gold article)."""
    text = "A heatwave gripped Delhi.\n\nALSO READ: Earthquake strikes off Japan's coast; no damage reported"
    assert link_checks(text, place="Japan")
    assert link_checks(text.replace("Japan's", "Japan’s"), place="Japan")


def test_an_event_also_named_elsewhere_or_nowhere_is_not_flagged():
    """S011-2.2: Ghat (district Chamoli, also in a link) is the article's own; Latin names of a Hindi article
    are nowhere in it; the state alone is not compared."""
    assert link_checks(place="Ghat", district="Chamoli") == []
    assert link_checks(district="Chamoli") == []
    assert link_checks(place="Manali") == []
    hindi = "गोंडा में बाढ़ से 6000 लोग प्रभावित हुए।\n\nयह भी पढ़ें: बहराइच में दो की मौत"
    assert link_checks(hindi, place="Bahraich", district="Bahraich") == []
    assert link_checks("Floods in Uttarakhand.\n\nAlso Read: Kullu", place="Kullu", state="Uttarakhand")
    assert link_checks("Floods in Kullu today.", place="Kullu") == []          # no link line at all


def test_ingest_flags_and_queues_a_report_only_a_link_names(sessions):
    """S011-2.1: text a person gives is kept as given; the report is low and pending review."""
    events = [make_event(event_type="cloudburst", place="Ghat", district="Chamoli", state="Uttarakhand",
                         date="2026-08-13", deaths=2, displaced=None),
              make_event(event_type="flash_flood", place="Kullu", district="Kullu", state="Himachal Pradesh",
                         date="2026-08-14", deaths=None, displaced=None)]
    ingest_article(sessions, CHAMOLI, extractor=FakeExtractor(events), search=FakeSearch(ASSAM_HITS),
                   meta=ArticleMeta(published_on=FRIDAY))
    with sessions() as s:
        assert s.scalars(select(Article)).one().text == CHAMOLI
        ghat, kullu = s.scalars(select(Report).order_by(Report.id)).all()
    assert (ghat.confidence, ghat.review_status) == ("high", None)
    assert (kullu.confidence, kullu.review_status) == ("low", "pending")
    assert [f["check"] for f in kullu.flags] == ["link_line"]


# ------------------------------------------------------------------ measured ----

def test_the_gold_set_has_an_article_with_two_kinds_of_link_line():
    """S011-3.1: synthetic; one link names a disaster elsewhere, one the real event's district."""
    article = next(a for a in GOLD.articles if a.name == "en-chamoli-also-read")
    assert article.source == "synthetic" and "link-lines" in article.covers and article.published == FRIDAY
    links = [line for line in article.text.splitlines() if is_link_line(line)]
    assert len(links) == 2
    districts = {d for e in article.events for d in e.expected["district"] if d}
    assert any(d in links[1] for d in districts) and not any(d in links[0] for d in districts)
    assert "Kullu" in links[0] and not any(e.label == "Kullu" for e in article.events)


def test_no_gold_event_is_flagged_link_line():
    """S011-3.2: each gold event, with its labelled names, on its own article: never flagged."""
    for article in GOLD.articles:
        for e in article.events:
            names = {f: next((v for v in e.expected.get(f, ()) if v), None) for f in ("landmark", "place", "district")}
            flags = check_events([make_event(**names, state=None, deaths=None, displaced=None, date=None)],
                                 article.text, article.published or FRIDAY)[0]
            assert "link_line" not in {f.check for f in flags}, (article.name, e.label)


def test_the_score_counts_extra_events_current_and_unflagged():
    """S011-3.2: per extra event, the runs it was current with high confidence, and the checks that flagged it."""
    article = next(a for a in GOLD.articles if a.name == "en-chamoli-also-read")
    ghat = make_event(event_type="cloudburst", place="Ghat", district="Chamoli", state="Uttarakhand",
                      date="2026-08-13", deaths=2, displaced=45, shelters_damaged=2)
    kullu = make_event(event_type="flash_flood", place="Kullu", district="Kullu", state="Himachal Pradesh",
                       date="2026-08-14", deaths=None, displaced=None)
    manali = make_event(event_type="flood", place="Manali", district="Mandi", state="Himachal Pradesh",
                        date="2026-08-14", deaths=None, displaced=None)
    old = manali.model_copy(update={"place": "Shimla", "is_current_event": False})
    answers = [score_answer(article, [ghat, kullu, manali, old], run=r) for r in range(2)]
    assert answers[0].extra == ("Kullu", "Manali", "Shimla")
    assert answers[0].extra_unflagged == ("Manali",)
    summary = summarize({article.name: answers}, 2)
    assert summary.extra == [
        {"article": article.name, "event": "Kullu", "runs": 2, "unflagged": 0, "checks": {"link_line": 2}},
        {"article": article.name, "event": "Manali", "runs": 2, "unflagged": 2, "checks": {}},
        {"article": article.name, "event": "Shimla", "runs": 2, "unflagged": 0, "checks": {}},
    ]
