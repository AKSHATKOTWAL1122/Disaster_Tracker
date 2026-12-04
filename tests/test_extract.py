import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import Field

import disaster_tracker.extract as extract_module
from conftest import make_event
from disaster_tracker.extract import (
    PROMPT_FINGERPRINT,
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    ExtractionError,
    GeminiExtractor,
    prompt_fingerprint,
)
from disaster_tracker.schema import EventList

LEGACY_SCRIPT = Path(__file__).resolve().parents[1] / "legacy" / "10.Disaster_news_to_database.py"


class FakeRunnable:
    """Stands in for llm.with_structured_output(EventList, include_raw=True)."""

    def __init__(self, output: dict):
        self.output = output
        self.received: list = []

    def invoke(self, messages):
        self.received.append(messages)
        return self.output


def structured_output(model_name: str | None) -> dict:
    """A successful answer, shaped like LangChain's include_raw=True output."""
    metadata = {"model_name": model_name} if model_name else {}
    return {"raw": SimpleNamespace(response_metadata=metadata),
            "parsed": EventList(events=[make_event()]),
            "parsing_error": None}


def test_records_the_model_the_api_says_it_served():
    """S001-2.3: the model name comes from the API's response metadata, plus the prompt version.

    The real case from 2026-12-03: asking for gemini-2.5-flash, Google answered with
    gemini-3.5-flash-lite. The report must say what really answered.
    """
    runnable = FakeRunnable(structured_output("gemini-3.5-flash-lite"))
    result = GeminiExtractor("gemini-2.5-flash", "key", runnable=runnable).extract("article text")
    assert result.model == "gemini-3.5-flash-lite"
    assert result.prompt_version == PROMPT_VERSION
    assert [e.place for e in result.events] == ["Dhemaji"]
    assert runnable.received == [[("system", SYSTEM_PROMPT), ("human", "article text")]]


def test_falls_back_to_the_configured_model_name():
    """S001-2.3: if the API doesn't say which model served, the configured name is recorded."""
    result = GeminiExtractor("gemini-2.5-flash", "key", runnable=FakeRunnable(structured_output(None))).extract("x")
    assert result.model == "gemini-2.5-flash"


def test_an_answer_that_does_not_fit_the_schema_is_an_error():
    """S001-4.6: an unusable LLM answer raises, so the pipeline stores nothing."""
    runnable = FakeRunnable({"raw": SimpleNamespace(response_metadata={}), "parsed": None,
                             "parsing_error": ValueError("bad json")})
    with pytest.raises(ExtractionError, match="did not match"):
        GeminiExtractor("gemini-2.5-flash", "key", runnable=runnable).extract("x")


def test_real_gemini_client_builds_offline_with_the_pinned_model():
    """S001-2.3: the real extractor is built from the configured model without touching the network."""
    extractor = GeminiExtractor("gemini-2.5-flash", "not-a-real-key")
    assert extractor.model == "gemini-2.5-flash"
    assert hasattr(extractor._runnable, "invoke")


def test_prompt_version_must_be_bumped_when_the_prompt_or_schema_changes():
    """S001-2.5: a changed prompt or schema fails here until PROMPT_VERSION is bumped."""
    assert prompt_fingerprint() == PROMPT_FINGERPRINT, (
        "The system prompt or the extraction schema changed. Bump PROMPT_VERSION in extract.py, "
        f"set PROMPT_FINGERPRINT = {prompt_fingerprint()!r}, and (from spec 003 on) re-run the "
        "accuracy harness and record the before/after scores."
    )


def test_fingerprint_sees_prompt_edits_and_schema_edits(monkeypatch):
    """S001-2.5: editing the prompt text or adding a schema field changes the fingerprint."""
    original = prompt_fingerprint()

    monkeypatch.setattr(extract_module, "SYSTEM_PROMPT", SYSTEM_PROMPT + "\n- Be brief.")
    assert prompt_fingerprint() != original
    monkeypatch.undo()

    class WiderEventList(EventList):
        confidence: float = Field(default=1.0, description="How sure you are")

    monkeypatch.setattr(extract_module, "EventList", WiderEventList)
    assert prompt_fingerprint() != original


def _legacy_namespace() -> dict:
    """Run only the schema classes and SYSTEM_PROMPT from the legacy script (not its I/O)."""
    tree = ast.parse(LEGACY_SCRIPT.read_text(encoding="utf-8"))
    wanted = [node for node in tree.body
              if (isinstance(node, ast.ClassDef) and node.name in {"DisasterEvent", "EventList"})
              or (isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "SYSTEM_PROMPT"
                                                       for t in node.targets))]
    header = ast.parse("from typing import Literal, Optional\nfrom pydantic import BaseModel, Field").body
    namespace: dict = {}
    exec(compile(ast.Module(body=header + wanted, type_ignores=[]), str(LEGACY_SCRIPT), "exec"), namespace)
    return namespace


