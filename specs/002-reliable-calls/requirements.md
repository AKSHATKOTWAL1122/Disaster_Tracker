# Spec 002: Reliable and cheap external calls

**Status:** Done (2026-12-03) · **Depends on:** 001 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Spec 001 works for one article at a time, with a person watching. It breaks down as soon
as there are many articles:

- One timeout or "rate limit exceeded" from Gemini or Nominatim loses the article. The
  Gemini library does retry, up to 6 times inside Google's SDK, but nothing sees or records
  those retries.
- If anything fails after Gemini has answered (Control+C during geocoding, a database error),
  running it again pays for Gemini again.
- The same place names ("Dhemaji", "Assam") are sent to Nominatim again for every article.
  Nominatim's usage policy asks clients to cache results.
- Nothing records what was sent to the LLM or what came back, so a strange number can't be
  traced to the raw answer, and spec 003 has nothing to measure.
- Google answers some model names with a different model (spec 001, amendment A1). Each
  report records the model that answered, but nobody is told when it changes.
- A geocoding error leaves a report without a point, with no way to try again short of
  deleting the article.
- There is no way to process a folder of articles.
- New tables are needed, and `reports` gains a column. `create_all` can't add a column to an
  existing database.

## Goal

Every call to Gemini and Nominatim is retried when retrying can help, recorded, and never
paid for twice. Users are told when the model changes. Failed geocodes can be retried. Many
articles can be processed in one command, and a failure partway through costs nothing to resume.

## User stories

- As a **user on the free tier**, a brief rate limit or server error doesn't lose my article,
  and an exhausted daily quota stops the batch instead of failing every remaining article.
- As a **user who pressed Control+C**, running the same command again doesn't pay for Gemini
  answers I already received.
- As an **analyst**, I can open the exact text Gemini returned for any report, with the model
  that answered and the tokens it used.
- As a **careful user**, I'm told when the model answering my requests is not the one I asked
  for, or is a different one from last time.
- As a **good citizen of OpenStreetMap**, I don't send Nominatim the same query twice.
- As a **user with many articles**, I can process a folder or a JSON Lines file in one command
  and see which articles failed.
- As a **user who will keep a database**, upgrading the program upgrades my database in place.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Re-extracting stored articles with a new model or prompt version | 003 (the harness needs it first) |
| Re-trying `not_found` geocodes. Retrying the same queries finds nothing new, and better place matching is spec 004's job | 004 |
| Fetching articles from the web, scheduled runs | 006 |
| Running requests in parallel. Nominatim allows 1 request per second, and the free Gemini tier has a per-minute limit | not planned |
| Changing the default model. Rule 8 says a model change must be measured | 003 |

## Supersedes

| Old AC | Replaced by | Why |
|---|---|---|
| S001-4.1 (four tables plus `hazard_types`) | S002-8.4 | The data model is unchanged, but there are now a log table, a cache table and Alembic's version table next to it |

## Requirements and acceptance criteria

### R1: Retry what can succeed on a second try

- **S002-1.1** WHEN a request to Gemini fails with a transient error (rate limit 429, server
  error 5xx, timeout or connection failure), THE SYSTEM SHALL try again, up to 4 attempts in
  total, waiting 2 s, 4 s and then 8 s before the retries.
- **S002-1.2** IF a request to Gemini fails with any other error (bad API key, no permission,
  unknown model, invalid request), or its answer does not match the event schema, THEN THE
  SYSTEM SHALL NOT try again.
- **S002-1.3** WHEN a request to Nominatim fails with HTTP 408, 429 or 5xx, a timeout or a
  connection failure, THE SYSTEM SHALL try the same query again, up to 3 attempts in total,
  waiting 2 s and then 4 s. Every attempt keeps the 1-second spacing and sends the User-Agent.
  Any other HTTP error (for example 403, which Nominatim uses to block a client) SHALL NOT be
  retried.
