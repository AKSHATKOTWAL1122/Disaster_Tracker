"""Spec 006, R3: fetching pages and feeds politely (robots.txt, delays, retries, limits)."""

import pytest

from conftest import FakeClock, FakeResponse, FakeWeb
from disaster_tracker.config import load_settings
from disaster_tracker.web import MAX_BYTES, Blocked, NotArticle, PoliteFetcher, RobotsUnavailable

UA = "disaster-tracker/0.1 (test)"
ARTICLE = "https://news.example/assam/flood-1"
ROBOTS = "https://news.example/robots.txt"


def fetcher(web: FakeWeb, clock: FakeClock | None = None) -> PoliteFetcher:
    clock = clock or FakeClock()
    return PoliteFetcher(UA, opener=web, clock=clock, sleep=clock.sleep)


def robots(text: str) -> FakeResponse:
    return FakeResponse(text, content_type="text/plain")


def test_robots_txt_is_fetched_with_our_user_agent_once_per_site():
    """S006-3.2: robots.txt is read with the tool's own user agent, once per site per run."""
    web = FakeWeb({ROBOTS: robots("User-agent: *\nAllow: /\n"), ARTICLE: FakeResponse("<p>x</p>"),
                   ARTICLE + "?b": FakeResponse("<p>y</p>")})
    f = fetcher(web)
    f.get(ARTICLE)
    f.get(ARTICLE + "?b")
    assert web.urls == [ROBOTS, ARTICLE, ARTICLE + "?b"]
    assert all(r.get_header("User-agent") == UA for r in web.requests)


def test_a_page_robots_txt_forbids_is_blocked_and_not_downloaded():
    """S006-3.2: an item the rules forbid is Blocked, with no download."""
    web = FakeWeb({ROBOTS: robots("User-agent: *\nDisallow: /assam/\n")})
    with pytest.raises(Blocked, match="robots.txt disallows it"):
        fetcher(web).get(ARTICLE)
    assert web.urls == [ROBOTS]


def test_rules_for_our_name_apply_to_us():
    """S006-3.2: a group for `disaster-tracker` (the user agent's product token) applies to us."""
    web = FakeWeb({ROBOTS: robots("User-agent: disaster-tracker\nDisallow: /\n\nUser-agent: *\nAllow: /\n")})
    with pytest.raises(Blocked):
        fetcher(web).get(ARTICLE)


def test_rules_for_other_bots_dont_apply_to_us():
    """S006-3.2: GPTBot's or another crawler's Disallow doesn't stop us."""
    web = FakeWeb({ROBOTS: robots("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"),
                   ARTICLE: FakeResponse("<p>x</p>")})
    assert fetcher(web).get(ARTICLE).body == b"<p>x</p>"


@pytest.mark.parametrize("status", [404, 410])
def test_no_robots_txt_means_everything_is_allowed(status):
    """S006-3.2: a 404 or 410 for robots.txt allows everything."""
    web = FakeWeb({ROBOTS: status, ARTICLE: FakeResponse("<p>x</p>")})
    assert fetcher(web).get(ARTICLE).body == b"<p>x</p>"


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_robots_txt_means_nothing_is_allowed(status):
    """S006-3.2: 401 or 403 for robots.txt forbids the whole site (design D3)."""
    web = FakeWeb({ROBOTS: status, ARTICLE: FakeResponse("<p>x</p>")})
    with pytest.raises(Blocked):
        fetcher(web).get(ARTICLE)
    assert ARTICLE not in web.urls


@pytest.mark.parametrize("failure", [500, 503, ConnectionResetError("reset")])
def test_an_unreadable_robots_txt_leaves_the_site_for_the_next_run(failure):
    """S006-3.2: any other failure (after retries) -> RobotsUnavailable, remembered for the run; no page fetched."""
    web = FakeWeb({ROBOTS: failure})
    f = fetcher(web)
    with pytest.raises(RobotsUnavailable):
        f.get(ARTICLE)
    tried = len(web.urls)
    with pytest.raises(RobotsUnavailable):
        f.get(ARTICLE + "?again")
    assert len(web.urls) == tried and ARTICLE not in web.urls


def test_two_seconds_between_requests_to_one_site_and_none_across_sites():
    """S006-3.3: at least 2 s between requests to the same site; other sites don't wait for it."""
    other = "https://paper.example/x"
    web = FakeWeb({ARTICLE: FakeResponse("a"), ARTICLE + "2": FakeResponse("b"), other: FakeResponse("c")})
    clock = FakeClock()
    f = fetcher(web, clock)
    f.get(ARTICLE)                       # robots (404) then the page: 2 s apart
    f.get(other)                         # another site: its robots, no wait for news.example
    assert clock.sleeps == [2.0, 2.0]        # news.example's page after its robots.txt; paper.example's likewise
    f.get(ARTICLE + "2")                     # 2 s have passed since news.example's last request: no wait
    assert clock.sleeps == [2.0, 2.0]
    f.get(ARTICLE + "2")                     # straight after: waits
    assert clock.sleeps == [2.0, 2.0, 2.0]


