"""Shared fakes and guards. The offline suite never touches the network or a real API key."""

from __future__ import annotations

import email.message
import os
import socket
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from disaster_tracker.db import init_db, make_engine, session_factory
from disaster_tracker.extract import Extraction
from disaster_tracker.schema import DisasterEvent

FIXTURES = Path(__file__).parent / "fixtures"
ASSAM_TEXT = (FIXTURES / "assam_sample.txt").read_text(encoding="utf-8")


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
    monkeypatch.setattr(socket, "getaddrinfo", blocked)

    def no_real_sleep(seconds: float) -> None:
        raise RealSleepBlocked(f"an offline test tried to really sleep {seconds} s; inject a fake sleep")

    monkeypatch.setattr(time, "sleep", no_real_sleep)
    for name in list(os.environ):
        if name in ("GOOGLE_API_KEY", "GEMINI_API_KEY") or name.startswith("DT_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


# ---------------------------------------------------------------- fakes ----

class FakeExtractor:
    """Returns canned events and records every text it was asked about."""

    def __init__(self, events: list[DisasterEvent], model: str = "fake-gemini-001"):
        self.events = events
        self.model = model
        self.calls: list[str] = []

    def extract(self, text: str) -> Extraction:
        self.calls.append(text)
        return Extraction(events=list(self.events), model=self.model)


class FailingExtractor:
    def __init__(self, error: Exception | None = None):
        self.error = error or TimeoutError("Gemini did not answer")
        self.calls: list[str] = []

    def extract(self, text: str) -> Extraction:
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


@pytest.fixture
def sessions(tmp_path):
    """A fresh SQLite database file with tables and hazard types."""
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    yield session_factory(engine)
    engine.dispose()
