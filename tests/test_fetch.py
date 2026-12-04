"""Spec 006, R2, R3, R4, R5, R7: one `dtrack fetch` run, with fake sources, a fake web and the real pipeline."""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import ASSAM_EVENTS, ASSAM_HITS, FailingExtractor, FakeExtractor, FakeSearch
from disaster_tracker.extract import Extraction
from disaster_tracker.feeds import FeedError, FeedItem, SourceSkipped
from disaster_tracker.fetch import MAX_ATTEMPTS, record_listing, run_fetch, usable_date
from disaster_tracker.models import Article, SourceRun
from disaster_tracker.models import FeedItem as FeedItemRow
from disaster_tracker.pipeline import ArticleMeta, ingest_article
from disaster_tracker.sources import GdeltSource, ReliefWebSource, RssSource
from disaster_tracker.web import Blocked, NotArticle, Page, RobotsUnavailable

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
PAPER = RssSource("Paper", "https://paper.example/rss")
GDELT = GdeltSource("GDELT", "flood")
RW = ReliefWebSource("ReliefWeb")

FLOOD = ("Floods caused by the Jiadhal river have killed six people in Dhemaji district, officials said on Thursday, "
         "as the water kept rising after three days of heavy rain. The district administration said 12,000 people "
         "had moved to relief camps. In Morigaon, no deaths have been reported, but 8,500 people were displaced. "
         "A landslide in Haflong killed three people on the same day, the police said. Officials asked residents of "
         "low-lying villages to move to higher ground before nightfall.")
CRICKET = ("Assam beat Odisha by six wickets in the Ranji Trophy match at the Barsapara stadium on Thursday. The "
           "home side chased down the target of 245 with eleven overs to spare, thanks to a century by the captain. "
           "The team will play Bengal next week in Kolkata, and the selectors are expected to name two new players "
           "for that match, the association said in a statement after the game ended in the evening.")
HINDI_NO_HAZARD = ("प्रधानमंत्री ने आज नई दिल्ली में एक नई योजना की शुरुआत की। इस योजना के तहत देश के सभी जिलों में "
                   "युवाओं को प्रशिक्षण दिया जाएगा और उन्हें रोजगार के नए अवसर मिलेंगे। सरकार का कहना है कि अगले "
                   "पांच वर्षों में इस योजना से लाखों युवाओं को लाभ होगा। विपक्ष ने योजना की आलोचना करते हुए कहा "
                   "कि इसके लिए बजट में पर्याप्त धन नहीं दिया गया है और राज्यों से सलाह नहीं ली गई।") * 2
TAMIL_FLOOD = ("சென்னையில் கனமழை காரணமாக பல பகுதிகளில் வெள்ளம் ஏற்பட்டுள்ளது. ஆயிரக்கணக்கான மக்கள் பாதுகாப்பான "
               "இடங்களுக்கு மாற்றப்பட்டுள்ளனர். மாவட்ட நிர்வாகம் நிவாரண முகாம்களை அமைத்துள்ளது. ") * 4


def html(title: str, body: str, date_meta: str | None = None, site: str | None = None) -> bytes:
    meta = (f'<meta property="article:published_time" content="{date_meta}">' if date_meta else "")
    meta += f'<meta property="og:site_name" content="{site}">' if site else ""
    return (f"<html><head><title>{title}</title>{meta}</head><body><nav><a href='/'>Home</a></nav>"
            f"<article><h1>{title}</h1><p>{body}</p></article></body></html>").encode()


class FakeFetcher:
    """PoliteFetcher's interface: a Page or an exception per URL; records every URL asked for."""

    def __init__(self, pages: dict):
        self.pages = pages
        self.urls: list[str] = []

    def get(self, url: str, *, kind: str = "page") -> Page:
        self.urls.append(url)
        answer = self.pages[url]
        if isinstance(answer, BaseException):
            raise answer
        return Page(url, url, answer, "text/html")