def test_a_longer_crawl_delay_is_obeyed():
    """S006-3.3: the site's Crawl-delay, when longer than 2 s, sets the wait."""
    web = FakeWeb({ROBOTS: robots("User-agent: *\nCrawl-delay: 10\nAllow: /\n"),
                   ARTICLE: FakeResponse("a"), ARTICLE + "2": FakeResponse("b")})
    clock = FakeClock()
    f = fetcher(web, clock)
    f.get(ARTICLE)                       # 10 s after robots.txt
    f.get(ARTICLE + "2")                 # 10 s after the first page
    assert clock.sleeps == [10.0, 10.0]


def test_transient_errors_are_retried_like_nominatim():
    """S006-3.3: 429, 5xx and network errors are retried (3 attempts, waiting 2 s then 4 s)."""
    web = FakeWeb({ARTICLE: [503, TimeoutError("slow"), FakeResponse("ok")]})
    clock = FakeClock()
    assert fetcher(web, clock).get(ARTICLE).body == b"ok"
    assert web.urls.count(ARTICLE) == 3


def test_a_page_that_keeps_failing_raises_its_error():
    """S006-3.3: after the last attempt the error reaches the caller, which records the item as failed."""
    import urllib.error

    web = FakeWeb({ARTICLE: 500})
    with pytest.raises(urllib.error.HTTPError, match="500"):
        fetcher(web).get(ARTICLE)


@pytest.mark.parametrize("status", [401, 403])
def test_a_page_the_site_refuses_is_blocked_and_not_retried(status):
    """S006-3.3: a 401 or 403 page answer gives Blocked, after one request."""
    web = FakeWeb({ARTICLE: status})
    with pytest.raises(Blocked, match=f"HTTP {status}"):
        fetcher(web).get(ARTICLE)
    assert web.urls.count(ARTICLE) == 1


def test_the_user_agent_defaults_to_the_nominatim_one():
    """S006-3.3: DT_FETCH_USER_AGENT, else DT_NOMINATIM_USER_AGENT, else the built-in default."""
    assert load_settings(env={}).fetch_user_agent == load_settings(env={}).nominatim_user_agent
    assert load_settings(env={"DT_NOMINATIM_USER_AGENT": "me (a@b.org)"}).fetch_user_agent == "me (a@b.org)"
    assert load_settings(env={"DT_NOMINATIM_USER_AGENT": "me", "DT_FETCH_USER_AGENT": "fetcher"}).fetch_user_agent \
        == "fetcher"


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_page_is_not_an_article(status):
    """S006-3.4: 404 and 410 -> NotArticle, not retried."""
    web = FakeWeb({ARTICLE: status})
    with pytest.raises(NotArticle, match=str(status)):
        fetcher(web).get(ARTICLE)
    assert web.urls.count(ARTICLE) == 1


def test_a_pdf_is_not_an_article_but_a_feed_may_be_any_type():
    """S006-3.4: a page must be HTML; a feed is accepted whatever its declared type."""
    web = FakeWeb({ARTICLE: FakeResponse(b"%PDF", content_type="application/pdf"),
                   "https://news.example/rss": FakeResponse("<rss/>", content_type="text/html")})
    f = fetcher(web)
    with pytest.raises(NotArticle, match="application/pdf"):
        f.get(ARTICLE)
    assert f.get("https://news.example/rss", kind="feed").body == b"<rss/>"


def test_a_page_larger_than_5_mb_is_not_an_article():
    """S006-3.4: more than 5 MB, by Content-Length or by what was read -> NotArticle."""
    big = b"x" * (MAX_BYTES + 1)
    web = FakeWeb({ARTICLE: FakeResponse(big), ARTICLE + "?h": FakeResponse(b"x", headers={
        "Content-Length": str(MAX_BYTES + 1)})})
    f = fetcher(web)
    with pytest.raises(NotArticle, match="larger than 5 MB"):
        f.get(ARTICLE)
    with pytest.raises(NotArticle, match="larger than 5 MB"):
        f.get(ARTICLE + "?h")


def test_the_final_url_after_redirects_is_kept():
    """S006-3.2: Page.final_url is where the redirects ended."""
    web = FakeWeb({ARTICLE: FakeResponse("x", final_url="https://news.example/assam/flood-1.html")})
    page = fetcher(web).get(ARTICLE)
    assert (page.url, page.final_url, page.content_type) == (ARTICLE, "https://news.example/assam/flood-1.html",
                                                              "text/html")
