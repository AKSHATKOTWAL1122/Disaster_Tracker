"""Spec 002, R1: which errors are retried, how long we wait, and what the user is told."""

import urllib.error

import httpx
import httpx2
import pytest

from conftest import Sleeps, google_error, http_error
from disaster_tracker.extract import ExtractionError
from disaster_tracker.retry import (
    LLM_RETRY,
    NOMINATIM_RETRY,
    RetryPolicy,
    call_with_retry,
    describe,
    is_transient_http_error,
    is_transient_llm_error,
    retry_hint,
)


class Flaky:
    """Fails with the given errors in turn, then returns 'done'. Records the attempt numbers."""

    def __init__(self, *errors: BaseException):
        self.errors = list(errors)
        self.attempts: list[int] = []

    def __call__(self, attempt: int) -> str:
        self.attempts.append(attempt)
        if self.errors:
            raise self.errors.pop(0)
        return "done"


# ------------------------------------------------------------------- Gemini ----

@pytest.mark.parametrize("make_error", [
    lambda: google_error(429),
    lambda: google_error(500),
    lambda: google_error(503),
    lambda: httpx.ConnectError("connection refused"),
    lambda: httpx.ReadTimeout("read timed out"),
    lambda: TimeoutError("timed out"),
    lambda: httpx2.ConnectTimeout("timed out"),
    lambda: httpx2.ReadTimeout("timed out"),
    lambda: httpx2.ConnectError("connection refused"),
], ids=["429", "500", "503", "httpx-connect", "httpx-timeout", "timeout", "httpx2-connect-timeout",
        "httpx2-read-timeout", "httpx2-connect"])
def test_transient_gemini_errors_are_retried(make_error):
    """S002-1.1: rate limit, 5xx, timeouts and connection failures from the real library count as transient.

    google-genai raises httpx2 errors when httpx2 is installed (it is): a real timeout during spec 003's
    verification was httpx2.ConnectTimeout, which the spec 002 check missed (spec 002 design, A1).
    """
    assert is_transient_llm_error(make_error())


def test_gemini_retries_wait_2_4_8_seconds_and_stop_at_4_attempts():
    """S002-1.1: up to 4 attempts, waiting 2 s, 4 s and 8 s before the retries."""
    sleeps = Sleeps()
    fn = Flaky(google_error(503), google_error(503), google_error(429))
    assert call_with_retry(fn, policy=LLM_RETRY, is_transient=is_transient_llm_error, sleep=sleeps) == "done"
    assert fn.attempts == [1, 2, 3, 4]
    assert sleeps == [2, 4, 8]


@pytest.mark.parametrize("make_error", [
    lambda: google_error(400),
    lambda: google_error(401),
    lambda: google_error(403),
    lambda: google_error(404),
    lambda: ExtractionError("the answer did not match the event schema"),
    lambda: ValueError("something else"),
], ids=["400-invalid", "401-key", "403-permission", "404-model", "schema", "other"])
def test_other_gemini_errors_are_not_retried(make_error):
    """S002-1.2: bad key, no permission, unknown model, invalid request, or an answer that doesn't fit: one try."""
    err = make_error()
    assert not is_transient_llm_error(err)
    sleeps = Sleeps()
    fn = Flaky(err)
    with pytest.raises(type(err)):
        call_with_retry(fn, policy=LLM_RETRY, is_transient=is_transient_llm_error, sleep=sleeps)
    assert fn.attempts == [1] and sleeps == []


def test_gemini_retry_delay_is_read_from_the_error():
    """S002-1.4: Gemini's retryDelay (inside the error text) is honoured: wait at least that long."""
    err = google_error(429, retry_delay="37s")
    assert retry_hint(err) == 37
    sleeps = Sleeps()
    call_with_retry(Flaky(err), policy=LLM_RETRY, is_transient=is_transient_llm_error, sleep=sleeps)
    assert sleeps == [37]


def test_a_server_asking_for_more_than_60_seconds_stops_the_retries():
    """S002-1.4: if the server asks for more than 60 s, stop trying and report the error."""
    sleeps = Sleeps()
    fn = Flaky(google_error(429, retry_delay="3600s"))
    with pytest.raises(Exception, match="429") as caught:
        call_with_retry(fn, policy=LLM_RETRY, is_transient=is_transient_llm_error, sleep=sleeps)
    assert fn.attempts == [1] and sleeps == []
    assert caught.value.__notes__ == ["gave up after 1 attempt"]


def test_a_short_server_hint_never_shortens_the_backoff():
    """S002-1.4: the wait is at least the hint and at least the normal backoff."""
    policy = RetryPolicy(max_attempts=4)
    assert policy.delay_before(3, hint=1) == 4
    assert policy.delay_before(3, hint=9) == 9
    assert policy.delay_before(2, hint=60) == 60 and policy.delay_before(2, hint=61) is None


def test_after_the_last_attempt_the_error_says_how_many_were_made():
    """S002-1.6: the last error is re-raised unchanged, with the number of attempts added."""
    fn = Flaky(*(TimeoutError(f"timeout {n}") for n in range(1, 5)))
    with pytest.raises(TimeoutError, match="timeout 4") as caught:
        call_with_retry(fn, policy=LLM_RETRY, is_transient=is_transient_llm_error, sleep=Sleeps())
    assert fn.attempts == [1, 2, 3, 4]
    assert describe(caught.value) == "TimeoutError: timeout 4 (gave up after 4 attempts)"


# ---------------------------------------------------------------- Nominatim ----

@pytest.mark.parametrize("err", [http_error(408), http_error(429), http_error(500), http_error(502), http_error(503),
                                 http_error(504), urllib.error.URLError(OSError("no route to host")),
                                 TimeoutError("timed out"), ConnectionResetError("reset")],
                         ids=["408", "429", "500", "502", "503", "504", "urlerror", "timeout", "reset"])
def test_transient_nominatim_errors(err):
    """S002-1.3: 408, 429, 5xx, timeouts and connection failures are retried."""
    assert is_transient_http_error(err)


@pytest.mark.parametrize("err", [http_error(403), http_error(400), http_error(404), ValueError("bad JSON")],
                         ids=["403-blocked", "400", "404", "bad-json"])
def test_other_nominatim_errors_are_not_retried(err):
    """S002-1.3: any other HTTP error, 403 (blocked) above all, is not retried."""
    assert not is_transient_http_error(err)


def test_nominatim_retry_after_header_is_honoured():
    """S002-1.4: a Retry-After header in seconds sets the wait; the date form falls back to backoff."""
    sleeps = Sleeps()
    call_with_retry(Flaky(http_error(429, retry_after="10")), policy=NOMINATIM_RETRY,
                    is_transient=is_transient_http_error, sleep=sleeps)
    assert sleeps == [10]
    assert retry_hint(http_error(503, retry_after="Wed, 21 Oct 2026 07:28:00 GMT")) is None
