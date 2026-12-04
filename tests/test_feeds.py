"""Spec 006, R2: listing items from RSS/Atom feeds, GDELT and ReliefWeb (offline, with recorded-format answers)."""

import json
import urllib.parse
from datetime import date

import pytest

from conftest import FakeClock, FakeResponse, FakeWeb
from disaster_tracker.feeds import (
    GDELT_URL,
    RELIEFWEB_URL,
    FeedError,
    FeedItem,
    GdeltClient,
    Listers,
    ReliefWebClient,
    SourceSkipped,
    list_rss,
)
from disaster_tracker.sources import GdeltSource, ReliefWebSource, RssSource
from disaster_tracker.web import Blocked, PoliteFetcher

UA = "disaster-tracker/0.1 (test)"
FEED = "https://paper.example/rss.xml"

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>  Example  Samachar </title><link>https://paper.example/</link><language>hi</language>
  <item>
    <title>असम में बाढ़ का कहर &amp; राहत</title>
    <link> https://paper.example/assam/flood-1?utm_source=rss </link>
    <pubDate>Fri, 04 Dec 2026 23:38:59 +0530</pubDate>
    <description>बाढ़ से 25 हजार लोग प्रभावित</description>
  </item>
  <item><title>No link here</title></item>
  <item><title>No date</title><link>https://paper.example/x/2</link></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom News</title>
  <entry><title>Landslide on NH-10</title><link href="https://atom.example/a/1"/>
    <updated>2026-12-03T10:00:00Z</updated></entry>
</feed>"""


def fetcher(web: FakeWeb) -> PoliteFetcher:
    clock = FakeClock()
    return PoliteFetcher(UA, opener=web, clock=clock, sleep=clock.sleep)


def test_an_rss_feed_gives_link_title_date_and_outlet():
    """S006-2.1: RSS items: URL, title (entities decoded, spaces collapsed), publication date (UTC), feed title."""
    web = FakeWeb({FEED: FakeResponse(RSS, content_type="application/rss+xml")})
    items = list_rss(RssSource("Paper", FEED), fetcher(web))
    assert items == [
        FeedItem("https://paper.example/assam/flood-1?utm_source=rss", "असम में बाढ़ का कहर & राहत", "Example Samachar",
                 date(2026, 12, 4)),          # 23:38 +05:30 is 18:08 UTC, the same day
        FeedItem("https://paper.example/x/2", "No date", "Example Samachar", None),
    ]


def test_an_atom_feed_is_read_too():
    """S006-2.1: Atom entries are items like RSS ones."""
    url = "https://atom.example/feed"
    web = FakeWeb({url: FakeResponse(ATOM, content_type="application/atom+xml")})
    assert list_rss(RssSource("Atom", url), fetcher(web)) == [
        FeedItem("https://atom.example/a/1", "Landslide on NH-10", "Atom News", date(2026, 12, 3))]


def test_a_feed_goes_through_robots_txt():
    """S006-2.1, S006-3.2: the feed itself is fetched politely; a forbidden feed is an error for the source."""
    web = FakeWeb({"https://paper.example/robots.txt": FakeResponse("User-agent: *\nDisallow: /", "text/plain")})
    with pytest.raises(Blocked):
        list_rss(RssSource("Paper", FEED), fetcher(web))
    assert FEED not in web.urls


def test_something_that_is_not_a_feed_is_an_error():
    """S006-2.2: an unreadable feed raises, so the source is recorded as failed."""
    web = FakeWeb({FEED: FakeResponse("<html><body>Subscribe!", content_type="text/html")})
    with pytest.raises(FeedError, match="not a readable feed"):
        list_rss(RssSource("Paper", FEED), fetcher(web))


def gdelt_answer(*articles: dict) -> FakeResponse:
    return FakeResponse(json.dumps({"articles": list(articles)}), content_type="application/json")


ARTICLE = {"url": "https://paper.example/hi/1", "url_mobile": "", "title": "बाढ़ से तबाही",
           "seendate": "20261202T053000Z", "socialimage": "", "domain": "paper.example", "language": "Hindi",
           "sourcecountry": "India"}


def gdelt_url(source: GdeltSource) -> str:
    params = {"query": source.query, "mode": "artlist", "format": "json", "sort": "datedesc",
              "maxrecords": source.max_records, "timespan": source.timespan}
    return f"{GDELT_URL}?{urllib.parse.urlencode(params)}"


def test_gdelt_gives_url_title_domain_and_date():
    """S006-2.1: GDELT article list, newest first, over the timespan: URL, title, domain as outlet, seen date."""
    source = GdeltSource("G", "flood sourcecountry:IN", "1d", 75)
    web = FakeWeb({gdelt_url(source): gdelt_answer(ARTICLE, {"title": "no url"})})
    clock = FakeClock()
    items = GdeltClient(UA, opener=web, clock=clock, sleep=clock.sleep)(source)
    assert items == [FeedItem("https://paper.example/hi/1", "बाढ़ से तबाही", "paper.example", date(2026, 12, 2))]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(web.urls[0]).query)
    assert query["mode"] == ["artlist"] and query["sort"] == ["datedesc"] and query["timespan"] == ["1d"]
    assert web.requests[0].get_header("User-agent") == UA


def test_gdelt_empty_answer_is_no_items():
    """S006-2.1: GDELT answers `{}` when nothing matches."""
    source = GdeltSource("G", "flood")
    web = FakeWeb({gdelt_url(source): FakeResponse("{}", content_type="application/json")})
    assert GdeltClient(UA, opener=web, sleep=FakeClock().sleep)(source) == []


def test_gdelt_text_instead_of_json_is_an_error_with_its_message():
    """S006-2.2: GDELT says what's wrong with a query in plain text, with HTTP 200."""
    source = GdeltSource("G", "a")
    web = FakeWeb({gdelt_url(source): FakeResponse("The specified phrase is too short.", content_type="text/html")})
    with pytest.raises(FeedError, match="GDELT answered: The specified phrase is too short"):
        GdeltClient(UA, opener=web, sleep=FakeClock().sleep)(source)


