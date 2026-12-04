"""Real Gemini, Nominatim, news feeds and GDELT. Opt-in: `uv run pytest -m live` (needs GOOGLE_API_KEY in .env)."""

import pytest

from conftest import ASSAM_TEXT
from disaster_tracker.config import load_settings
from disaster_tracker.db import init_db, make_engine, session_factory
from disaster_tracker.extract import GeminiExtractor
from disaster_tracker.geocode import NominatimClient
from disaster_tracker.pipeline import ingest_article


@pytest.mark.live
def test_assam_sample_end_to_end(tmp_path):
    """S001-8.3: the Assam sample gives 2 floods + 1 landslide, Morigaon deaths None, and all coordinates."""
    settings = load_settings()
    if not settings.google_api_key:
        pytest.skip("GOOGLE_API_KEY is not set (put it in .env)")

    engine = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
    init_db(engine)
    result = ingest_article(
        session_factory(engine), ASSAM_TEXT,
        extractor=GeminiExtractor(settings.llm_model, settings.google_api_key),
        search=NominatimClient(settings.nominatim_url, settings.nominatim_user_agent),
    )

    events = [o.event for o in result.outcomes]
    assert sorted(e.event_type for e in events) == ["flood", "flood", "landslide"]
    morigaon = next(e for e in events if "Morigaon" in f"{e.place} {e.district}")
    assert morigaon.displaced == 8500
    assert all(o.geocode.status == "matched" for o in result.outcomes), [
        (o.event.place, o.geocode.status, o.geocode.error) for o in result.outcomes]
    assert result.model and "gemini" in result.model, "the served model version must be recorded"
    # Checked last on purpose. Known defect (spec 001 design, amendment A1): gemini-3.1-flash-lite
    # returns 0 here. Left failing until spec 003 fixes the prompt and measures the fix.
    assert morigaon.deaths is None, (
        f"'no deaths have been reported' must not become 0 (got {morigaon.deaths!r} from {result.model}). "
        "Known defect, see spec 001 design amendment A1 / roadmap spec 003.")


# ------------------------------------------------------------------ spec 002 ----

@pytest.fixture
def live_settings():
    settings = load_settings()
    if not settings.google_api_key:
        pytest.skip("GOOGLE_API_KEY is not set (put it in .env)")
    return settings


@pytest.mark.live
def test_an_unknown_model_gets_one_request_and_no_retry(tmp_path, live_settings):
    """S002-1.2, S002-1.5: through the real library, a 404 for an unknown model is one logged request, not retried."""
    from sqlalchemy import select

    from disaster_tracker.llm_calls import LoggedExtractor
    from disaster_tracker.models import LLMCall

    engine = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
    init_db(engine)
    sessions = session_factory(engine)
    waits = []
    extractor = LoggedExtractor(GeminiExtractor("gemini-no-such-model-0", live_settings.google_api_key), sessions,
                                requested_model="gemini-no-such-model-0", sleep=waits.append)
    with pytest.raises(Exception) as caught:
        extractor.extract("Floods in Dhemaji.")
    assert type(caught.value).__name__ == "GoogleModelNotFoundError", caught.value
    assert waits == []
    with sessions() as s:
        assert [(r.attempt, r.status) for r in s.scalars(select(LLMCall))] == [(1, "error")]


@pytest.mark.live
def test_a_second_run_sends_nothing_to_gemini_or_nominatim(tmp_path, live_settings):
    """S002-2.1, S002-3.1, S002-5.2: real services; the second run of the same text is answered from the database."""
    from sqlalchemy import select

    from disaster_tracker.geocache import CachedSearch
    from disaster_tracker.llm_calls import LoggedExtractor
    from disaster_tracker.models import LLMCall

    engine = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
    init_db(engine)
    sessions = session_factory(engine)
    gemini = GeminiExtractor(live_settings.llm_model, live_settings.google_api_key)
    nominatim = NominatimClient(live_settings.nominatim_url, live_settings.nominatim_user_agent)

    def chain():
        return (LoggedExtractor(gemini, sessions, requested_model=live_settings.llm_model),
                CachedSearch(nominatim, sessions))

    extractor, search = chain()
    first = ingest_article(sessions, ASSAM_TEXT, extractor=extractor, search=search)
    with sessions() as s:
        (call,) = s.scalars(select(LLMCall)).all()
    assert call.status == "ok" and call.input_tokens and call.output_tokens and call.raw_output["content"]
    assert search.misses > 0

    # Remove the saved article so the duplicate check (S001-3.3) doesn't answer first. What is left
    # is the LLM log and the geocode cache, as after a run interrupted before the article was saved.
    from disaster_tracker.models import Article, Event, Report
    with sessions.begin() as s:
        for model in (Report, Event, Article):
            s.query(model).delete()
    extractor, search = chain()
    again = ingest_article(sessions, ASSAM_TEXT, extractor=extractor, search=search)
    assert again.cached and search.misses == 0
    assert [o.geocode.status for o in again.outcomes] == [o.geocode.status for o in first.outcomes]
    with sessions() as s:
        assert len(s.scalars(select(LLMCall)).all()) == 1


# ------------------------------------------------------------------ spec 003 ----

