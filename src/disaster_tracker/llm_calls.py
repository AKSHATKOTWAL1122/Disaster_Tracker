"""Every LLM request logged, retried when it can help, and never paid for twice (spec 002, R1–R4).

`LoggedExtractor` wraps any Extractor (normally GeminiExtractor):

    1. stored `ok` answer for (fingerprint, publication date, requested model, prompt version)?  -> reuse it
    2. otherwise ask, up to 4 attempts. Each request gets its own llm_calls row, saved at once,
       outside the article's transaction, so it survives if the article is never saved.
    3. after a successful request, warn if the model that answered isn't the one asked for, or
       isn't the one that answered last time (constitution rule 6).

Spec 003: each row also records the listed version of the model that answered (looked up once
per model name per run), and a version change behind the same model name is warned about.
`request()` asks without looking for a stored answer; `dtrack eval` uses it for repeated runs.

Spec 010: the publication date sent is part of the key, and `input_text` is the exact message sent.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.articles import fingerprint
from disaster_tracker.extract import PROMPT_VERSION, Extraction, ExtractionError, Extractor, request_text
from disaster_tracker.models import LLMCall, as_utc, utcnow
from disaster_tracker.retry import LLM_RETRY, RetryPolicy, call_with_retry, describe, is_transient_llm_error
from disaster_tracker.schema import DisasterEvent

OK, ERROR, INVALID = "ok", "error", "invalid"


def same_date(published_on: date | None) -> Any:
    """The condition "sent with this publication date": NULL matches only NULL (S010-1.3).

    Written per case, not with IS NOT DISTINCT FROM, so it is plain SQL in SQLite and PostgreSQL (rule 12).
    (SQLAlchemy would also turn `== None` into IS NULL; `is_` says so where it is read.)
    """
    return LLMCall.published_on.is_(None) if published_on is None else LLMCall.published_on == published_on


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
        versions: Callable[[str], str | None] | None = None,
    ):
        self.inner = inner
        self.requested_model = requested_model
        self._sessions = sessions
        self._retry = retry
        self._sleep = sleep
        self._clock = clock
        self._now = now
        # The inner extractor's version lookup, if it has one (GeminiExtractor does; fakes needn't).
        self._versions = versions if versions is not None else getattr(inner, "model_version", None)
        self._version_cache: dict[str, str | None] = {}
        self._pending_warnings: list[str] = []
        self.requests_made = 0            # llm_calls rows written by this object, retries included

    def extract(self, text: str, published_on: date | None = None) -> Extraction:
        """A stored answer if there is one (S002-3.1, S010-1.3), otherwise a new request."""
        if (stored := self._stored_answer(fingerprint(text), published_on)) is not None:
            return stored
        return self.request(text, published_on)

    def request(self, text: str, published_on: date | None = None) -> Extraction:
        """Ask the LLM, with retries, logging every request. Never uses a stored answer."""
        fp = fingerprint(text)
        sent = request_text(text, published_on)

        def attempt(number: int) -> Extraction:
            started, t0 = self._now(), self._clock()
            try:
                result = self.inner.extract(text, published_on=published_on)
            except Exception as err:
                served = getattr(err, "model", None)
                self._log(fp, sent, published_on, number, started, t0, error=err, version=self._version(served))
                raise
            result = replace(result, model_version=self._version(result.model))
            return replace(result, llm_call_id=self._log(fp, sent, published_on, number, started, t0, result=result,
                                                         version=result.model_version))

        result = call_with_retry(attempt, policy=self._retry, is_transient=is_transient_llm_error, sleep=self._sleep)
        return replace(result, warnings=tuple(self.take_warnings()) + self._model_warnings(result))

    def take_warnings(self) -> list[str]:
        """Warnings not yet handed out (a failed version lookup, S003-1.2). Each is returned once."""
        warnings, self._pending_warnings = self._pending_warnings, []
        return warnings

    # ------------------------------------------------------------------ model version ----

    def _version(self, name: str | None) -> str | None:
        """Listed version of `name`, looked up once per run; None if it can't be (S003-1.1, 1.2)."""
        if name is None or self._versions is None:
            return None
        if name not in self._version_cache:
            try:
                self._version_cache[name] = self._versions(name)
            except Exception as err:   # the answer is still good; only its version is unknown
                self._version_cache[name] = None
                self._pending_warnings.append(
                    f"couldn't look up the version of {name}, so it isn't recorded ({describe(err)}).")
        return self._version_cache[name]

    # ------------------------------------------------------------------ stored answers ----

    def _stored_answer(self, fp: str, published_on: date | None) -> Extraction | None:
        """The newest `ok` answer for this text, date, model asked for and prompt version (S002-3.1–3.3, S010-1.3)."""
        with self._sessions() as session:
            row = session.scalars(
                select(LLMCall)
                .where(LLMCall.article_fingerprint == fp, same_date(published_on),
                       LLMCall.requested_model == self.requested_model,
                       LLMCall.prompt_version == PROMPT_VERSION, LLMCall.status == OK)
                .order_by(LLMCall.id.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        return Extraction(
            events=[DisasterEvent.model_validate(e) for e in row.events or []],
            model=row.served_model or row.requested_model,      # the model that answered back then (S002-3.4)
            model_version=row.model_version,                     # and its version then (S003-1.4)
            prompt_version=row.prompt_version,
            raw=row.raw_output,
            llm_call_id=row.id,
            cached=True,
        )

    # --------------------------------------------------------------------------- the log ----

    def _log(self, fp: str, sent: str, published_on: date | None, attempt: int, started: datetime, t0: float, *,
             result: Extraction | None = None, error: BaseException | None = None,
             version: str | None = None) -> int:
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
            model_version=version,
            prompt_version=result.prompt_version if result is not None else PROMPT_VERSION,
            attempt=attempt,
            status=status,
            input_text=sent,                          # the exact message, date line included (S010-1.3)
            published_on=published_on,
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
            self.requests_made += 1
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
        if result.model_version is not None:
            with self._sessions() as session:
                same_model = session.scalars(
                    select(LLMCall)
                    .where(LLMCall.requested_model == self.requested_model, LLMCall.status == OK,
                           LLMCall.served_model == result.model, LLMCall.model_version.is_not(None),
                           LLMCall.id < result.llm_call_id)
                    .order_by(LLMCall.id.desc())
                    .limit(1)
                ).first()
            if same_model is not None and same_model.model_version != result.model_version:
                warnings.append(
                    f"the version of {result.model} has changed: {same_model.model_version} answered on "
                    f"{as_utc(same_model.started_at):%Y-%m-%d}, {result.model_version} answered now. "
                    "Figures from the two may not be comparable."
                )
        return tuple(warnings)