def lister(listings: dict):
    def list_items(source):
        answer = listings[source.name]
        if isinstance(answer, BaseException):
            raise answer
        return answer
    return list_items


def pipeline(sessions, extractor=None):
    extractor = extractor or FakeExtractor(ASSAM_EVENTS)
    search = FakeSearch(ASSAM_HITS)

    def ingest(text: str, meta: ArticleMeta):
        return ingest_article(sessions, text, extractor=extractor, search=search, meta=meta)
    return ingest, extractor


def fetch(sessions, sources, listings, pages, *, extractor=None, **kwargs):
    ingest, extractor = pipeline(sessions, extractor)
    fetcher = FakeFetcher(pages)
    summary = run_fetch(sessions, sources, lister=lister(listings), fetcher=fetcher, ingest=ingest,
                        now=lambda: NOW, **kwargs)
    return summary, fetcher, extractor


def items(sessions) -> dict[str, FeedItemRow]:
    with sessions() as s:
        return {r.url: r for r in s.scalars(select(FeedItemRow))}


def url(n: int | str) -> str:
    return f"https://paper.example/story/{n}"


# --------------------------------------------------------------------- listing ----

def test_new_items_are_recorded_once_by_their_normalised_url(sessions):
    """S006-2.5: each page once, pending, with the source that listed it first; again by any source: not added."""
    first = [FeedItem(url(1) + "?utm_source=rss", "Flood", "Paper", date(2026, 12, 4)), FeedItem(url(1))]
    assert record_listing(sessions, PAPER, first, NOW).new_items == 1
    again = record_listing(sessions, GDELT, [FeedItem(url(1)), FeedItem(url(2))], NOW)
    assert (again.items, again.new_items) == (2, 1)
    rows = items(sessions)
    assert {r.url_normalized: (r.source, r.status, r.title) for r in rows.values()} == {
        url(1): ("Paper", "pending", "Flood"), url(2): ("GDELT", "pending", None)}


def test_a_source_that_fails_is_recorded_and_the_others_go_on(sessions):
    """S006-2.2, S006-2.6: a failed listing is printed and recorded; the next source is still listed."""
    summary, _, _ = fetch(sessions, [GDELT, PAPER], {"GDELT": FeedError("GDELT answered: bad query"), "Paper": []}, {})
    assert [(x.source.name, x.status, x.error) for x in summary.listings] == [
        ("GDELT", "failed", "FeedError: GDELT answered: bad query"), ("Paper", "ok", None)]
    with sessions() as s:
        runs = s.scalars(select(SourceRun).order_by(SourceRun.id)).all()
    assert [(r.source, r.status, r.items, r.new_items) for r in runs] == [("GDELT", "failed", 0, 0),
                                                                          ("Paper", "ok", 0, 0)]
    assert not summary.ok


def test_a_skipped_source_is_not_a_failure(sessions):
    """S006-2.4, S006-2.6: ReliefWeb without an app name is skipped and recorded as such; the run is still ok."""
    summary, _, _ = fetch(sessions, [RW], {"ReliefWeb": SourceSkipped("DT_RELIEFWEB_APPNAME is not set")}, {})
    assert [(x.status, x.error) for x in summary.listings] == [("skipped", "DT_RELIEFWEB_APPNAME is not set")]
    assert summary.ok


def test_every_listing_is_recorded(sessions):
    """S006-2.6: source, time, status, items listed, new items."""
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1)), FeedItem(url(2))]}, {url(1): html("a", CRICKET),
                                                                            url(2): html("b", CRICKET)})
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(2)), FeedItem(url(3))]}, {url(3): html("c", CRICKET)})
    with sessions() as s:
        runs = s.scalars(select(SourceRun).order_by(SourceRun.id)).all()
    assert [(r.source, r.source_kind, r.status, r.items, r.new_items, r.listed_at.date()) for r in runs] == [
        ("Paper", "rss", "ok", 2, 2, date(2026, 12, 5)), ("Paper", "rss", "ok", 2, 1, date(2026, 12, 5))]


