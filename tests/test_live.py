"""Real Gemini + Nominatim. Opt-in: `uv run pytest -m live` (needs GOOGLE_API_KEY in .env)."""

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
