# Spec 002 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

New and changed modules. Everything from spec 001 not listed here is unchanged.

```
src/disaster_tracker/
  retry.py        RetryPolicy, call_with_retry, which errors are transient       R1
  llm_calls.py    LoggedExtractor: stored answer → else call with retries,
                  one llm_calls row per request, model-change warnings          R1–R4
  geocache.py     CachedSearch: a SearchFn that asks the geocode_cache first    R5
  regeocode.py    regeocode_failed(): retry reports with geocode_status=error  R6
  batch.py        read articles from .txt / .jsonl / folders; run_batch()     R7
  migrations/     Alembic environment and one migration per schema change     R8
  extract.py      (changed) library retries off; raw answer and tokens kept    R1.5, R2.1
  geocode.py      (changed) Nominatim retries; geocode_event takes any Place   R1.3, R6
  models.py       (changed) LLMCall, GeocodeCacheEntry, reports.llm_call_id    R2, R5
  db.py           (changed) init_db creates or upgrades through Alembic        R8
  pipeline.py     (changed) report → llm_call link; cached/warnings in result  R2.3, R3.4
  cli.py          (changed) `batch` and `regeocode`; wraps extractor and search R4.3, R6, R7
alembic.ini       for developers: `uv run alembic revision --autogenerate -m ...`
```

How the pieces wrap each other at run time:

```
ingest_article ──► LoggedExtractor ──► GeminiExtractor ──► Gemini API
                   (stored answer?     (max_retries=1:
                    retries, log,       no hidden retries)
                    model warnings)
               ──► geocode_event ──► CachedSearch ──► NominatimClient ──► Nominatim
                                     (geocode_cache)  (retries + 1 req/s)
```

The CLI builds this chain. `ingest_article` itself is unchanged in shape: it still takes any
`Extractor` and any `SearchFn`, so spec 001's tests run against it as before.

## 2. Retries (R1)

```python
@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    base_delay: float = 2.0     # wait before the 2nd attempt; doubles each time
    max_delay: float = 60.0     # a server asking for longer than this means "give up"

LLM_RETRY       = RetryPolicy(max_attempts=4)   # waits 2, 4, 8 s
NOMINATIM_RETRY = RetryPolicy(max_attempts=3)   # waits 2, 4 s
```

Wait before attempt *n* (n ≥ 2): `base_delay × 2^(n−2)`, capped at `max_delay`. If the error
carries a server hint, wait `max(backoff, hint)`. If the hint is over `max_delay`, stop.

**Which errors are transient:**

| Source | Retried | Not retried |
|---|---|---|
| Gemini via `langchain-google-genai` | any error with `is_retryable = True`. The library sets this on rate limit (429), server error (5xx), timeout and connection errors. Also `httpx.TransportError` and, since [A1](#a1-2026-12-03-gemini-requests-had-no-time-limit-and-real-timeouts-were-not-retried), `httpx2.TransportError`, `TimeoutError` and `ConnectionError`, because network failures reach us unwrapped | 400, 401, 403, 404, context overflow, `ExtractionError` (answer doesn't fit the schema) |
| Nominatim via `urllib` | `HTTPError` 408, 429, 500, 502, 503, 504; `URLError` (DNS or connection failure); `TimeoutError`; `ConnectionError` | other `HTTPError`s, mainly 403 (blocked); bad JSON |

**Server hints:** the `Retry-After` header (seconds form; the date form is ignored and the
normal backoff is used), and Gemini's `retryDelay`. Google returns it inside the error text, for
example `'retryDelay': '37s'`, so it is found with a regular expression over the error and its cause.

**Why no random jitter:** jitter spreads out many clients retrying at once. This is one
process making one request at a time, so jitter would only make the tests harder to write.

**Why the library's retries are switched off (S002-1.5):** `ChatGoogleGenerativeAI` defaults to
`max_retries=6`, carried out inside Google's SDK. We couldn't log those attempts, the SDK
ignores Gemini's `retryDelay` (the library's own docs say so), and stacking our retries on
top of the SDK's would mean up to 4 × 6 = 24 requests. The library's docs say `max_retries=1`
means a single request; `0` means "use Google's default". So we set `1`.

**Error message after the last attempt (S002-1.6):** the last exception is re-raised unchanged,
with a note added (`err.add_note("gave up after 4 attempts")`). Keeping the original type means
callers and tests still see `TimeoutError` or `GoogleRateLimitError`. The CLI prints the notes.

## 3. LLM call log and stored answers (R2, R3, R4)

### `llm_calls`