def test_an_item_listed_again_is_not_processed_again(sessions):
    """S006-2.5: a page with a final status is never downloaded again."""
    listing = {"Paper": [FeedItem(url(1))]}
    _, fetcher, _ = fetch(sessions, [PAPER], listing, {url(1): html("Cricket", CRICKET)})
    _, again, _ = fetch(sessions, [PAPER], listing, {url(1): html("Cricket", CRICKET)})
    assert fetcher.urls == [url(1)] and again.urls == []


# --------------------------------------------------------------- before download ----

def test_a_page_whose_url_is_stored_is_not_downloaded(sessions):
    """S006-3.1: the URL of a stored article -> known_url, linked to it; no download, no LLM request."""
    stored = ingest_article(sessions, FLOOD, extractor=FakeExtractor([]), search=FakeSearch(),
                            meta=ArticleMeta(url=url(1)))
    summary, fetcher, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1) + "?utm_medium=x")]}, {})
    assert fetcher.urls == [] and extractor.calls == []
    row = items(sessions)[url(1) + "?utm_medium=x"]
    assert (row.status, row.article_id) == ("known_url", stored.article_id)
    assert summary.processed[0].detail == f"already stored as article #{stored.article_id}"


def test_a_page_robots_txt_forbids_is_blocked(sessions):
    """S006-3.2: Blocked -> status blocked, final."""
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, {url(1): Blocked("robots.txt disallows it")})
    row = items(sessions)[url(1)]
    assert (row.status, row.detail, row.attempts) == ("blocked", "robots.txt disallows it", 0)


def test_an_unreadable_robots_txt_leaves_the_sites_items_pending(sessions):
    """S006-3.2: the item stays pending, no attempt counted, and the site's other items wait for the next run."""
    other = "https://other.example/1"
    listing = {"Paper": [FeedItem(url(1), published_on=date(2026, 12, 5)),
                         FeedItem(url(2), published_on=date(2026, 12, 4)),
                         FeedItem(other, published_on=date(2026, 12, 3))]}
    summary, fetcher, _ = fetch(sessions, [PAPER], listing, {url(1): RobotsUnavailable("robots.txt: HTTP 503"),
                                                              other: html("Cricket", CRICKET)})
    assert fetcher.urls == [url(1), other]
    rows = items(sessions)
    assert [(rows[u].status, rows[u].attempts) for u in (url(1), url(2))] == [("pending", 0), ("pending", 0)]
    assert summary.ok


def test_a_page_that_is_not_an_article_is_recorded_so(sessions):
    """S006-3.4: NotArticle (404, a PDF, too big) -> not_article."""
    fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]}, {url(1): NotArticle("not a web page (application/pdf)")})
    assert items(sessions)[url(1)].status == "not_article"


# ------------------------------------------------------------------------ text ----

def test_a_reliefweb_report_is_not_downloaded(sessions):
    """S006-4.1: a ReliefWeb item's text is its body."""
    body = "## Situation\n\n" + FLOOD
    summary, fetcher, extractor = fetch(sessions, [RW], {"ReliefWeb": [FeedItem(url("rw"), "Assam: Floods", "ASDMA",
                                                                                  date(2026, 12, 3), body)]}, {})
    assert fetcher.urls == []
    assert extractor.calls == ["Assam: Floods\n\n" + body]
    assert summary.processed[0].status == "ingested"


def test_a_page_with_too_little_text_is_not_sent(sessions):
    """S006-4.2: fewer than 400 characters of main text -> no_text, no LLM request."""
    _, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1))]},
                            {url(1): html("Flood!", "Subscribe to read about the flood.")})
    row = items(sessions)[url(1)]
    assert row.status == "no_text" and extractor.calls == []


