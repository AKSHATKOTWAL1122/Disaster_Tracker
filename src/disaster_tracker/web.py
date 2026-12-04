"""Downloading news pages and feeds politely (spec 006, R3; design §6). Constitution rule 9.

    PoliteFetcher(user_agent).get(url, kind="page" | "feed") -> Page
        raises Blocked            robots.txt forbids it, or the site answered 401/403
               NotArticle         404/410, not HTML, larger than 5 MB
               RobotsUnavailable  the site's robots.txt couldn't be read: try the site again next run
               anything else      after retries (S002-1.3): the item failed

robots.txt is fetched by us, with our own user agent. urllib.robotparser's own fetch sends
`Python-urllib`, which some sites' firewalls answer with 403, and robotparser then forbids the
whole site (design §2). APIs with their own terms (GDELT, ReliefWeb) don't go through here.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, NoReturn
from urllib.parse import urlsplit

from disaster_tracker.geocode import RateLimiter
from disaster_tracker.retry import NOMINATIM_RETRY, RetryPolicy, call_with_retry, is_transient_http_error

MIN_DELAY = 2.0                      # seconds between two requests to one site (S006-3.3)
MAX_BYTES = 5 * 1024 * 1024          # a bigger page is not a news article (S006-3.4)
MAX_ROBOTS_BYTES = 512 * 1024        # RFC 9309: parse at least 500 KiB
TIMEOUT = 30.0
PAGE_TYPES = ("text/html", "application/xhtml+xml")
ACCEPT = {
    "page": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
    "feed": "application/rss+xml,application/atom+xml,application/xml;q=0.9,text/xml;q=0.9,*/*;q=0.5",
}

Kind = Literal["page", "feed"]


class Blocked(Exception):
    """The site doesn't want us to fetch this: robots.txt, or a 401/403 answer."""


class NotArticle(Exception):
    """What's at the URL is not a news page we can read: gone, not HTML, or too big."""


class RobotsUnavailable(Exception):
    """The site's robots.txt couldn't be read (a server or network error). Try the site again next run."""


@dataclass(frozen=True)
class Page:
    url: str
    final_url: str                   # after redirects
    body: bytes
    content_type: str | None = None


def site_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


class PoliteFetcher:
    """GETs pages and feeds: robots.txt obeyed, one request per site every 2 s or its Crawl-delay, retries."""

    def __init__(self, user_agent: str, *, opener: Callable[..., Any] = urllib.request.urlopen,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] | None = None,
                 timeout: float = TIMEOUT, retry: RetryPolicy = NOMINATIM_RETRY, min_delay: float = MIN_DELAY):
        self.user_agent = user_agent
        self._opener = opener
        self._clock = clock
        self._sleep = sleep
        self._timeout = timeout
        self._retry = retry
        self._min_delay = min_delay
        self._limiters: dict[str, RateLimiter] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | RobotsUnavailable] = {}

    def get(self, url: str, *, kind: Kind = "page") -> Page:
        site = site_of(url)
        robots = self.robots(site)
        if not robots.can_fetch(self.user_agent, url):
            raise Blocked("robots.txt disallows it")
        try:
            final_url, content_type, body = self._fetch(url, kind)
        except urllib.error.HTTPError as err:
            if err.code in (401, 403):
                raise Blocked(f"the site refused the request (HTTP {err.code})") from err
            if err.code in (404, 410):
                raise NotArticle(f"HTTP {err.code}: the page is gone") from err
            raise
        if kind == "page" and content_type and content_type not in PAGE_TYPES:
            raise NotArticle(f"not a web page ({content_type})")
        return Page(url, final_url, body, content_type)

    def robots(self, site: str) -> urllib.robotparser.RobotFileParser:
        """The site's rules, read once per run (S006-3.2). Raises RobotsUnavailable."""
        known = self._robots.get(site)
        if isinstance(known, RobotsUnavailable):
            raise known
        if known is not None:
            return known
        rules = urllib.robotparser.RobotFileParser(f"{site}/robots.txt")
        try:
            _final, _type, body = self._fetch(f"{site}/robots.txt", "robots", limit=MAX_ROBOTS_BYTES, cut=True)
            rules.parse(body.decode("utf-8", errors="replace").splitlines())
        except urllib.error.HTTPError as err:
            if err.code in (404, 410):
                rules.allow_all = True
            elif err.code in (401, 403):
                rules.disallow_all = True            # design D3: stricter than RFC 9309
            else:
                return self._unavailable(site, f"HTTP {err.code}")
        except Exception as err:  # network failure after retries: don't guess, come back next run
            return self._unavailable(site, f"{type(err).__name__}: {err}")
        self._robots[site] = rules
        if (delay := rules.crawl_delay(self.user_agent)) is not None:
            self._limiter(site).min_interval = max(self._min_delay, float(delay))
        return rules

    def _unavailable(self, site: str, reason: str) -> NoReturn:
        problem = RobotsUnavailable(f"{site}/robots.txt could not be read ({reason}); the site is tried again next run")
        self._robots[site] = problem
        raise problem

    def _limiter(self, site: str) -> RateLimiter:
        if site not in self._limiters:
            self._limiters[site] = RateLimiter(self._min_delay, clock=self._clock, sleep=self._sleep)
        return self._limiters[site]

    def _fetch(self, url: str, kind: str, *, limit: int = MAX_BYTES,
               cut: bool = False) -> tuple[str, str | None, bytes]:
        """(final URL, content type, body). Waits for the site's turn before every attempt."""
        headers = {"User-Agent": self.user_agent, "Accept": ACCEPT.get(kind, "text/plain,*/*;q=0.5")}
        request = urllib.request.Request(url, headers=headers)
        limiter = self._limiter(site_of(url))

        def attempt(_number: int) -> tuple[str, str | None, bytes]:
            limiter.wait()
            with self._opener(request, timeout=self._timeout) as response:
                content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower() or None
                length = response.headers.get("Content-Length")
                if not cut and length and length.isdigit() and int(length) > limit:
                    raise NotArticle(f"larger than {limit // (1024 * 1024)} MB")
                body = response.read(limit + 1)
                if len(body) > limit:
                    if not cut:
                        raise NotArticle(f"larger than {limit // (1024 * 1024)} MB")
                    body = body[:limit]
                return response.geturl() or url, content_type, body

        return call_with_retry(attempt, policy=self._retry, is_transient=is_transient_http_error, sleep=self._sleep)