- **S002-1.4** WHEN the server says how long to wait (a `Retry-After` header in seconds, or
  Gemini's `retryDelay`), THE SYSTEM SHALL wait at least that long. IF it asks for more than
  60 s, THEN THE SYSTEM SHALL stop trying and report the error.
- **S002-1.5** THE SYSTEM SHALL switch off the Gemini library's own retries, so that every
  request sent to Gemini is one the system made and logged.
- **S002-1.6** WHEN every attempt fails, THE SYSTEM SHALL report the last error and the number
  of attempts made.

### R2: Log every LLM request

- **S002-2.1** WHEN the system sends a request to the LLM, THE SYSTEM SHALL store one row in
  `llm_calls` for it, including each retry. The row holds: the article's fingerprint, the input
  text, the model asked for, the model that answered, the prompt version, the attempt number,
  the status (`ok`, `error` or `invalid`), the raw answer, the parsed events, the error message,
  the input and output token counts, the duration and the start time.
- **S002-2.2** THE SYSTEM SHALL save each `llm_calls` row as soon as the request ends, outside
  the article's transaction, so the row is kept even when the article is not saved.
- **S002-2.3** WHEN reports are saved, THE SYSTEM SHALL link each one to the `llm_calls` row
  whose answer it came from (`reports.llm_call_id`).

### R3: Never pay twice for the same answer

- **S002-3.1** WHEN an article's text (by fingerprint) already has an `ok` answer for the same
  requested model and prompt version, THE SYSTEM SHALL use that answer and SHALL NOT call the LLM.
- **S002-3.2** IF the requested model or the prompt version is different, THEN THE SYSTEM SHALL
  NOT use the stored answer.
- **S002-3.3** THE SYSTEM SHALL never use a call with status `error` or `invalid` as a stored answer.
- **S002-3.4** WHEN a stored answer is used, THE SYSTEM SHALL say so in its output, and the saved
  reports SHALL record the model that answered originally and link to that call.

### R4: Tell the user when the model changes

- **S002-4.1** WHEN the model that answered differs from the model asked for, THE SYSTEM SHALL
  warn the user and name both.
- **S002-4.2** WHEN the model that answered differs from the one that answered the previous
  successful request for the same requested model, THE SYSTEM SHALL warn the user, naming both
  models and the date of the previous request.
- **S002-4.3** THE SYSTEM SHALL print warnings to standard error, and a batch SHALL print each
  distinct warning once. A warning SHALL NOT stop processing.

### R5: Ask Nominatim each question once

- **S002-5.1** WHEN Nominatim answers a query, THE SYSTEM SHALL store its whole answer (all
  hits, or none) in `geocode_cache`, keyed by geocoder, normalised query text and country code.
- **S002-5.2** WHEN the same query and country code are searched again within
  `DT_GEOCODE_CACHE_DAYS` days (default 90), THE SYSTEM SHALL use the stored answer, and SHALL
  NOT contact Nominatim or wait for the rate limiter.
- **S002-5.3** WHEN the stored answer is older than that, THE SYSTEM SHALL ask Nominatim again
  and replace the stored answer.
- **S002-5.4** THE SYSTEM SHALL NOT store failed requests in the cache.
- **S002-5.5** THE SYSTEM SHALL apply the attempt order and the street filter to stored answers
  exactly as to fresh ones.

### R6: Retry failed geocodes

- **S002-6.1** WHEN the user runs `dtrack regeocode`, THE SYSTEM SHALL geocode again every report
  whose `geocode_status` is `error`, and no other report. It SHALL NOT call the LLM or need an
  API key.
- **S002-6.2** *(superseded by S005-4.5)* WHEN a retried report now matches, THE SYSTEM SHALL store the match as ingest
  does (status, precision, query, shared location), clear the error, and give the report's event
  that location if the event has none.
- **S002-6.3** THE SYSTEM SHALL save each report in its own transaction. A report that fails again
  keeps status `error` with the new message, and other reports are still saved.
- **S002-6.4** WHEN `dtrack regeocode` finishes, THE SYSTEM SHALL re-export the GeoJSON and print
  how many reports were fixed, were not found, and still fail.

### R7: Process many articles

- **S002-7.1** WHEN the user runs `dtrack batch PATH...`, THE SYSTEM SHALL ingest every article
  found. A `.jsonl` file holds one article per line (`text` is required; `url`, `title`, `outlet`
  and `published` are optional). A folder gives its `.txt` and `.jsonl` files in name order. Any
  other file is one plain-text article.
- **S002-7.2** IF an article can't be processed (bad JSON, unknown field, bad date, empty text,
  LLM or database failure), THEN THE SYSTEM SHALL report it with its file and line number and
  go on to the next article.
- **S002-7.3** IF 3 articles in a row fail with an LLM or database error (change with
  `--stop-after N`), THEN THE SYSTEM SHALL stop and count the remaining articles as not attempted.
  Bad input does not count towards this limit.
- **S002-7.4** WHEN the batch ends, THE SYSTEM SHALL export the GeoJSON once and print how many
  articles were saved (with their event count), were already processed, failed, and were not
  attempted. The exit status SHALL be 0 only if every article was saved or already processed,
  and 1 otherwise.
- **S002-7.5** IF the batch is interrupted with Control+C, THEN THE SYSTEM SHALL keep the
  articles already saved, export the GeoJSON, print the summary so far, and exit with status 130.

### R8: Upgrade the database in place

- **S002-8.1** WHEN the system opens a database created by spec 001, THE SYSTEM SHALL upgrade it
  to the current schema in place and keep every row.
- **S002-8.2** THE schema built by running every migration in order SHALL equal the schema the
  code defines, and the test suite SHALL fail if they differ.
- **S002-8.3** WHEN the system opens a database file that doesn't exist yet, THE SYSTEM SHALL
  create it at the current schema version.
- **S002-8.4** *(superseded by S004-9.2)* THE SYSTEM SHALL keep its data in four tables (`articles`, `reports`, `events`,
  `locations`) plus the `hazard_types` lookup table, as in spec 001. Next to them are only the
  `llm_calls` log, the `geocode_cache` and Alembic's `alembic_version`. *(Supersedes S001-4.1.)*
