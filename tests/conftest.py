"""Shared fakes and guards. The offline suite never touches the network or a real API key."""

from __future__ import annotations

import email.message
import itertools
import os
import socket
import time
import urllib.error
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import make_url

from disaster_tracker.db import init_db, make_engine, session_factory
from disaster_tracker.extract import Extraction
from disaster_tracker.schema import DisasterEvent

FIXTURES = Path(__file__).parent / "fixtures"
ASSAM_TEXT = (FIXTURES / "assam_sample.txt").read_text(encoding="utf-8")

# Spec 007, S007-6.1: a PostgreSQL server the tests may create a database on, e.g.
#   DT_TEST_POSTGRES=postgresql://localhost/postgres uv run pytest
# Read now: the autouse fixture below removes every DT_* variable from each test's environment.
POSTGRES = os.environ.get("DT_TEST_POSTGRES") or None
# psycopg looks the server's host name up in Python (socket.getaddrinfo) before libpq connects in C, so the
# network block lets that one name through. A socket path (host=/tmp) needs no lookup.
POSTGRES_HOST = make_url(POSTGRES).host if POSTGRES else None
_real_getaddrinfo = socket.getaddrinfo
# Streamlit's test runner waits for the page's thread with time.sleep(0.001); the dashboard page tests allow it
# (spec 008). Our own code still gets a fake sleep everywhere.
REAL_SLEEP = time.sleep


class NetworkBlocked(RuntimeError):
    pass


class RealSleepBlocked(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def offline_and_keyless(request, monkeypatch, tmp_path):
    """Every offline test: no sockets, no API key, no DT_* settings, no real waiting, cwd = a temp folder.

    The temp cwd also means load_settings() can't find the project's real .env. Retries and the
    rate limiter must be given a fake sleep; a real time.sleep fails the test (spec 002).
    """
    if request.node.get_closest_marker("live"):
        return

    def blocked(*_args: Any, **_kwargs: Any):
        raise NetworkBlocked("an offline test tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    def lookup(host: Any, *args: Any, **kwargs: Any):
        if POSTGRES_HOST is not None and host == POSTGRES_HOST:
            return _real_getaddrinfo(host, *args, **kwargs)              # the test PostgreSQL server (S007-6.1)
        raise NetworkBlocked("an offline test tried to use the network (a host name lookup)")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)

    def no_real_sleep(seconds: float) -> None:
        raise RealSleepBlocked(f"an offline test tried to really sleep {seconds} s; inject a fake sleep")

    monkeypatch.setattr(time, "sleep", no_real_sleep)
    for name in list(os.environ):
        if name in ("GOOGLE_API_KEY", "GEMINI_API_KEY") or name.startswith("DT_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


# ---------------------------------------------------------------- fakes ----

class FakeExtractor:
    """Returns canned events and records every text it was asked about, and the publication date sent."""

    def __init__(self, events: list[DisasterEvent], model: str = "fake-gemini-001"):
        self.events = events
        self.model = model
        self.calls: list[str] = []
        self.dates: list[date | None] = []

    def extract(self, text: str, published_on: date | None = None) -> Extraction:
        self.calls.append(text)
        self.dates.append(published_on)
        return Extraction(events=list(self.events), model=self.model)


class FailingExtractor:
    def __init__(self, error: Exception | None = None):
        self.error = error or TimeoutError("Gemini did not answer")
        self.calls: list[str] = []

    def extract(self, text: str, published_on: date | None = None) -> Extraction:
        self.calls.append(text)
        raise self.error


class Sleeps(list):
    """A fake sleep: records how long it was asked to wait instead of waiting."""

    def __call__(self, seconds: float) -> None:
        self.append(seconds)


class FakeSearch:
    """A SearchFn: canned Nominatim hits per query; records (query, country_code) calls."""

    def __init__(self, hits: dict[str, list[dict]] | None = None, fail_on: set[str] | None = None):
        self.hits = hits or {}
        self.fail_on = fail_on or set()
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, query: str, country_code: str | None) -> list[dict]:
        self.calls.append((query, country_code))
        if query in self.fail_on:
            raise OSError("Nominatim unreachable")
        return self.hits.get(query, [])


# ------------------------------------------------------- real error objects ----

def google_error(code: int, retry_delay: str | None = None) -> Exception:
    """The exception langchain-google-genai really raises for an HTTP error from Gemini."""
    details = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}] if retry_delay else []
    body = {"error": {"code": code, "message": "problem", "status": "STATUS", "details": details}}
    from google.genai.errors import ClientError, ServerError
    from langchain_google_genai.chat_models import _handle_client_error, _handle_server_error

    try:
        if code >= 500:
            _handle_server_error(ServerError(code, body))
        else:
            _handle_client_error(ClientError(code, body), {"model": "gemini-3.1-flash-lite"})
    except Exception as err:   # the library always raises; we want the object
        return err
    raise AssertionError("the library did not raise")