def test_the_text_saved_is_the_headline_and_the_main_text_and_is_what_the_llm_got(sessions):
    """S006-4.3: title, a blank line, the main text; saved and sent identically."""
    _, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1), "Six dead in Dhemaji")]},
                            {url(1): html("Six dead in Dhemaji", FLOOD)})
    with sessions() as s:
        article = s.scalars(select(Article)).one()
    assert article.text.startswith("Six dead in Dhemaji\n") and FLOOD in article.text
    assert article.text.count("Six dead in Dhemaji") == 1
    assert extractor.calls == [article.text]


def test_the_article_gets_the_items_url_title_outlet_and_date_else_the_pages(sessions):
    """S006-4.4: item first, page second; a date more than a day ahead is not used."""
    listing = {"Paper": [FeedItem(url(1), "Feed title", "Feed Outlet", date(2026, 12, 4)), FeedItem(url(2))]}
    pages = {url(1): html("Page title", FLOOD, "2026-12-01", "Page Site"),
             url(2): html("Page title two", FLOOD.replace("six", "seven"), "2026-12-02", "Page Site")}
    fetch(sessions, [PAPER], listing, pages)
    with sessions() as s:
        articles = s.scalars(select(Article).order_by(Article.id)).all()
    assert [(a.url, a.title, a.outlet, a.published_on) for a in articles] == [
        (url(1), "Feed title", "Feed Outlet", date(2026, 12, 4)),
        (url(2), "Page title two", "Page Site", date(2026, 12, 2))]


def test_a_date_more_than_a_day_ahead_is_dropped():
    """S006-4.4: tomorrow (a local date east of Greenwich) is kept; the day after is not."""
    today = date(2026, 12, 5)
    assert usable_date(date(2026, 12, 6), today) == date(2026, 12, 6)
    assert usable_date(date(2026, 12, 7), today) is None
    assert usable_date(None, today) is None


# ------------------------------------------------------------------- relevance ----

def test_an_article_with_no_hazard_word_is_not_sent_and_not_saved(sessions):
    """S006-5.1: irrelevant: no LLM request, no article; the title and language are kept."""
    summary, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1), "Assam beat Odisha")]},
                                  {url(1): html("Assam beat Odisha", CRICKET)})
    row = items(sessions)[url(1)]
    assert (row.status, row.detail, row.title, row.language, row.article_id) == (
        "irrelevant", "no hazard word", "Assam beat Odisha", "en", None)
    assert extractor.calls == [] and summary.sent_to_llm == 0
    with sessions() as s:
        assert s.scalars(select(Article)).all() == []


def test_the_sources_files_keywords_are_used(sessions):
    """S006-5.2: [keywords] words make an article in another language relevant."""
    listing = {"Paper": [FeedItem(url(1), "சென்னை")]}
    fetch(sessions, [PAPER], listing, {url(1): html("சென்னை", TAMIL_FLOOD)}, keywords={"ta": ["வெள்ளம்"]})
    assert items(sessions)[url(1)].status == "ingested"


def test_irrelevant_articles_in_languages_without_words_are_counted(sessions):
    """S006-5.4: per language with no hazard words of its own; covered languages are not counted."""
    listing = {"Paper": [FeedItem(url(1), "சென்னை"), FeedItem(url(2), "योजना")]}
    summary, _, _ = fetch(sessions, [PAPER], listing, {url(1): html("சென்னை", TAMIL_FLOOD),
                                                       url(2): html("योजना", HINDI_NO_HAZARD)})
    assert summary.unknown_languages == {"ta": 1}


# ---------------------------------------------------------------------- saving ----