# Spec 003 (prompt 003.1, design §12): the only changes from the legacy prompt, each measured.
SPEC_003_RULES = [
    '- A number the article does not give is null, never 0. "No deaths have been reported", "no loss of life so '
    'far" and "no damage to homes was reported" all mean null. Use 0 only when the article plainly says none '
    'happened, e.g. "no one was killed".',
    '- displaced counts people who left their homes. People who are only "affected" are not displaced.',
    "- If the article itself recalls an earlier disaster at a place it reports on (e.g. an anniversary), extract "
    'that too, with is_current_event false. Headlines of other stories ("Also read: ...") are not part of the '
    "article.",
]
SPEC_006_RULES = [
    "- Whatever the language of the article, write every name (landmark, place, district, state, country) in Latin "
    "script, spelled as on OpenStreetMap or in English, and the summary in English.",
]
SPEC_003_DESCRIPTIONS = {
    # Spec 006 §9: the deaths rule holds in every language (the Hindi and Hebrew false zeros).
    "deaths": "Number of PEOPLE killed. None if not reported. 'No deaths have been reported' or 'no deaths were "
              "reported' is not a number: None. This holds in every language: wherever the article says that no "
              "deaths or casualties have been reported or are known so far, the value is None. A sentence that "
              # Spec 010 §4: a Hebrew "no casualties were reported" still became 0 next to a rescue.
              "no casualties or injuries were reported is about the reports, not a count: None, even when "
              "everyone named in the article is safe. 0 only if the "
              "article says as a fact that nobody died",
    # Spec 010 §4: relative dates count from the publication date sent before the article.
    "date": "Date the event happened as YYYY-MM-DD. Use YYYY-MM if only month is known. None if unknown. 'Today', "
            "'yesterday', 'last night', weekdays and dates without a year count from the publication date given "
            "before the article. Never guess a year",
    "shelters_damaged": "Number of houses, tents, shelters or buildings damaged or destroyed. None if not reported, "
                        "including 'no damage was reported'. 0 only if the article says as a fact that nothing was "
                        "damaged",
}


def test_the_prompt_is_the_legacy_prompt_plus_the_measured_spec_003_and_006_changes():
    """Design D4 (spec 001), revisited in spec 003 §12, spec 006 §9 and spec 010 §4: the legacy prompt plus exactly
    the measured changes. S006-6.2: names in Latin script and the summary in English, whatever the article's
    language. S010-2.1: relative dates from the publication date, never a guessed year."""
    legacy = _legacy_namespace()
    assert "\n".join([legacy["SYSTEM_PROMPT"], *SPEC_003_RULES, *SPEC_006_RULES]) == SYSTEM_PROMPT

    schema = EventList.model_json_schema()
    expected = legacy["EventList"].model_json_schema()
    for field, description in SPEC_003_DESCRIPTIONS.items():
        expected["$defs"]["DisasterEvent"]["properties"][field]["description"] = description
    assert schema == expected


# ------------------------------------------------------------------ spec 002 ----

def test_the_library_makes_one_request_per_call():
    """S002-1.5: the Gemini library's own retries are off: each request it builds allows exactly one attempt.

    `max_retries=0` would mean "Google's default" (5 retries), so the setting must be 1.
    """
    from langchain_core.messages import HumanMessage

    extractor = GeminiExtractor("gemini-3.1-flash-lite", "not-a-real-key")
    assert extractor.llm.max_retries == 1
    request = extractor.llm._prepare_request([HumanMessage("article text")])
    assert request["config"].http_options.retry_options.attempts == 1


def test_every_request_has_a_time_limit():
    """S002-1.1: a stalled request times out (and is then retried) instead of waiting forever.

    The library's default is no limit. During spec 003's verification a request hung for 23 minutes
    (spec 002 design, A1). The limit reaches Google's SDK in milliseconds.
    """
    from langchain_core.messages import HumanMessage

    from disaster_tracker.extract import LLM_TIMEOUT_SECONDS

    extractor = GeminiExtractor("gemini-3.1-flash-lite", "not-a-real-key")
    request = extractor.llm._prepare_request([HumanMessage("article text")])
    assert request["config"].http_options.timeout == LLM_TIMEOUT_SECONDS * 1000


def test_the_raw_reply_and_token_counts_are_kept():
    """S002-2.1: the extraction keeps the reply's text, metadata and token counts as plain JSON."""
    from enum import Enum

    class FinishReason(Enum):   # the real metadata holds enums, which JSON can't store as they are
        STOP = "STOP"

    metadata = {"model_name": "gemini-3.1-flash-lite", "finish_reason": FinishReason.STOP}
    usage = {"input_tokens": 812, "output_tokens": 240, "total_tokens": 1052}
    message = SimpleNamespace(content='{"events": []}', response_metadata=metadata, usage_metadata=usage)
    runnable = FakeRunnable({"raw": message, "parsed": EventList(events=[make_event()]), "parsing_error": None})
    result = GeminiExtractor("gemini-3.1-flash-lite", "key", runnable=runnable).extract("x")
    assert result.raw["content"] == '{"events": []}'
    assert result.raw["usage_metadata"]["input_tokens"] == 812
    assert result.raw["response_metadata"]["finish_reason"] == "FinishReason.STOP"


def test_an_unusable_answer_still_carries_what_came_back():
    """S002-2.1: when the reply doesn't fit the schema, the error keeps the raw reply and the model for the log."""
    message = SimpleNamespace(content="not json", response_metadata={"model_name": "gemini-3.6-flash"},
                              usage_metadata=None)
    runnable = FakeRunnable({"raw": message, "parsed": None, "parsing_error": ValueError("bad json")})
    with pytest.raises(ExtractionError) as caught:
        GeminiExtractor("gemini-3.5-flash", "key", runnable=runnable).extract("x")
    assert caught.value.raw["content"] == "not json"
    assert caught.value.model == "gemini-3.6-flash"
