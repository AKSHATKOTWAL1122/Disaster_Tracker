"""What each source lists: RSS/Atom feeds, the GDELT DOC 2.0 API, the ReliefWeb v2 API (spec 006, R2; design §5).

    Listers(fetcher, gdelt, reliefweb)(source) -> list[FeedItem]
        raises SourceSkipped   the source can't be asked this run (ReliefWeb without an app name)
               anything else   the listing failed; `dtrack fetch` records it and goes on (S006-2.2)

Feeds are downloaded through the PoliteFetcher (robots.txt, delays). GDELT and ReliefWeb are APIs
with their own terms, so each has its own client, rate limit and retries, like Nominatim.
"""

from __future__ import annotations

import email.utils
import io
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import quote, urlencode

from disaster_tracker.geocode import RateLimiter
from disaster_tracker.retry import NOMINATIM_RETRY, RetryPolicy, call_with_retry, is_transient_http_error
from disaster_tracker.sources import GdeltSource, ReliefWebSource, RssSource, Source
from disaster_tracker.web import PoliteFetcher

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_INTERVAL = 5.0                                        # "one request every 5 seconds" (S006-2.3)
GDELT_RETRY = RetryPolicy(max_attempts=3, base_delay=10.0)  # waits 10 s, then 20 s
GDELT_TIMEOUT = 90.0                                        # its replies took 12–26 s (design §2)
RELIEFWEB_URL = "https://api.reliefweb.int/v2/reports"
RELIEFWEB_FORM = "https://apidoc.reliefweb.int/#appname"
API_TIMEOUT = 60.0


@dataclass(frozen=True)
class FeedItem:
    url: str
    title: str | None = None
    outlet: str | None = None
    published_on: date | None = None
    text: str | None = None              # a ReliefWeb report's body; others are downloaded (S006-4.1)


class SourceSkipped(Exception):
    """The source can't be asked this run, and that is expected: say why, don't count it as a failure."""


class FeedError(Exception):
    """The source answered, but the answer can't be used."""


def _clean(value: Any) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    return text or None


# --------------------------------------------------------------------------- RSS ----

def entry_date(entry: Any) -> date | None:
    """An entry's publication date in the publisher's own time zone (S010-4.1; spec 010 design §6).

    feedparser's `published_parsed` is in UTC: an Indian article of 01:30 IST on the 5th would be dated the
    4th, and its "today" with it. So the raw string is read first, at its own offset.
    """
    for key in ("published", "updated"):
        raw = (entry.get(key) or "").strip()
        if not raw:
            continue
        try:
            return email.utils.parsedate_to_datetime(raw).date()    # RFC 822 (RSS); "-0000": as written
        except (TypeError, ValueError, IndexError):
            pass
        try:
            return datetime.fromisoformat(raw).date()                # ISO 8601 (Atom), at its own offset
        except ValueError:
            pass
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")    # another format: feedparser's UTC
    return date(stamp.tm_year, stamp.tm_mon, stamp.tm_mday) if stamp else None


def list_rss(source: RssSource, fetcher: PoliteFetcher) -> list[FeedItem]:
    """The feed's entries: link, title, date (the publisher's), and the feed's title as the outlet."""
    import feedparser

    page = fetcher.get(source.url, kind="feed")
    parsed = feedparser.parse(io.BytesIO(page.body))          # a stream: feedparser never fetches anything itself
    if not parsed.entries and parsed.bozo:
        raise FeedError(f"not a readable feed ({type(parsed.bozo_exception).__name__}: {parsed.bozo_exception})")
    outlet = _clean(parsed.feed.get("title"))
    items = []
    for entry in parsed.entries:
        link = (entry.get("link") or "").strip()
        if not link:
            continue
        items.append(FeedItem(link, _clean(entry.get("title")), outlet, entry_date(entry)))
    return items


# ------------------------------------------------------------------------- GDELT ----

class GdeltClient:
    """The DOC 2.0 API in article-list mode. One request every 5 s; 429 and 5xx retried with long waits."""

    def __init__(self, user_agent: str, *, opener: Callable[..., Any] = urllib.request.urlopen,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] | None = None,
                 url: str = GDELT_URL, timeout: float = GDELT_TIMEOUT, retry: RetryPolicy = GDELT_RETRY):
        self.user_agent = user_agent
        self.url = url
        self._opener = opener
        self._limiter = RateLimiter(GDELT_INTERVAL, clock=clock, sleep=sleep)
        self._sleep = sleep
        self._timeout = timeout
        self._retry = retry

    def __call__(self, source: GdeltSource) -> list[FeedItem]:
        params = {"query": source.query, "mode": "artlist", "format": "json", "sort": "datedesc",
                  "maxrecords": source.max_records, "timespan": source.timespan}
        request = urllib.request.Request(f"{self.url}?{urlencode(params)}", headers={"User-Agent": self.user_agent})

        def attempt(_number: int) -> bytes:
            self._limiter.wait()
            with self._opener(request, timeout=self._timeout) as response:
                return response.read()

        body = call_with_retry(attempt, policy=self._retry, is_transient=is_transient_http_error, sleep=self._sleep)
        text = body.decode("utf-8", errors="replace").strip()
        if not text.startswith("{"):
            # GDELT answers a query it can't run with HTTP 200 and a sentence (design §5).
            raise FeedError(f"GDELT answered: {' '.join(text.split())[:300] or '(nothing)'}")
        try:
            articles = json.loads(text).get("articles") or []
        except json.JSONDecodeError as err:
            raise FeedError(f"GDELT's answer is not valid JSON ({err.msg})") from err
        return [FeedItem(a["url"], _clean(a.get("title")), _clean(a.get("domain")), _seen_date(a.get("seendate")))
                for a in articles if isinstance(a, dict) and a.get("url")]