@pytest.mark.live
def test_a_real_request_records_the_listed_model_version(tmp_path, live_settings):
    """S003-1.1: through the real library, the logged row carries the dated version from Gemini's model list."""
    import re

    from sqlalchemy import select

    from disaster_tracker.llm_calls import LoggedExtractor
    from disaster_tracker.models import LLMCall

    engine = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
    init_db(engine)
    sessions = session_factory(engine)
    extractor = LoggedExtractor(GeminiExtractor(live_settings.llm_model, live_settings.google_api_key), sessions,
                                requested_model=live_settings.llm_model)
    result = extractor.extract("Floods in Dhemaji district, Assam, killed 6 people on 4 July 2025.")
    with sessions() as s:
        (call,) = s.scalars(select(LLMCall)).all()
    assert call.model_version == result.model_version
    assert re.fullmatch(r"\d[\w.-]*-\d{2}-\d{4}|\d{3}", call.model_version or ""), call.model_version


# ------------------------------------------------------------------ spec 004 ----

@pytest.mark.live
def test_real_nominatim_ranks_give_the_precision_and_a_road_gives_a_line():
    """S004-4.1, S004-6.1: real Nominatim: Dhemaji is a district, Morigaon a town; NH 715's line comes from /lookup."""
    from conftest import make_event
    from disaster_tracker.geocode import geocode_event

    settings = load_settings()
    client = NominatimClient(settings.nominatim_url, settings.nominatim_user_agent)
    dhemaji = geocode_event(make_event(place="Dhemaji", district="Dhemaji"), client).match
    assert (dhemaji.precision, dhemaji.feature_class, dhemaji.osm_type) == ("district", "boundary", "relation")
    assert dhemaji.place_rank in (10, 11, 12)
    morigaon = geocode_event(make_event(place="Morigaon", district="Morigaon"), client).match
    assert (morigaon.precision, morigaon.place_rank) == ("local", 18)

    road = geocode_event(make_event(place=None, landmark="NH 715", district=None, state="Assam"), client).match
    assert road.precision == "landmark" and road.osm_type in ("way", "relation"), road
    line = client.geometry(road.osm_type, road.osm_id)
    assert line["type"] in ("LineString", "MultiLineString"), line["type"]


# ------------------------------------------------------------------ spec 006 ----

@pytest.mark.live
def test_a_real_feed_and_its_newest_page_are_read_politely():
    """S006-2.1, S006-3.2, S006-4.1, S006-6.1: BBC Hindi's feed through robots.txt; a page's main text, in Hindi."""
    from disaster_tracker.config import DEFAULT_USER_AGENT
    from disaster_tracker.feeds import list_rss
    from disaster_tracker.language import detect
    from disaster_tracker.pages import MIN_TEXT, page_text
    from disaster_tracker.sources import RssSource
    from disaster_tracker.web import Blocked, NotArticle, PoliteFetcher

    fetcher = PoliteFetcher(DEFAULT_USER_AGENT)
    items = list_rss(RssSource("BBC Hindi", "https://feeds.bbci.co.uk/hindi/rss.xml"), fetcher)
    assert len(items) >= 5 and all(i.url.startswith("https://") and i.title for i in items)
    texts = []
    for item in items[:5]:
        try:
            page = fetcher.get(item.url)
        except (Blocked, NotArticle):
            continue
        if (found := page_text(page.body, page.final_url)).text and len(found.text) >= MIN_TEXT:
            texts.append(found.text)
    assert texts, "none of the 5 newest pages gave a main text"
    assert detect(texts[0]) == "hi"


@pytest.mark.live
def test_gdelt_lists_articles_with_their_urls():
    """S006-2.1, S006-2.3: a real GDELT article list; it is often busy, and then the test is skipped, not failed."""
    import urllib.error

    from disaster_tracker.config import DEFAULT_USER_AGENT
    from disaster_tracker.feeds import GdeltClient
    from disaster_tracker.sources import GdeltSource

    try:
        items = GdeltClient(DEFAULT_USER_AGENT)(GdeltSource("GDELT", "flood sourcecountry:IN", "1w", 10))
    except urllib.error.HTTPError as err:
        if err.code == 429:
            pytest.skip("GDELT answered 429 three times: busy")
        raise
    assert items and all(i.url.startswith("http") for i in items)


# ------------------------------------------------------------------ spec 010 ----

@pytest.mark.live
def test_real_gemini_dates_relative_expressions_from_the_publication_date(tmp_path, live_settings):
    """S010-1.1, S010-1.3, S010-2.1: through the real library, "on Monday" and "today" in an article published on
    Wednesday 2026-03-11 are dated in that week, and the logged row records the date and the message sent."""
    from datetime import date

    from sqlalchemy import select

    from disaster_tracker.extract import request_text
    from disaster_tracker.llm_calls import LoggedExtractor
    from disaster_tracker.models import LLMCall

    engine = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
    init_db(engine)
    sessions = session_factory(engine)
    extractor = LoggedExtractor(GeminiExtractor(live_settings.llm_model, live_settings.google_api_key), sessions,
                                requested_model=live_settings.llm_model)
    text = ("A landslide on Monday blocked the road to Munsiyari in Pithoragarh district, Uttarakhand, and three "
            "people were killed. Today, rain flooded parts of Dharchula and 120 people were moved to a school.")
    published = date(2026, 3, 11)
    result = extractor.extract(text, published)
    dates = {e.place: e.date for e in result.events}
    assert dates.get("Munsiyari") == "2026-03-09" and dates.get("Dharchula") == "2026-03-11", dates
    with sessions() as s:
        (call,) = s.scalars(select(LLMCall)).all()
    assert (call.published_on, call.input_text) == (published, request_text(text, published))
