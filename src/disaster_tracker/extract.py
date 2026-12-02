"""Article text -> list of DisasterEvent, via an LLM (spec 001, R2.3 and R2.5).

The pipeline depends only on the `Extractor` protocol. Tests use a fake extractor; the
real one is `GeminiExtractor`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Protocol

from disaster_tracker.schema import DisasterEvent, EventList

# Bump PROMPT_VERSION whenever SYSTEM_PROMPT or schema.py changes, then update
# PROMPT_FINGERPRINT. tests/test_extract.py fails until both are done (S001-2.5).
PROMPT_VERSION = "001.1"
PROMPT_FINGERPRINT = "c9e0a4a7b4d4ef74"

# System message -> rules that apply to the whole article, not to one field.
# Copied unchanged from the legacy script (decision D4).
SYSTEM_PROMPT = """You extract disaster events from news articles for a map.
Rules:
- Make a SEPARATE event for every distinct location: each town, district, road, bridge, river or site mentioned as affected.
  Example: 'Route 90 closed near Ashosh River, Route 40 closed at Ein Avdat' = 2 events.
- For roads and bridges, put the road/bridge in 'landmark' and the nearest town or named area in 'place'.
- Only use numbers stated in the article. Never estimate or add numbers together.
- deaths and displaced count PEOPLE only.
- Ignore unrelated news items that appear in the text (other headlines, links, ads)."""


def prompt_fingerprint() -> str:
    """Short SHA-256 of everything the LLM is told: the system prompt plus the output schema."""
    payload = SYSTEM_PROMPT + "\n" + json.dumps(EventList.model_json_schema(), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class ExtractionError(Exception):
    """The LLM answered, but its answer couldn't be used."""


@dataclass(frozen=True)
class Extraction:
    events: list[DisasterEvent]
    model: str                       # the model that actually served the request
    prompt_version: str = PROMPT_VERSION


class Extractor(Protocol):
    def extract(self, text: str) -> Extraction: ...


class GeminiExtractor:
    """Gemini with structured output. Records which model version the API says it served."""

    def __init__(self, model: str, api_key: str, *, runnable: Any = None):
        self.model = model
        if runnable is None:
            # Imported here, not at the top: `dtrack export` and the tests never need it.
            from langchain_google_genai import ChatGoogleGenerativeAI

            llm = ChatGoogleGenerativeAI(model=model, temperature=0, api_key=api_key)
            # include_raw -> we also get the raw message, whose response_metadata says
            # which model version answered.
            runnable = llm.with_structured_output(EventList, include_raw=True)
        self._runnable = runnable

    def extract(self, text: str) -> Extraction:
        out = self._runnable.invoke([("system", SYSTEM_PROMPT), ("human", text)])
        parsed = out.get("parsed")
        if parsed is None:
            raise ExtractionError(f"the LLM's answer did not match the event schema: {out.get('parsing_error')}")
        metadata = getattr(out.get("raw"), "response_metadata", None) or {}
        return Extraction(events=list(parsed.events), model=metadata.get("model_name") or self.model)