def _seen_date(value: Any) -> date | None:
    """`20261202T053000Z` -> 2026-12-02 (UTC)."""
    try:
        return datetime.strptime(str(value)[:8], "%Y%m%d").date()
    except ValueError:
        return None


# --------------------------------------------------------------------- ReliefWeb ----

RELIEFWEB_FIELDS = ["title", "url", "body", "date.original", "date.created", "source.shortname", "source.name"]


class ReliefWebClient:
    """The v2 reports API. Needs an app name ReliefWeb approved (S006-2.4); the report's body is its text."""

    def __init__(self, appname: str | None, user_agent: str, *, opener: Callable[..., Any] = urllib.request.urlopen,
                 sleep: Callable[[float], None] | None = None, url: str = RELIEFWEB_URL,
                 timeout: float = API_TIMEOUT, retry: RetryPolicy = NOMINATIM_RETRY):
        self.appname = appname
        self.user_agent = user_agent
        self.url = url
        self._opener = opener
        self._sleep = sleep
        self._timeout = timeout
        self._retry = retry

    def __call__(self, source: ReliefWebSource) -> list[FeedItem]:
        if not self.appname:
            raise SourceSkipped(f"DT_RELIEFWEB_APPNAME is not set. Request an app name at {RELIEFWEB_FORM} "
                                "and put it in .env")
        payload: dict[str, Any] = {"limit": source.limit, "sort": ["date.created:desc"], "slim": 1,
                                   "fields": {"include": RELIEFWEB_FIELDS}}
        if source.countries:
            payload["filter"] = {"field": "primary_country.iso3", "value": list(source.countries), "operator": "OR"}
        if source.query:
            payload["query"] = {"value": source.query}
        request = urllib.request.Request(
            f"{self.url}?appname={quote(self.appname)}", data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"User-Agent": self.user_agent, "Content-Type": "application/json"})

        def attempt(_number: int) -> Any:
            with self._opener(request, timeout=self._timeout) as response:
                return json.load(response)

        try:
            answer = call_with_retry(attempt, policy=self._retry, is_transient=is_transient_http_error,
                                     sleep=self._sleep)
        except urllib.error.HTTPError as err:
            if err.code == 403:
                raise FeedError(f"ReliefWeb refused the app name {self.appname!r} (HTTP 403): it may not be "
                                "approved yet") from err
            raise
        except json.JSONDecodeError as err:
            raise FeedError(f"ReliefWeb's answer is not valid JSON ({err.msg})") from err
        if not isinstance(answer, dict) or not isinstance(answer.get("data"), list):
            raise FeedError("ReliefWeb's answer has no 'data' list")
        return [item for report in answer["data"] if (item := _report(report)) is not None]


def _report(report: Any) -> FeedItem | None:
    fields = report.get("fields") if isinstance(report, dict) else None
    if not isinstance(fields, dict) or not fields.get("url"):
        return None
    dates = fields.get("date") or {}
    published = None
    for key in ("original", "created"):
        if dates.get(key):
            try:
                published = datetime.fromisoformat(dates[key]).date()
                break
            except ValueError:
                continue
    sources = fields.get("source") or []
    first = sources[0] if sources and isinstance(sources[0], dict) else {}
    return FeedItem(fields["url"], _clean(fields.get("title")), _clean(first.get("shortname") or first.get("name")),
                    published, fields.get("body") or None)


# ----------------------------------------------------------------------- dispatch ----

@dataclass
class Listers:
    """`dtrack fetch` asks each source through this. Tests give fakes for each kind (rule 10)."""

    fetcher: PoliteFetcher
    gdelt: Callable[[GdeltSource], list[FeedItem]]
    reliefweb: Callable[[ReliefWebSource], list[FeedItem]]

    def __call__(self, source: Source) -> list[FeedItem]:
        if isinstance(source, RssSource):
            return list_rss(source, self.fetcher)
        if isinstance(source, GdeltSource):
            return self.gdelt(source)
        return self.reliefweb(source)