def http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://nominatim.example/search", code, "status", headers, None)


def hit(lat: float, lon: float, *, cls: str = "boundary", typ: str = "administrative",
        osm_type: str = "relation", osm_id: int = 1, name: str = "Somewhere") -> dict:
    """A Nominatim search result as the API returns it (lat/lon are strings)."""
    return {"lat": str(lat), "lon": str(lon), "class": cls, "type": typ,
            "osm_type": osm_type, "osm_id": osm_id, "display_name": name}


def make_event(**overrides: Any) -> DisasterEvent:
    fields: dict[str, Any] = dict(
        event_type="flood", place="Dhemaji", district="Dhemaji", state="Assam", country="India",
        country_code="in", date="2025-07-04", deaths=6, displaced=12000, is_current_event=True,
        summary="Floods in Dhemaji killed 6 and moved 12,000 to relief camps.",
    )
    fields.update(overrides)
    return DisasterEvent(**fields)


# The Assam sample's events are of July 2025. Tests that ingest them and aren't about dates pass this as
# the publication date, so the old-date check (spec 010) has nothing to say about them.
ASSAM_PUBLISHED = date(2025, 7, 5)

# What a correct extraction of the Assam sample looks like (from the legacy script's notes).
ASSAM_EVENTS = [
    make_event(),
    make_event(place="Morigaon", district="Morigaon", deaths=None, displaced=8500,
               landmark="Brahmaputra", summary="Brahmaputra floods displaced about 8,500 in Morigaon."),
    make_event(event_type="landslide", place="Haflong", district="Dima Hasao", date="2025-07-03",
               deaths=3, displaced=None, summary="A landslide near Haflong killed 3."),
]

ASSAM_HITS = {
    "Dhemaji": [hit(27.48, 94.58, osm_id=101, name="Dhemaji, Assam, India")],
    "Morigaon": [hit(26.25, 92.34, osm_id=102, name="Morigaon, Assam, India")],
    "Haflong": [hit(25.17, 93.02, cls="place", typ="town", osm_type="node", osm_id=103,
                    name="Haflong, Dima Hasao, Assam, India")],
}


@pytest.fixture(autouse=True)
def postgres_only(request):
    """Tests marked `postgres` need DT_TEST_POSTGRES (S007-6.1); without it they are skipped."""
    if request.node.get_closest_marker("postgres") and POSTGRES is None:
        pytest.skip("needs a PostgreSQL server: set DT_TEST_POSTGRES=postgresql://localhost/postgres")


def postgres_admin():
    """An engine on DT_TEST_POSTGRES's own database, in autocommit, for CREATE and DROP DATABASE."""
    from sqlalchemy import create_engine
    url = make_url(POSTGRES).set(drivername="postgresql+psycopg")
    return create_engine(url, isolation_level="AUTOCOMMIT")


def create_postgres_database(name: str) -> str:
    """A new, empty database on the test server; returns its URL. Dropped with drop_postgres_database."""
    from sqlalchemy import text
    admin = postgres_admin()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        c.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return make_url(POSTGRES).set(database=name).render_as_string(hide_password=False)


def drop_postgres_database(name: str) -> None:
    from sqlalchemy import text

    admin = postgres_admin()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(scope="session")
def postgres_database():
    """One PostgreSQL database for the whole run, dropped at the end (S007-6.1)."""
    name = f"dtrack_test_{os.getpid()}"
    url = create_postgres_database(name)
    yield url
    drop_postgres_database(name)


def empty_postgres(url: str) -> None:
    """The schema kept, every row removed and the IDs restarted; hazard types seeded again."""
    from sqlalchemy import text

    from disaster_tracker.models import Base

    engine = make_engine(url)
    init_db(engine)
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as c:
        c.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    init_db(engine)
    engine.dispose()


@pytest.fixture
def database_url(request, tmp_path) -> str:
    """The test's database: a new SQLite file, or with DT_TEST_POSTGRES the run's PostgreSQL database, emptied."""
    if POSTGRES is None:
        return f"sqlite:///{tmp_path / 'test.db'}"
    url = request.getfixturevalue("postgres_database")
    empty_postgres(url)
    return url


@pytest.fixture
def cli_settings(tmp_path, database_url):
    """Settings for `main(...)` that use the same database as the `sessions` fixture."""
    from disaster_tracker.config import load_settings

    return load_settings(env={"DT_DATABASE_URL": database_url, "DT_DATA_DIR": str(tmp_path)})