def test_a_relevant_article_is_saved_as_ingest_saves_one(sessions):
    """S006-7.1: reports, events and locations as `dtrack ingest`; URL, title, outlet, date, language; item linked."""
    listing = {"Paper": [FeedItem(url(1), "Six dead", "Paper", date(2026, 12, 4))]}
    summary, _, extractor = fetch(sessions, [PAPER], listing, {url(1): html("Six dead", FLOOD)})
    row = items(sessions)[url(1)]
    with sessions() as s:
        article = s.get(Article, row.article_id)
        reports = article.reports
        assert (article.url, article.title, article.outlet, article.published_on, article.language) == (
            url(1), "Six dead", "Paper", date(2026, 12, 4), "en")
        assert len(reports) == len(ASSAM_EVENTS) and all(r.event_id and r.confidence for r in reports)
    assert (row.status, row.detail, row.language) == ("ingested", "hazard word: flood", "en")
    assert summary.events == 3 and summary.sent_to_llm == 1 and len(extractor.calls) == 1


def test_a_text_already_stored_is_a_duplicate(sessions):
    """S006-7.1: the same text under another URL -> duplicate, linked to the stored article; no request."""
    listing = {"Paper": [FeedItem(url(1), "Six dead", published_on=date(2026, 12, 4)),
                         FeedItem(url(2), "Six dead", published_on=date(2026, 12, 3))]}
    summary, _, extractor = fetch(sessions, [PAPER], listing, {url(1): html("Six dead", FLOOD),
                                                               url(2): html("Six dead", FLOOD)})
    rows = items(sessions)
    assert (rows[url(2)].status, rows[url(2)].article_id) == ("duplicate", rows[url(1)].article_id)
    assert len(extractor.calls) == 1 and summary.sent_to_llm == 1


def test_items_are_processed_newest_first(sessions):
    """S006-7.2: publication date, newest first; undated items last, by listing order."""
    listing = {"Paper": [FeedItem(url("old"), published_on=date(2026, 11, 1)), FeedItem(url("none")),
                         FeedItem(url("new"), published_on=date(2026, 12, 5))]}
    _, fetcher, _ = fetch(sessions, [PAPER], listing, {u: html("x", CRICKET) for u in map(url, ("old", "none", "new"))})
    assert fetcher.urls == [url("new"), url("old"), url("none")]


def test_at_most_n_articles_go_to_the_llm_and_the_rest_wait(sessions):
    """S006-7.2: --max-articles N; the items not reached stay pending for the next run."""
    texts = [FLOOD.replace("six", w) for w in ("seven", "eight", "nine")]
    listing = {"Paper": [FeedItem(url(n), published_on=date(2026, 12, 5 - n)) for n in range(3)]}
    pages = {url(n): html(f"Floods {n}", texts[n]) for n in range(3)}
    summary, _, extractor = fetch(sessions, [PAPER], listing, pages, max_articles=2)
    assert len(extractor.calls) == 2 and summary.sent_to_llm == 2 and summary.not_reached == 1
    assert items(sessions)[url(2)].status == "pending"
    summary, _, _ = fetch(sessions, [PAPER], listing, pages, max_articles=2)
    assert items(sessions)[url(2)].status == "ingested"


def test_a_stored_llm_answer_doesnt_count_towards_the_limit(sessions):
    """S006-7.2: only articles that cost a request count."""
    class Cached(FakeExtractor):
        def extract(self, text, published_on=None):
            self.calls.append(text)
            return Extraction(events=[], model=self.model, cached=True)

    listing = {"Paper": [FeedItem(url(n)) for n in range(3)]}
    pages = {url(n): html(f"Floods {n}", FLOOD.replace("six", str(n))) for n in range(3)}
    summary, _, extractor = fetch(sessions, [PAPER], listing, pages, extractor=Cached([]), max_articles=1)
    assert len(extractor.calls) == 3 and summary.sent_to_llm == 0


def test_a_failure_is_recorded_and_tried_again_until_the_third(sessions):
    """S006-7.3: the error and the attempt are recorded; the item is retried next run; the third failure gives up."""
    listing = {"Paper": [FeedItem(url(1))]}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        summary, _, _ = fetch(sessions, [PAPER], listing, {url(1): ConnectionResetError("reset by peer")})
        row = items(sessions)[url(1)]
        assert row.attempts == attempt and not summary.ok
    assert row.status == "gave_up" and "ConnectionResetError: reset by peer" in row.detail
    _, fetcher, _ = fetch(sessions, [PAPER], listing, {url(1): ConnectionResetError("reset by peer")})
    assert fetcher.urls == []


