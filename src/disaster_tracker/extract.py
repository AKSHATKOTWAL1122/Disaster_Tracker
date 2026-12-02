"""Article text -> list of DisasterEvent, via an LLM (spec 001, R2.3 and R2.5; spec 002, R1.5).

The pipeline depends only on the `Extractor` protocol. Tests use a fake extractor; the
real one is `GeminiExtractor`. The CLI wraps it in llm_calls.LoggedExtractor, which adds
stored answers, retries and the request log (spec 002).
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
    """The LLM answered, but its answer couldn't be used. Keeps the answer for the log (S002-2.1)."""

    def __init__(self, message: str, *, raw: dict[str, Any] | None = None, model: str | None = None):
        super().__init__(message)
        self.raw = raw
        self.model = model


@dataclass(frozen=True)
class Extraction:
    events: list[DisasterEvent]
    model: str                            # the model that actually answered
    prompt_version: str = PROMPT_VERSION
    raw: dict[str, Any] | None = None     # JSON-safe copy of the reply (GeminiExtractor)
    llm_call_id: int | None = None        # the llm_calls row it came from (LoggedExtractor)
    cached: bool = False                  # True: a stored answer was reused, no request was made
    warnings: tuple[str, ...] = ()        # model warnings for the user (S002-4.1, 4.2)


def raw_reply(message: Any) -> dict[str, Any] | None:
    """What came back from the API, as plain JSON: the text, the metadata and the token counts."""
    if message is None:
        return None
    reply = {
        "content": getattr(message, "content", None),
        "response_metadata": getattr(message, "response_metadata", None) or {},
        "usage_metadata": getattr(message, "usage_metadata", None),
    }
    return json.loads(json.dumps(reply, default=str))     # enums and other objects become strings


class Extractor(Protocol):
    def extract(self, text: str) -> Extraction: ...


# The library's own retries happen inside Google's SDK, where we can't log them, and they
# ignore Gemini's retryDelay. 1 = a single request; 0 would mean "Google's default" (5 retries).
# LoggedExtractor does the retrying instead (spec 002, S002-1.5, design D1).
LIBRARY_MAX_RETRIES = 1


class GeminiExtractor:
    """Gemini with structured output. One request per call: no hidden retries.

    Records which model version the API says answered, and keeps the raw reply.
    """

    def __init__(self, model: str, api_key: str, *, runnable: Any = None):
        self.model = model
        self.llm: Any = None
        if runnable is None:
            # Imported here, not at the top: `dtrack export` and the tests never need it.
            from langchain_google_genai import ChatGoogleGenerativeAI

            self.llm = ChatGoogleGenerativeAI(model=model, temperature=0, api_key=api_key,
                                              max_retries=LIBRARY_MAX_RETRIES)
            # include_raw -> we also get the raw message, whose response_metadata says
            # which model version answered.
            runnable = self.llm.with_structured_output(EventList, include_raw=True)
        self._runnable = runnable

    def extract(self, text: str) -> Extraction:
        out = self._runnable.invoke([("system", SYSTEM_PROMPT), ("human", text)])
        raw = raw_reply(out.get("raw"))
        metadata = (raw or {}).get("response_metadata") or {}
        model = metadata.get("model_name") or self.model
        parsed = out.get("parsed")
        if parsed is None:
            raise ExtractionError(f"the LLM's answer did not match the event schema: {out.get('parsing_error')}",
                                  raw=raw, model=model)
        return Extraction(events=list(parsed.events), model=model, raw=raw)