@pytest.fixture
def sessions(database_url):
    """A fresh database with tables and hazard types: SQLite, or PostgreSQL with DT_TEST_POSTGRES."""
    engine = make_engine(database_url)
    init_db(engine)
    yield session_factory(engine)
    engine.dispose()


# ------------------------------------------------------------ gazetteer (spec 004) ----
# Synthetic boundaries in the GADM and geoBoundaries layouts: rectangles near the real places,
# so the Assam fakes above fall where they should. No real boundary data (its licence forbids it).

def box(west: float, south: float, east: float, north: float) -> dict:
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north],
                                                [west, south]]]}


def gadm2(gid: str, name: str, geometry: dict, *, state: str = "Assam", gid1: str = "IND.4_1",
          variants: str = "NA", gid0: str = "IND", hasc: str = "NA") -> dict:
    """A GADM level-2 feature, with GADM's own spellings and 'NA' for missing values."""
    props = {"GID_2": gid, "GID_0": gid0, "COUNTRY": "India", "GID_1": gid1, "NAME_1": state, "NL_NAME_1": "NA",
             "NAME_2": name, "VARNAME_2": variants, "NL_NAME_2": "NA", "TYPE_2": "District",
             "ENGTYPE_2": "District", "CC_2": "NA", "HASC_2": hasc}
    return {"type": "Feature", "properties": props, "geometry": geometry}


def gadm1(gid: str, name: str, geometry: dict, *, gid0: str = "IND") -> dict:
    props = {"GID_1": gid, "GID_0": gid0, "COUNTRY": "India", "NAME_1": name, "VARNAME_1": "NA",
             "NL_NAME_1": "NA", "TYPE_1": "State", "ENGTYPE_1": "State", "CC_1": "NA", "HASC_1": "NA"}
    return {"type": "Feature", "properties": props, "geometry": geometry}


def geoboundary(shape_id: str, name: str, level: int, geometry: dict, *, group: str = "IND",
                iso: str = "") -> dict:
    props = {"shapeName": name, "shapeISO": iso, "shapeID": shape_id, "shapeGroup": group,
             "shapeType": f"ADM{level}"}
    return {"type": "Feature", "properties": props, "geometry": geometry}


CRS84 = {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}}

# Assam (92-96 E, 24.5-28 N) and a western state with a second Bilaspur.
ASSAM_DISTRICTS = [
    gadm2("IND.4.7_1", "Dhemaji", box(94.2, 27.3, 95.5, 27.9), hasc="IN.AS.DM"),        # Dhemaji hit: 27.48, 94.58
    gadm2("IND.4.21_1", "Morigaon", box(92.0, 26.1, 92.6, 26.5), hasc="IN.AS.MA"),      # Morigaon hit: 26.25, 92.34
    gadm2("IND.4.22_1", "Nagaon", box(92.6, 25.9, 93.4, 26.6), variants="Nowgong"),
    gadm2("IND.4.10_1", "DimaHasao", box(92.5, 24.9, 93.5, 25.6)),                       # Haflong hit: 25.17, 93.02
    gadm2("IND.4.15_1", "KamrupMetropolitan", box(91.5, 26.0, 92.0, 26.3), variants="Kampur,Ramrup"),
    gadm2("IND.13.1_1", "Bilaspur", box(76.5, 31.2, 77.0, 31.6), state="HimachalPradesh", gid1="IND.13_1"),
    gadm2("IND.7.7_1", "Bilaspur", box(81.8, 22.0, 82.6, 22.8), state="Chhattisgarh", gid1="IND.7_1"),
    # One district cut in two parts, the second under one of GADM's codes for disputed areas.
    gadm2("IND.3.1_1", "Anjaw", box(96.5, 27.8, 96.8, 28.1), state="ArunachalPradesh", gid1="IND.3_1"),
    gadm2("Z07.3.1_1", "Anjaw", box(96.8, 27.8, 97.4, 28.3), state="ArunachalPradesh", gid1="Z07.3_1", gid0="Z07"),
]
ASSAM_STATES = [
    gadm1("IND.4_1", "Assam", box(89.7, 24.1, 96.1, 28.0)),
    gadm1("IND.13_1", "HimachalPradesh", box(75.5, 30.3, 79.0, 33.3)),
    gadm1("IND.7_1", "Chhattisgarh", box(80.2, 17.7, 84.4, 24.1)),
]


def feature_collection(features: list[dict], crs: dict | None = CRS84) -> dict:
    collection: dict[str, Any] = {"type": "FeatureCollection", "name": "test"}
    if crs is not None:
        collection["crs"] = crs
    collection["features"] = features
    return collection


