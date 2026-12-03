"""Try again when trying again can help (spec 002, R1; design §2).

One policy object and one loop, used for Gemini (by llm_calls.LoggedExtractor) and for
Nominatim (by geocode.NominatimClient). What counts as transient differs per service, so
each caller passes its own `is_transient` check.
"""

from __future__ import annotations

import importlib
import re
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass

# HTTP statuses worth another try: timeout, rate limit, and server-side failures.
TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

# Gemini puts its suggested wait inside the error text: ... 'retryDelay': '37s' ...
_RETRY_DELAY = re.compile(r"retryDelay['\"]?\s*:\s*['\"]?(\d+(?:\.\d+)?)s")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    base_delay: float = 2.0     # wait before the 2nd attempt; doubles for each one after
    max_delay: float = 60.0     # a server asking for longer than this means: give up

    def delay_before(self, attempt: int, hint: float | None = None) -> float | None:
        """Seconds to wait before `attempt` (2, 3, …), or None to stop trying (S002-1.4)."""
        backoff = min(self.max_delay, self.base_delay * 2 ** (attempt - 2))
        if hint is None:
            return backoff
        if hint > self.max_delay:
            return None
        return max(backoff, hint)


LLM_RETRY = RetryPolicy(max_attempts=4)          # waits 2, 4, 8 s (S002-1.1)
NOMINATIM_RETRY = RetryPolicy(max_attempts=3)    # waits 2, 4 s (S002-1.3)


def call_with_retry[T](
    fn: Callable[[int], T],
    *,
    policy: RetryPolicy,
    is_transient: Callable[[BaseException], bool],
    sleep: Callable[[float], None] | None = None,
) -> T:
    """Call `fn(attempt)` until it returns, the error isn't transient, or attempts run out.

    The last error is re-raised as it was, with a note saying how many attempts were made
    (S002-1.6). Its type doesn't change, so callers can still catch what they expect.
    """
    if sleep is None:                      # looked up at call time, so tests can block real sleeps
        sleep = time.sleep
    attempt = 1
    while True:
        try:
            return fn(attempt)
        except Exception as err:
            delay = None
            if attempt < policy.max_attempts and is_transient(err):
                delay = policy.delay_before(attempt + 1, retry_hint(err))
            if delay is None:
                err.add_note(f"gave up after {attempt} attempt{'s' if attempt != 1 else ''}")
                raise
            sleep(delay)
            attempt += 1


def describe(err: BaseException) -> str:
    """`Type: message (gave up after N attempts)`: the error as the user and the logs see it."""
    notes = "; ".join(getattr(err, "__notes__", ()))
    return f"{type(err).__name__}: {err}" + (f" ({notes})" if notes else "")


def retry_hint(err: BaseException) -> float | None:
    """How long the server asked us to wait, in seconds, if it said (S002-1.4)."""
    headers = getattr(err, "headers", None)
    if headers is not None:
        value = (headers.get("Retry-After") or "").strip()
        if value.isdigit():                # the HTTP-date form is ignored; normal backoff applies
            return float(value)
    for e in (err, err.__cause__):
        if e is not None and (match := _RETRY_DELAY.search(str(e))):
            return float(match.group(1))
    return None


def _is_network_failure(err: BaseException) -> bool:
    if isinstance(err, TimeoutError | ConnectionError):
        return True
    # google-genai uses httpx2 (a renamed copy of httpx) when it is installed, else httpx. Their network
    # errors reach us unwrapped, and httpx2.TransportError is not httpx.TransportError (spec 002 design, A1).
    for name in ("httpx", "httpx2"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        if isinstance(err, module.TransportError):
            return True
    return False


def is_transient_llm_error(err: BaseException) -> bool:
    """Gemini errors worth another try (S002-1.1, 1.2).

    langchain-core marks rate limits, 5xx, timeouts and connection errors `is_retryable`.
    Everything else (bad key, permission, unknown model, invalid request, an answer that
    doesn't fit the schema) would fail the same way again.
    """
    from disaster_tracker.extract import ExtractionError

    if isinstance(err, ExtractionError):
        return False
    if getattr(err, "is_retryable", False):
        return True
    code = getattr(err, "code", None)      # a raw google.genai APIError, should one get through
    if isinstance(code, int) and code in TRANSIENT_HTTP_STATUSES:
        return True
    return _is_network_failure(err)


def is_transient_http_error(err: BaseException) -> bool:
    """Nominatim (urllib) errors worth another try (S002-1.3). 403 means "blocked": never retried."""
    if isinstance(err, urllib.error.HTTPError):
        return err.code in TRANSIENT_HTTP_STATUSES
    if isinstance(err, urllib.error.URLError):   # DNS or connection failure, no HTTP status
        return True
    return _is_network_failure(err)