def test_gdelt_requests_are_5_seconds_apart():
    """S006-2.3: at least 5 s between two GDELT requests."""
    one, two = GdeltSource("A", "flood"), GdeltSource("B", "landslide")
    web = FakeWeb({gdelt_url(one): gdelt_answer(), gdelt_url(two): gdelt_answer()})
    clock = FakeClock()
    client = GdeltClient(UA, opener=web, clock=clock, sleep=clock.sleep)
    client(one)
    client(two)
    assert clock.sleeps == [5.0]


def test_gdelt_429_is_retried_after_10_then_20_seconds():
    """S006-2.3: a 429 or 5xx is retried, 3 attempts in all, waiting 10 s and then 20 s."""
    source = GdeltSource("G", "flood")
    web = FakeWeb({gdelt_url(source): [429, 503, gdelt_answer(ARTICLE)]})
    clock = FakeClock()
    assert len(GdeltClient(UA, opener=web, clock=clock, sleep=clock.sleep)(source)) == 1
    assert clock.sleeps == [10.0, 20.0]


def test_gdelt_gives_up_after_3_attempts():
    """S006-2.3: the third 429 reaches the caller (the source is recorded as failed)."""
    import urllib.error

    source = GdeltSource("G", "flood")
    web = FakeWeb({gdelt_url(source): 429})
    with pytest.raises(urllib.error.HTTPError) as raised:
        GdeltClient(UA, opener=web, sleep=FakeClock().sleep)(source)
    assert len(web.urls) == 3 and "gave up after 3 attempts" in raised.value.__notes__[0]


# ReliefWeb's documented answer shape (https://apidoc.reliefweb.int/read/response/), with the fields we ask for.
RW_REPORT = {"id": 1082221, "score": 1, "fields": {
    "title": "India: Floods in Assam - Situation Report No. 3", "url": "https://reliefweb.int/node/1082221",
    "body": "## Situation\n\nFloods in Dhemaji district have displaced 12,000 people.",
    "date": {"created": "2026-12-04T06:00:00+00:00", "original": "2026-12-03T00:00:00+00:00"},
    "source": [{"name": "Assam State Disaster Management Authority", "shortname": "ASDMA"}]}}


def reliefweb(answer, appname: str | None = "my-approved-app") -> tuple[ReliefWebClient, FakeWeb]:
    web = FakeWeb({f"{RELIEFWEB_URL}?appname={appname}": answer})
    return ReliefWebClient(appname, UA, opener=web, sleep=FakeClock().sleep), web


def test_reliefweb_reports_come_with_their_text():
    """S006-2.1, S006-4.1: newest reports first, filtered by country and query; the body is the text."""
    client, web = reliefweb(FakeResponse(json.dumps({"count": 1, "data": [RW_REPORT, {"fields": {}}]}),
                                         content_type="application/json"))
    items = client(ReliefWebSource("RW", "flood", ("IND",), 20))
    assert items == [FeedItem("https://reliefweb.int/node/1082221", "India: Floods in Assam - Situation Report No. 3",
                              "ASDMA", date(2026, 12, 3), RW_REPORT["fields"]["body"])]
    request = web.requests[0]
    sent = json.loads(request.data)
    assert request.get_method() == "POST"
    assert sent["filter"] == {"field": "primary_country.iso3", "value": ["IND"], "operator": "OR"}
    assert sent["query"] == {"value": "flood"} and sent["sort"] == ["date.created:desc"] and sent["limit"] == 20
    assert "body" in sent["fields"]["include"]


def test_reliefweb_without_an_app_name_is_skipped_without_a_request():
    """S006-2.4: no DT_RELIEFWEB_APPNAME -> SourceSkipped, with how to request one; nothing is sent."""
    client, web = reliefweb(FakeResponse("{}"), appname=None)
    with pytest.raises(SourceSkipped, match=r"DT_RELIEFWEB_APPNAME is not set.*apidoc.reliefweb.int"):
        client(ReliefWebSource("RW"))
    assert web.requests == []


def test_reliefweb_refusing_the_app_name_says_so():
    """S006-2.2: a 403 (app name not approved) is an error with a plain message."""
    client, _web = reliefweb(403)
    with pytest.raises(FeedError, match="may not be approved yet"):
        client(ReliefWebSource("RW"))


def test_listers_send_each_kind_to_its_client():
    """S006-2.1: RSS through the polite fetcher, GDELT and ReliefWeb through their API clients."""
    asked = []
    listers = Listers(fetcher(FakeWeb({FEED: FakeResponse(RSS, "application/rss+xml")})),
                      gdelt=lambda s: asked.append(s.name) or [], reliefweb=lambda s: asked.append(s.name) or [])
    assert len(listers(RssSource("Paper", FEED))) == 2
    listers(GdeltSource("G", "flood"))
    listers(ReliefWebSource("R"))
    assert asked == ["G", "R"]
