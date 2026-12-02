"""Every LLM request logged, retried when it can help, and never paid for twice (spec 002, R1–R4).

`LoggedExtractor` wraps any Extractor (normally GeminiExtractor):

    1. stored `ok` answer for (fingerprint, requested model, prompt version)?  -> reuse it, no request
    2. otherwise ask, up to 4 attempts. Each request gets its own llm_calls row, saved at once,
       outside the article's transaction, so it survives if the article is never saved.
    3. after a successful request, warn if the model that answered isn't the one asked for, or
       isn't the one that answered last time (constitution rule 6).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import fingerprint
from disaster_tracker.extract import PROMPT_VERSION, Extraction, ExtractionError, Extractor
from disaster_tracker.models import LLMCall, as_utc, utcnow
from disaster_tracker.retry import LLM_RETRY, RetryPolicy, call_with_retry, describe, is_transient_llm_error
from disaster_tracker.schema import DisasterEvent

OK, ERROR, INVALID = "ok", "error", "invalid"


class LoggedExtractor:
    """An Extractor that reuses stored answers, retries transient failures and logs every request."""

    def __init__(
        self,
        inner: Extractor,
        sessions: sessionmaker[Session],
        *,
        requested_model: str,
        retry: RetryPolicy = LLM_RETRY,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utcnow,
    ):
        self.inner = inner
        self.requested_model = requested_model
        self._sessions = sessions
        self._retry = retry
        self._sleep = sleep
        self._clock = clock
        self._now = now

    def extract(self, text: str) -> Extraction:
        fp = fingerprint(text)
        if (stored := self._stored_answer(fp)) is not None:
            return stored

        def attempt(number: int) -> Extraction:
            started, t0 = self._now(), self._clock()
            try:
                result = self.inner.extract(text)
            except Exception as err:
                self._log(fp, text, number, started, t0, error=err)
                raise
            return replace(result, llm_call_id=self._log(fp, text, number, started, t0, result=result))

        result = call_with_retry(attempt, policy=self._retry, is_transient=is_transient_llm_error, sleep=self._sleep)
        return replace(result, warnings=self._model_warnings(result))

    # ------------------------------------------------------------------ stored answers ----

    def _stored_answer(self, fp: str) -> Extraction | None:
        """The newest `ok` answer for this text, model asked for and prompt version (S002-3.1–3.3)."""
        with self._sessions() as session:
            row = session.scalars(
                select(LLMCall)
                .where(LLMCall.article_fingerprint == fp, LLMCall.requested_model == self.requested_model,
                       LLMCall.prompt_version == PROMPT_VERSION, LLMCall.status == OK)
                .order_by(LLMCall.id.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        return Extraction(
            events=[DisasterEvent.model_validate(e) for e in row.events or []],
            model=row.served_model or row.requested_model,      # the model that answered back then (S002-3.4)
            prompt_version=row.prompt_version,
            raw=row.raw_output,
            llm_call_id=row.id,
            cached=True,
        )

    # --------------------------------------------------------------------------- the log ----

    def _log(self, fp: str, text: str, attempt: int, started: datetime, t0: float, *,
             result: Extraction | None = None, error: BaseException | None = None) -> int:
        """Save one llm_calls row in its own transaction and return its ID (S002-2.1, 2.2)."""
        raw = result.raw if result is not None else getattr(error, "raw", None)
        usage: dict[str, Any] = (raw or {}).get("usage_metadata") or {}
        if result is not None:
            status, served = OK, result.model
        else:
            status, served = (INVALID if isinstance(error, ExtractionError) else ERROR), getattr(error, "model", None)
        row = LLMCall(
            article_fingerprint=fp,
            requested_model=self.requested_model,
            served_model=served,
            prompt_version=result.prompt_version if result is not None else PROMPT_VERSION,
            attempt=attempt,
            status=status,
            input_text=text,
            raw_output=raw,
            events=[e.model_dump() for e in result.events] if result is not None else None,
            error=describe(error) if error is not None else None,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            duration_ms=round((self._clock() - t0) * 1000),
            started_at=started,
        )
        with self._sessions.begin() as session:
            session.add(row)
            session.flush()
            return row.id

    # -------------------------------------------------------------------- model warnings ----

    def _model_warnings(self, result: Extraction) -> tuple[str, ...]:
        """Warn when the answering model isn't the one asked for, or changed since last time (S002-4.1, 4.2)."""
        warnings = []
        if result.model != self.requested_model:
            warnings.append(f"asked for {self.requested_model}, but {result.model} answered. "
                            f"Reports record {result.model}.")
        with self._sessions() as session:
            previous = session.scalars(
                select(LLMCall)
                .where(LLMCall.requested_model == self.requested_model, LLMCall.status == OK,
                       LLMCall.id < result.llm_call_id)
                .order_by(LLMCall.id.desc())
                .limit(1)
            ).first()
        if previous is not None and previous.served_model != result.model:
            warnings.append(
                f"the model answering {self.requested_model} has changed: {previous.served_model} answered on "
                f"{as_utc(previous.started_at):%Y-%m-%d}, {result.model} answered now. "
                "Figures from the two may not be comparable."
            )
        return tuple(warnings)