def test_three_llm_failures_in_a_row_stop_the_run(sessions):
    """S006-7.3: --stop-after N LLM or database failures in a row stop the run; the rest stay pending."""
    listing = {"Paper": [FeedItem(url(n), published_on=date(2026, 12, 5 - n)) for n in range(5)]}
    pages = {url(n): html(f"Floods {n}", FLOOD.replace("six", str(n))) for n in range(5)}
    summary, _, extractor = fetch(sessions, [PAPER], listing, pages, extractor=FailingExtractor(), stop_after=3)
    assert summary.stopped and summary.not_reached == 2 and len(extractor.calls) == 3
    rows = items(sessions)
    assert [rows[url(n)].status for n in range(5)] == ["failed", "failed", "failed", "pending", "pending"]
    assert rows[url(0)].detail.startswith("TimeoutError: Gemini did not answer")


def test_download_failures_dont_count_as_failures_in_a_row(sessions):
    """S006-7.3: a site's error is not a sign that the LLM's quota is spent."""
    listing = {"Paper": [FeedItem(url(n), published_on=date(2026, 12, 5 - n)) for n in range(4)]}
    pages = {url(n): TimeoutError("slow site") for n in range(3)} | {url(3): html("Floods", FLOOD)}
    summary, _, _ = fetch(sessions, [PAPER], listing, pages, stop_after=2)
    assert not summary.stopped and items(sessions)[url(3)].status == "ingested"


def test_control_c_keeps_what_was_saved_and_leaves_the_item_pending(sessions):
    """S006-7.5: an interruption keeps saved articles; the item being processed stays pending."""
    calls = []

    def ingest(text, meta):
        calls.append(text)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return ingest_article(sessions, text, extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS),
                              meta=meta)

    listing = [FeedItem(url(n), published_on=date(2026, 12, 5 - n)) for n in range(3)]
    record_listing(sessions, PAPER, listing, NOW)
    pages = FakeFetcher({url(n): html(f"F{n}", FLOOD.replace("six", str(n))) for n in range(3)})
    summary = run_fetch(sessions, [PAPER], lister=lister({"Paper": []}), fetcher=pages, ingest=ingest,
                        now=lambda: NOW)
    rows = items(sessions)
    assert summary.interrupted and summary.not_reached == 2
    assert [rows[url(n)].status for n in range(3)] == ["ingested", "pending", "pending"]


def test_gold_articles_in_local_languages_pass_the_filter(sessions):
    """S006-5.1, S006-6.2: a Hindi page goes to the LLM in Hindi, unchanged."""
    text = (Path(__file__).resolve().parents[1] / "evaluation" / "gold" / "hi-bihar-flood.txt").read_text("utf-8")
    _, _, extractor = fetch(sessions, [PAPER], {"Paper": [FeedItem(url(1), "बिहार में बाढ़")]},
                            {url(1): html("बिहार में बाढ़", text.replace("\n", "</p><p>") + HINDI_NO_HAZARD)})
    assert len(extractor.calls) == 1 and "बाढ़ आ गई है" in extractor.calls[0]
    assert items(sessions)[url(1)].language == "hi"


@pytest.mark.parametrize("source", [PAPER, GDELT])
def test_only_the_sources_being_run_are_processed(sessions, source):
    """S006-2.1: --source NAME: items listed by other sources wait for their own run."""
    record_listing(sessions, PAPER, [FeedItem(url("p"))], NOW)
    record_listing(sessions, GDELT, [FeedItem(url("g"))], NOW)
    _, fetcher, _ = fetch(sessions, [source], {source.name: []}, {url("p"): html("x", CRICKET),
                                                                   url("g"): html("x", CRICKET)})
    assert fetcher.urls == [url("p" if source is PAPER else "g")]
