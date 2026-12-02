# Spec 002 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Migrations.** Add `alembic`. Package-internal `migrations/` with baseline `0001` (spec 001
  schema) and `0002`. `init_db` creates, stamps or upgrades. Models for `llm_calls`, `geocode_cache`
  and `reports.llm_call_id`. `alembic.ini` for developers. [S002-8.1, 8.2, 8.3]
- [x] **T2 Retry core.** `RetryPolicy`, `call_with_retry`, transient checks for Gemini and HTTP,
  server hints, the "gave up after N attempts" note. A conftest guard that fails any real sleep.
  [S002-1.1, 1.2, 1.4, 1.6]
- [x] **T3 Nominatim retries.** `NominatimClient` retries through `call_with_retry`, keeping the rate
  limiter and User-Agent on every attempt. [S002-1.3, 1.4]
- [x] **T4 Gemini extractor.** `max_retries=1`; keep the raw reply and token counts; `ExtractionError`
  carries the raw reply. [S002-1.5, 2.1]
- [x] **T5 LoggedExtractor.** Stored answers, retries, one log row per request in its own transaction,
  model warnings. [S002-1.1, 1.2, 1.6, 2.1, 2.2, 3.1, 3.2, 3.3, 4.1, 4.2]
- [x] **T6 Pipeline.** `reports.llm_call_id`; `cached` and `warnings` in `IngestResult`. [S002-2.3, 3.4]
- [x] **T7 Geocode cache.** `CachedSearch`, `DT_GEOCODE_CACHE_DAYS`, UTC handling. [S002-5.1–5.5]
- [x] **T8 Regeocode.** `Place` protocol, `regeocode_failed()`, `dtrack regeocode`. [S002-6.1–6.4]
- [x] **T9 Batch.** Readers for `.txt`, `.jsonl` and folders; `run_batch()`; `dtrack batch` with
  summary, `--stop-after`, Control+C. [S002-7.1–7.5, 4.3]
- [x] **T10 CLI wiring.** Build the wrapped extractor and search for every command; print notes,
  warnings and "stored answer reused". [S002-3.4, 4.3]
- [x] **T11 Live checks.** A wrong model name gets exactly one request and no retry, through the real
  library. Look into dated model IDs (design §11).
- [x] **T12 Verify.** Full suite, lint, mutations, CLI runs end to end, README, roadmap status → Done.

## Verification (2026-12-03)

**Offline suite:** `uv run pytest` gave **162 passed**, 3 deselected (live tests), in about 2 s.
No network and no API key, as before. A new fixture also makes any real `time.sleep` fail, so no
test can wait for a real retry delay. That fixture caught a real bug during the build: an empty
fake-sleep recorder is falsy, so `sleep or time.sleep` fell back to really sleeping. Both places now
test `is None`. `uv run ruff check .`: clean.

**AC coverage:** 34 / 34 spec 002 criteria are named by at least one test, and spec 001's are still
covered (S001-4.1 is superseded by S002-8.4 and its tests moved there).

**Do the tests catch breakage?** Each behaviour below was broken on purpose, and the named test
failed. The code was restored afterwards.

| Mutation | Caught by |
|---|---|
| Stored-answer lookup removed | `test_the_same_text_is_answered_from_the_log_without_a_request` |
| Library retries left at `0` (Google's default of 5) | `test_the_library_makes_one_request_per_call` |
| 403 treated as transient | `test_nominatim_403_is_not_retried` |
| A server hint over 60 s still waited for | `test_a_server_asking_for_more_than_60_seconds_stops_the_retries` |
| Geocode errors stored as empty answers | `test_failed_requests_are_not_stored` |
| Geocode cache entries never expire | `test_an_old_answer_is_asked_again_and_replaced` |
| `error` calls reused as stored answers | `test_failed_and_invalid_calls_are_never_reused` |
| Model-change check switched off | `test_warns_when_the_answering_model_changes_between_runs` |
| Reports not linked to their LLM call | `test_each_report_links_to_the_llm_call_it_came_from` |
| Migration 0002 missing `reports.llm_call_id` | `test_running_every_migration_gives_the_schema_the_models_define` |
| Batch failure count not reset by a success | `test_three_failures_in_a_row_stop_the_batch` |
| Bad input counted towards stopping | `test_three_failures_in_a_row_stop_the_batch` |
| Regeocode overwrites an event's location | `test_a_fixed_report_never_overwrites_an_event_location` |
| Regeocode also retries `not_found` | `test_only_reports_with_an_error_are_tried_again` |

The first run missed the regeocode-overwrite mutation. The test matched the repaired report to the
same OSM object the event already had, so overwriting changed nothing visible. It was split into
two tests, and the mutation is now caught.

**Baseline migration = spec 001 schema:** Alembic compared migration `0001` with spec 001's
`models.py` (from commit 4ca9950) and found no differences.

**Upgrading a real spec 001 database:** the spec 001 code (a git worktree at 4ca9950) made a
database from the Assam sample: Dhemaji matched, Morigaon not found, Haflong a geocoding error.
The new `dtrack export` upgraded it in place to revision `0002`. All three reports kept their
values, and the new `llm_call_id` is empty. Then `dtrack regeocode` with real Nominatim fixed
Haflong (`relation 10052294`, the same object spec 001's verification found), gave its event the
point, stored the answer in `geocode_cache`, and exited 0.

**Real batch, run twice** (real Gemini `gemini-3.1-flash-lite` and Nominatim, a fresh database):
a JSON Lines file with the Assam sample, a stock-market story and a line with a typo (`pubished`).
- Run 1: Assam saved with 3 events (3 mapped). The stock story was saved with 0 events. The typo
  line was refused, naming the field. Exit 1, as one article failed.
- Run 2: both articles "already processed", no request to Gemini or Nominatim. Exit 1 again (the
  typo line is still there).
- `llm_calls`: 2 rows, both `ok`, asked for and answered by `gemini-3.1-flash-lite` (so no model
  warning), with tokens (263 in / 533 out for Assam) and timings (4.3 s and 0.8 s).
- Morigaon deaths came back `0`: the known defect from spec 001 amendment A1, unchanged, left for
  spec 003.

**Live tests** (`uv run pytest -m live`, the spec 002 ones):
- `test_an_unknown_model_gets_one_request_and_no_retry`: passed. A wrong model name through the
  real library raises `GoogleModelNotFoundError`, makes one request and one log row, and doesn't wait.
- `test_a_second_run_sends_nothing_to_gemini_or_nominatim`: passed. The real reply's text and token
  counts are logged, and the second run is answered entirely from the log and the geocode cache.
- S001-8.3 was not re-run. The batch run above showed its one known failure (Morigaon `0`) unchanged.

**Dated model IDs:** see [design §11](design.md#11-model-ids-does-a-dated-id-pin-the-model-parked-idea-from-spec-001).
The API refuses dated names (404), so there is nothing tighter to pin to. The reply also doesn't
say which dated version answered. That gap goes to spec 003.
