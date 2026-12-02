import io
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import FakeSearch, Sleeps, hit, http_error, make_event
from disaster_tracker.geocode import NominatimClient, RateLimiter, build_attempts, geocode_event


def test_attempt_order_and_no_country_fallback():
    """S001-6.1: place, search names, landmark, district, state, in that order. Never the country alone."""
    e = make_event(place="Tzeelim Bridge", search_names=["Kibbutz Ze'elim", "Tze'elim"],
                   landmark="Route 234", district="Southern District", state="Negev",
                   country="Israel", country_code="il")
    search = FakeSearch()                      # nothing found anywhere
    outcome = geocode_event(e, search)
    assert outcome.status == "not_found"
    assert [q for q, _ in search.calls] == [
        "Tzeelim Bridge", "Kibbutz Ze'elim", "Tze'elim", "Route 234", "Southern District", "Negev"]
    assert "Israel" not in [q for q, _ in search.calls]


def test_repeated_and_blank_queries_are_skipped():
    """S001-6.1: a query already tried is not sent again, and blank names are skipped."""
    e = make_event(place="Dhemaji", search_names=["Dhemaji", " ", "Dhemaji town"],
                   district="Dhemaji", state="Assam")
    assert [a.query for a in build_attempts(e)] == ["Dhemaji", "Dhemaji town", "Assam"]
    assert [a.precision for a in build_attempts(e)] == ["local", "local", "region"]


def test_streets_are_skipped_unless_searching_for_the_landmark():
    """S001-6.2: highway results are ignored for place names but accepted for the landmark itself."""
    street = hit(31.78, 35.21, cls="highway", typ="residential", osm_type="way", osm_id=9,
                 name="Tze'elim street, Jerusalem")
    village = hit(31.20, 34.53, cls="place", typ="village", osm_type="node", osm_id=10, name="Ze'elim")
    e = make_event(place="Tze'elim", search_names=["Kibbutz Ze'elim"], landmark="Route 234",
                   district=None, state=None, country="Israel", country_code="il")

    outcome = geocode_event(e, FakeSearch({"Tze'elim": [street, village]}))
    assert outcome.match.osm_id == 10, "the street in Jerusalem must be skipped"

    road = hit(31.1, 34.6, cls="highway", typ="primary", osm_type="way", osm_id=11, name="Route 234")
    landmark_only = make_event(place=None, search_names=[], landmark="Route 234", district=None, state=None)
    outcome = geocode_event(landmark_only, FakeSearch({"Route 234": [road]}))
    assert (outcome.status, outcome.match.precision, outcome.match.osm_id) == ("matched", "landmark", 11)


def test_searches_are_restricted_to_the_event_country():
    """S001-6.3: the event's country code goes with every search, and into Nominatim's countrycodes."""
    search = FakeSearch()
    geocode_event(make_event(country_code="in"), search)
    assert search.calls and all(cc == "in" for _, cc in search.calls)

    opened = []

    def opener(request, timeout):
        opened.append(request)
        return io.BytesIO(b"[]")

    NominatimClient("https://nominatim.example/search", "ua", limiter=RateLimiter(0), opener=opener)("Dhemaji", "IN")
    params = parse_qs(urlsplit(opened[0].full_url).query)
    assert params["countrycodes"] == ["in"]
    assert params["q"] == ["Dhemaji"]