| column | type | notes |
|---|---|---|
| id | int PK | |
| article_fingerprint | char(64), not null | same fingerprint as `articles.fingerprint`. Not a foreign key: the call is logged before the article exists, and is kept if the article is never saved |
| requested_model | text, not null | the configured name (`DT_LLM_MODEL`) |
| served_model | text | the model the API says answered. Null when no answer came back |
| prompt_version | text, not null | |
| attempt | int, not null | 1, 2, … within one extraction |
| status | text, not null | `ok` / `error` (no usable reply) / `invalid` (reply didn't fit the schema) |
| input_text | text, not null | the article text sent. The system prompt is identified by `prompt_version` |
| raw_output | JSON | the reply message: `content`, `response_metadata`, `usage_metadata` |
| events | JSON | the parsed events (`DisasterEvent.model_dump()` per event); only when `ok` |
| error | text | `Type: message` when not `ok` |
| input_tokens, output_tokens | int | from `usage_metadata`, when the API reports them |
| duration_ms | int, not null | |
| started_at | timestamp (UTC), not null | |
| | index (article_fingerprint, requested_model, prompt_version, status) | the stored-answer lookup |

The input text is stored even though `articles.text` usually has it too. If the article is
never saved, the log row is the only copy of what was sent. Spec 003 can then re-score any
logged answer without the article table.

### `LoggedExtractor.extract(text)`

```
fp = fingerprint(text)
1. newest llm_calls row with (fp, requested_model, PROMPT_VERSION, status = ok)?
     → rebuild the events from row.events, return it with cached=True   (no request; S002-3.1)
2. for attempt in 1..4:
     call inner.extract(text), timed
     write one llm_calls row, in its own transaction                       (S002-2.1, 2.2)
     ok        → model warnings (below), return with llm_call_id
     transient → wait (§2), next attempt
     otherwise → add note, raise
```

Step 1 is keyed on the model *asked for*, because the model that will answer isn't known before
asking. The row says which model really answered, and that is what the reports record (S002-3.4).

**Model warnings (S002-4.1, 4.2)** are computed after each successful request:
- `served_model != requested_model` → "asked for X, but Y answered".
- The previous `ok` row for the same `requested_model` (any article) has a different
  `served_model` → "the model answering X changed: Y answered on <date>, Z answered now".

The comparison is exact. A name with an extra version suffix (`…-001`) also triggers the first
warning. That costs a line of output, and hiding it would mean guessing which suffixes are harmless.

A stored answer produces no warnings, because no request was made.

### What `Extraction` carries now

```python
@dataclass(frozen=True)
class Extraction:
    events: list[DisasterEvent]
    model: str                        # the model that answered
    prompt_version: str = PROMPT_VERSION
    raw: dict | None = None           # JSON-safe copy of the reply message (GeminiExtractor)
    llm_call_id: int | None = None    # set by LoggedExtractor
    cached: bool = False              # True: a stored answer, no request made
    warnings: tuple[str, ...] = ()    # model warnings for the user
```

`ExtractionError` gains `raw` and `model`, so an `invalid` row still records what came back.

## 4. Geocode cache (R5)

### `geocode_cache`

| column | type | notes |
|---|---|---|
| id | int PK | |
| geocoder | text, not null | `nominatim` |
| query | text, not null | as first sent, for reading |
| query_key | text, not null | `normalize_text(query)`: NFKC, case-folded, spaces collapsed |
| country_code | text, not null | lower case; **`""` when the search had no country** |
| hits | JSON, not null | Nominatim's whole answer: a list, possibly empty |
| fetched_at | timestamp (UTC), not null | |
| | **unique (geocoder, query_key, country_code)** | |

**Why `""` and not NULL for "no country":** in SQL, NULL never equals NULL, so a unique
constraint lets any number of `(nominatim, "dhemaji", NULL)` rows in. That holds in SQLite and
PostgreSQL alike (rule 12).

**Why store all hits, not our chosen match (S002-5.5):** the street filter depends on whether the
query is the landmark. The same query text can be a place in one event and a landmark in
another. Storing Nominatim's answer and choosing afterwards keeps `geocode_event` the single
place where choices are made.

**Why empty answers are stored:** "Nominatim has nothing for this" is an answer, and asking again
the next day would get the same one. The 90-day limit (S002-5.3) lets OpenStreetMap edits in
eventually. Errors are never stored (S002-5.4).

**Timestamps:** SQLite returns `DateTime(timezone=True)` values without their timezone. They were
written as UTC, so `as_utc()` puts UTC back before comparing ages. PostgreSQL returns them with a
timezone already, and `as_utc()` leaves those alone.

`CachedSearch` writes each answer in its own short transaction. It isn't part of the article's
transaction (rule 11 is about the article's data). A Nominatim answer is valid whether or not the
article is saved, and keeping it means a re-run doesn't ask again. If two processes store the same
key at once, the unique constraint rejects the second one and it is ignored.

## 5. Retrying failed geocodes (R6)

`geocode_event` and `build_attempts` only read `place`, `search_names`, `landmark`, `district`,
`state` and `country_code`. Spec 002 types them against a small `Place` protocol, so a stored
`Report` can be geocoded again without rebuilding a `DisasterEvent`.

```
for each report with geocode_status = 'error' (oldest first):
    outcome = geocode_event(report, search)        # outside any transaction, like ingest
    one transaction:
        matched   → location (get-or-create by OSM object, as at ingest), status, precision, query,
                    error = NULL; event.location = location if the event has none
        not_found → status = not_found, error = NULL
        error     → status stays error, error = the new message
```

The event's location is only filled in when it is empty. In this spec each event has exactly one
report, so that is always the case. Once spec 005 merges reports, an event's location will be
chosen from all of its reports, and one repaired report must not overwrite it.

## 6. Batch (R7)

```
dtrack batch PATH [PATH ...] [--stop-after N]
```

**Input.** A `.jsonl` file is one article per non-blank line:
```json
{"text": "...", "url": "https://...", "title": "...", "outlet": "...", "published": "2025-07-04"}
```
Unknown keys are refused, so a typo like `"pubished"` is reported instead of silently losing the
date. A folder gives its `.txt` and `.jsonl` files (not subfolders) in name order. Any other file
is one plain-text article. Items are labelled `file.txt` or `file.jsonl:3` (line number).

All items are read before the first article is processed, so progress can show `[3/10]`. Article
files are small, so this costs little memory. A bad line becomes a failed item and doesn't stop the file.

**Run.** Each article goes through `ingest_article` with the same extractor and search objects,
so the stored answers, the geocode cache and the rate limiter are shared across the batch.

| Outcome | Counted as | Counts towards `--stop-after` |
|---|---|---|
| saved | saved (+ events, + mapped events) | resets it to 0 |
| duplicate | already processed | resets it to 0 |
| bad input (JSON, field, date, empty text, unreadable file) | failed | no |
| any other exception (LLM, database) | failed | yes |
| after the stop, or after Control+C | not attempted | — |

Stopping after 3 failures in a row is aimed at an exhausted daily quota. Every remaining article
would fail too, each after 14 seconds of retries.

**Control+C** stops after the current article. That article's transaction is rolled back, but its
`llm_calls` row is already saved, so re-running the same command reuses the answer and skips
every finished article as a duplicate.

GeoJSON is exported once, at the end (also after a stop or an interruption).

## 7. Database migrations (R8)

Alembic, with the migration scripts inside the package (`disaster_tracker/migrations/`), so an
installed `dtrack` finds them. `init_db(engine)`:

| Database state | What happens |
|---|---|
| no tables | `create_all`, then stamp the latest revision (fast; this is the path tests use) |
| tables but no `alembic_version` | a spec 001 database: stamp `0001`, then upgrade to the latest |
| `alembic_version` present | upgrade to the latest (does nothing if already there) |

Then `hazard_types` is re-seeded, as before.

- `0001_spec001_baseline`: the spec 001 schema, as `create_all` made it.
- `0002_spec002_llm_log_and_geocode_cache`: `llm_calls`, `geocode_cache`, `reports.llm_call_id`.

`render_as_batch=True` lets Alembic change SQLite tables (SQLite can't `ALTER` a column in place;
batch mode copies the table). On PostgreSQL the same scripts use plain `ALTER TABLE` (rule 12).

`reports.llm_call_id` has no foreign key constraint. Adding one in SQLite means rebuilding the
`reports` table, and spec 001 reports have no call to point to anyway. The link is enforced by the
code that writes it, and spec 007 can add the constraint on PostgreSQL.

**The check (S002-8.2):** a test runs every migration on an empty database and asks Alembic to
compare the result with the models (`compare_metadata`). Any difference fails the test, so a model
change without a migration can't be merged.

## 8. Configuration

| env var | default | |
|---|---|---|
| `DT_GEOCODE_CACHE_DAYS` | `90` | how long a stored Nominatim answer is reused. `0` = always ask again (answers are still stored) |

Retry counts and delays are constants in `retry.py`. Nobody has needed to change them yet.

## 9. CLI

```
dtrack ingest [FILE|-] [--url URL] [--title T] [--outlet NAME] [--published YYYY-MM-DD]
dtrack batch PATH [PATH ...] [--stop-after N]
dtrack regeocode
dtrack export
```

Exit codes as in spec 001, plus `130` for a batch interrupted by Control+C. `main()` also accepts
a `sleep` function so tests never really wait. A test fixture makes any real `time.sleep` call in
the offline suite fail.

## 10. Decisions

| # | Decision | Why | Revisit in |
|---|---|---|---|
| D1 | Retries in our code, library retries off | Every request logged; `retryDelay` honoured; no 4 × 6 stacking | — |
| D2 | One `llm_calls` row per request, retries included | Each request may cost money; the log should show all of them | — |
| D3 | Stored answers keyed on (fingerprint, requested model, prompt version) | The served model isn't known before asking. The row records which model answered | 003 |
| D4 | Geocode cache stores Nominatim's whole answer, empty answers included, for 90 days | §4 | 004 |
| D5 | Alembic now, with a baseline for spec 001 | This spec changes an existing table, and batch processing is when users start keeping a database | — |
| D6 | `reports.llm_call_id` without a database foreign key | §7 | 007 |
| D7 | No retry jitter | One client, one request at a time | — |
| D8 | Batch stops after 3 failures in a row | A spent quota otherwise fails every remaining article, slowly | — |

## 11. Model IDs: does a dated ID pin the model? (parked idea from spec 001)

Checked 2026-12-03 with the project's key. Listing models costs nothing, and the requests that
failed cost nothing.

**The model list shows a dated version for each name, but the API won't take it as a name:**

| Name | `version` in the model list | Request with that name |
|---|---|---|
| `gemini-3.1-flash-lite` | `3.1-flash-lite-05-2026` | answered; the reply says `gemini-3.1-flash-lite` |
| `gemini-3.1-flash-lite-05-2026` | (not listed) | 404 not found |
| `gemini-3.1-flash-lite-001` | (not listed) | 404 not found |
| `gemini-2.5-flash-001` | (not listed) | 404 not found |
| `gemini-2.5-flash-lite` | `001` | 404: "no longer available to new users. Please update your code to use models/gemini-3.5-flash-lite" |

So the Gemini API has no name that pins one dated version. The model name is as close as it gets.

**What this means for the model-change warning:** the reply gives the *name* that answered
(`gemini-3.1-flash-lite`), not the dated version (`3.1-flash-lite-05-2026`). If Google replaced
the model behind that name with a new dated version, the warnings in this spec (S002-4.1, 4.2)
would not notice. The model list does show the version (`models.get(name).version`, a free call).
Recording it with each request would catch that case. That is noted in the roadmap for spec 003,
whose consistency runs are where a silent change would show up first.

## 12. Amendments

Factual corrections made after this spec was Done. No acceptance criterion changed. See
[specs/README.md](../README.md#correcting-a-finished-spec).

### A1 (2026-12-03): Gemini requests had no time limit, and real timeouts were not retried

**What was wrong.** S002-1.1 retries timeouts, and §2 said network failures arrive as
`httpx.TransportError`. Two facts made that untrue with the real library:

1. `ChatGoogleGenerativeAI` defaults to `timeout=None`. A stalled connection never times out, so
   there was nothing to retry: the request waited forever.
2. The installed `google-genai` sends requests through **`httpx2`**, a renamed copy of `httpx`,
   when it is installed (it is, as a dependency). Its errors are `httpx2.ConnectTimeout`,
   `httpx2.ReadTimeout` and so on, and `httpx2.TransportError` is not `httpx.TransportError`. So
   a real timeout counted as permanent and was not retried.

The offline tests used Python's own `TimeoutError` and `httpx` errors, so they passed.

**Evidence.** During spec 003's verification, `dtrack eval` stopped on one Gemini request for
23 minutes with no CPU use and no log row. A request made with `timeout=0.05` raised
`httpx2.ConnectTimeout`, and `is_transient_llm_error` returned `False` for it.

**Changes.**
1. `GeminiExtractor` sets `timeout=LLM_TIMEOUT_SECONDS` (120 s). Replies take seconds; the
   slowest model measured averaged under a minute.
2. `_is_network_failure` accepts `httpx2.TransportError` as well as `httpx.TransportError`.
   After the fix, the same real timeout (`httpx2.ReadTimeout`) is transient.
3. New tests: `test_every_request_has_a_time_limit` and three `httpx2` cases in
   `test_transient_gemini_errors_are_retried`, both under S002-1.1.