def write_boundaries(path: Path, features: list[dict], **kwargs: Any) -> Path:
    import json

    path.write_text(json.dumps(feature_collection(features, **kwargs)), encoding="utf-8")
    return path


def load_assam_gazetteer(sessions, folder: Path, *, states: bool = False) -> None:
    """GADM-layout districts (and states) of the synthetic Assam into the database."""
    from disaster_tracker.gazetteer import load, read_boundary_file

    load(sessions, read_boundary_file(write_boundaries(folder / "gadm41_IND_2.json", ASSAM_DISTRICTS)))
    if states:
        load(sessions, read_boundary_file(write_boundaries(folder / "gadm41_IND_1.json", ASSAM_STATES)))


class FakeGeometry:
    """A GeometryFn: canned GeoJSON lines per (osm_type, osm_id); records calls."""

    def __init__(self, lines: dict[tuple[str, int], dict] | None = None, fail: bool = False):
        self.lines = lines or {}
        self.fail = fail
        self.calls: list[tuple[str, int]] = []

    def __call__(self, osm_type: str, osm_id: int) -> dict | None:
        self.calls.append((osm_type, osm_id))
        if self.fail:
            raise OSError("Nominatim unreachable")
        return self.lines.get((osm_type, osm_id))


# ------------------------------------------------------- spec 006: the web ----

class FakeResponse:
    """What urllib.request.urlopen returns: a context manager with headers, read() and geturl()."""

    def __init__(self, body: bytes | str, content_type: str | None = "text/html; charset=utf-8",
                 final_url: str | None = None, headers: dict[str, str] | None = None):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = email.message.Message()
        if content_type:
            self.headers["Content-Type"] = content_type
        for name, value in (headers or {}).items():
            self.headers[name] = value
        self.final_url = final_url

    def read(self, limit: int = -1) -> bytes:
        return self.body if limit < 0 else self.body[:limit]

    def geturl(self) -> str | None:
        return self.final_url

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class FakeWeb:
    """An opener for PoliteFetcher and the API clients: canned answers per URL, every request recorded.

    An answer is a FakeResponse, an int (an HTTP error with that status), an exception, or a list of
    those (one per attempt, the last repeated). A URL with no answer is a 404, so robots.txt is
    "allow everything" unless a test gives one.
    """

    def __init__(self, answers: dict[str, Any] | None = None):
        self.answers = dict(answers or {})
        self.requests: list[urllib.request.Request] = []

    @property
    def urls(self) -> list[str]:
        return [r.full_url for r in self.requests]

    def __call__(self, request, timeout: float | None = None):
        import urllib.request as _ur

        request = request if isinstance(request, _ur.Request) else _ur.Request(request)
        self.requests.append(request)
        answer = self.answers.get(request.full_url, 404)
        if isinstance(answer, list):
            index = min(sum(1 for r in self.requests if r.full_url == request.full_url) - 1, len(answer) - 1)
            answer = answer[index]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, f"HTTP {answer}", email.message.Message(), None)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class FakeClock:
    """A monotonic clock that a fake sleep moves forward."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


# ------------------------------------------------------- spec 008: summaries, dashboard ----

SPEC008_HITS = {
    **ASSAM_HITS,                                                                  # Dhemaji, Morigaon, Haflong
    "Barpeta": [hit(26.32, 91.00, osm_id=104, name="Barpeta, Assam, India")],
    "Silchar": [hit(24.83, 92.80, cls="place", typ="city", osm_type="node", osm_id=105,
                    name="Silchar, Cachar, Assam, India")],
}


def ingest_report(sessions, event: DisasterEvent, *, published: date | None, text: str | None = None,
                  url: str | None = None, outlet: str | None = None, hits: dict | None = None, accept: bool = True,
                  geometry: FakeGeometry | None = None):
    """Save one article with one event (fakes, no network), placed in the loaded boundaries. `accept`: a person
    accepted its report, so it waits for no review (a fake article's figures aren't in its text, so its checks would
    send it to review)."""
    from disaster_tracker.gazetteer import Gazetteer
    from disaster_tracker.locate import Locator
    from disaster_tracker.pipeline import ArticleMeta, ingest_article
    from disaster_tracker.review import ACCEPTED, decide

    result = ingest_article(
        sessions, text or f"Article {next(_ARTICLE_NUMBERS)} about {event.place}.",
        extractor=FakeExtractor([event]), search=FakeSearch(SPEC008_HITS if hits is None else hits),
        meta=ArticleMeta(url=url, outlet=outlet, published_on=published),
        locator=Locator(Gazetteer(sessions), geometry, sessions))
    if accept:
        decide(sessions, {o.report_id: ACCEPTED for o in result.outcomes})
    return result


_ARTICLE_NUMBERS = itertools.count(1)