def test_rate_limiter_leaves_a_second_between_requests():
    """S001-6.4: at least 1 second between the starts of two Nominatim requests."""
    now = [100.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(1.0, clock=lambda: now[0], sleep=sleep)
    limiter.wait()                       # first request: no wait
    now[0] += 0.3                        # next request comes 0.3 s later
    limiter.wait()
    assert slept == [pytest.approx(0.7)]
    now[0] += 5                          # a request long after the last: no wait
    limiter.wait()
    assert len(slept) == 1


def test_client_sends_user_agent_and_waits_between_calls():
    """S001-6.4: every request carries the configured User-Agent and goes through the rate limiter."""
    requests, waits = [], []

    class CountingLimiter(RateLimiter):
        def wait(self):
            waits.append(1)

    def opener(request, timeout):
        requests.append(request)
        return io.BytesIO(json.dumps([hit(1, 2)]).encode())

    client = NominatimClient("https://nominatim.example/search", "disaster-tracker/0.1 (test)",
                             limiter=CountingLimiter(), opener=opener)
    assert client("Dhemaji", None)[0]["lat"] == "1"
    client("Morigaon", None)
    assert len(waits) == 2
    assert all(r.get_header("User-agent") == "disaster-tracker/0.1 (test)" for r in requests)
    assert "countrycodes" not in parse_qs(urlsplit(requests[0].full_url).query)


def test_statuses_matched_not_found_and_error():
    """S001-6.5: geocoding ends with exactly one of matched, not_found or error, and never raises."""
    e = make_event()
    assert geocode_event(e, FakeSearch({"Dhemaji": [hit(27.48, 94.58)]})).status == "matched"
    assert geocode_event(e, FakeSearch()).status == "not_found"

    failing = FakeSearch(fail_on={"Dhemaji"})
    outcome = geocode_event(e, failing)
    assert outcome.status == "error"
    assert "Nominatim unreachable" in outcome.error and "Dhemaji" in outcome.error
    assert len(failing.calls) == 1, "after an error, no further queries (as in the legacy script)"


def test_a_match_keeps_everything_needed_to_check_it():
    """S001-6.6: lat, lon, precision, matched query, OSM class/type, OSM object and display name."""
    e = make_event(place=None, search_names=[], district="Dima Hasao")
    outcome = geocode_event(e, FakeSearch({"Dima Hasao": [
        hit(25.5, 93.0, cls="boundary", typ="administrative", osm_type="relation", osm_id=1234,
            name="Dima Hasao, Assam, India")]}))
    m = outcome.match
    assert (m.lat, m.lon) == (25.5, 93.0)
    assert m.precision == "district"
    assert m.query == "Dima Hasao"
    assert (m.feature_class, m.feature_type) == ("boundary", "administrative")
    assert (m.osm_type, m.osm_id) == ("relation", 1234)
    assert m.display_name == "Dima Hasao, Assam, India"
    assert m.geocoded_from == "Dima Hasao -> boundary/administrative"


# ------------------------------------------------------------ spec 002: retries ----

def flaky_opener(*failures: BaseException, answer: list | None = None):
    """An opener that raises each failure in turn, then returns `answer`. Records every request."""
    pending = list(failures)
    requests: list = []

    def opener(request, timeout):
        requests.append(request)
        if pending:
            raise pending.pop(0)
        return io.BytesIO(json.dumps(answer if answer is not None else [hit(1, 2)]).encode())

    return opener, requests


def test_nominatim_retries_keep_the_rate_limit_and_user_agent():
    """S002-1.3: 503 then 429 then success: 3 requests, waits of 2 s and 4 s, each one rate-limited and identified."""
    limiter_waits = []

    class CountingLimiter(RateLimiter):
        def wait(self):
            limiter_waits.append(1)

    opener, requests = flaky_opener(http_error(503), http_error(429))
    sleeps = Sleeps()
    client = NominatimClient("https://nominatim.example/search", "disaster-tracker/0.1 (test)",
                             limiter=CountingLimiter(), opener=opener, sleep=sleeps)
    assert client("Dhemaji", "in")[0]["lat"] == "1"
    assert len(requests) == 3 and len(limiter_waits) == 3
    assert sleeps == [2, 4]
    assert all(r.get_header("User-agent") == "disaster-tracker/0.1 (test)" for r in requests)


def test_nominatim_403_is_not_retried():
    """S002-1.3: 403 is how Nominatim blocks a client; asking again would make it worse."""
    opener, requests = flaky_opener(http_error(403))
    sleeps = Sleeps()
    client = NominatimClient("https://nominatim.example/search", "ua", limiter=RateLimiter(0), opener=opener,
                             sleep=sleeps)
    with pytest.raises(Exception, match="403"):
        client("Dhemaji", None)
    assert len(requests) == 1 and sleeps == []


def test_geocode_error_says_how_many_attempts_were_made():
    """S002-1.6: when every attempt fails, the stored geocode error names the last error and the attempt count."""
    opener, requests = flaky_opener(http_error(503), http_error(503), http_error(502))
    client = NominatimClient("https://nominatim.example/search", "ua", limiter=RateLimiter(0), opener=opener,
                             sleep=Sleeps())
    outcome = geocode_event(make_event(search_names=[], district=None, state=None), client)
    assert outcome.status == "error"
    assert len(requests) == 3
    assert "HTTPError" in outcome.error and "502" in outcome.error
    assert outcome.error.endswith("(gave up after 3 attempts)")
