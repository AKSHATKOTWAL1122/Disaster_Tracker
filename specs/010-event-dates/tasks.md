# Spec 010 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 The request and the log**: `request_text`, `extract(text, published_on)`, the stored-answer key,
  `llm_calls.published_on`, migration 0007, the fingerprint. [S010-1.1–1.4, 5.2]
- [x] **T2 Callers**: ingest, batch and fetch (pipeline), reextract, eval. [S010-1.1, 1.3, 5.1]
- [x] **T3 The old-date check.** [S010-3.1]
- [x] **T4 Feed dates at their own offset.** [S010-4.1]
- [x] **T5 Gold articles; prompt 006.3 measured on them; the prompt fix, measured.** [S010-2.1–2.3]
- [x] **T6 Verify**: full suite, lint, mutations, `dtrack reextract` on spec 006's scratch database of real
  articles, live tests, README, roadmap, then commit.

## Verification (2026-12-05)

- **Tests**: 623 offline tests pass; `ruff check` clean. Every S010 criterion is named by a test
  (`tests/test_dates.py`, and `test_extract`, `test_migrations`, `test_recorded_scores`).
- **Mutations**: 27 faults put into the spec 010 code one at a time (no blank line, the weekday from the
  locale or off by one, the fingerprint ignoring the date line, stored answers or eval answers ignoring the
  date, ingest, eval or reextract sending no date, `input_text` or `published_on` not logged, 31 days, 30
  days flagged, past events flagged, a month counted from its first day, `old_date` medium, feed dates in
  UTC, `updated` ignored, list_rss dropping dates, the prompt losing "never guess a year"). 26 were caught.
  The first run caught 25: "the reextract plan ignores the date" survived because the test's only stored
  answer was dated, so the test now stores an undated one; it is caught. The survivor is equivalent:
  `published_on == None` instead of `IS NULL`, which SQLAlchemy itself writes as `IS NULL`.
- **Accuracy**: prompt 010.2 on all 21 gold articles, 3 runs: field accuracy 100% (006.3: 97.3%), every
  relative date right in every run (006.3: none), no false zero (006.3: 3). Nothing went from right to
  wrong. Design §8.
- **Real pages**: `dtrack reextract` on spec 006's scratch database of 8 fetched pages: every event date
  moved from 2023–2025 to the week the pages were published, and the two articles about the Sarov incident
  now merge into one event. The two Hermon weather stories still don't merge: flood vs storm (design §8).
  One change went the wrong way: an "Also Read" link line about floods in Lucknow, marked not current under
  006.3, is current again under 010.2 (undated, high confidence). It is the roadmap's parked "Also Read"
  defect; the note there now says it flips with prompt wording.
- **Migration**: the eval database (`data/disaster_tracker.db`, only `llm_calls` rows) was upgraded from
  0006 to 0007 by `dtrack eval`, its 378 rows kept; a copy was taken first.
- **Live** (`pytest -m live`, real Gemini, Nominatim, BBC Hindi, GDELT): 8 pass, including the new one: an
  article published on Wednesday 2026-03-11 gets "on Monday" as 2026-03-09 and "today" as 2026-03-11, and
  the logged row holds the date and the exact message.
