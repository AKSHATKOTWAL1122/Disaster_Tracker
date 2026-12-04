# Spec 010: Event dates from the publication date

**Status:** Done · **Depends on:** 002, 003, 006 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

Numbered 010 because 007–009 are already named in earlier specs (007 is PostGIS). It is built before
them: spec 006's first real fetch found this defect, and automatic fetching makes it common.

## Context

The LLM has only ever been given the article text. A news page rarely writes its own date in the
text: it says "today", "last night", "on Friday" or "29 December", and the date is in the page's
metadata. Asked for a full date, `gemini-3.1-flash-lite` guesses the year. In spec 006's first real
fetch, 5 of the 7 dated articles got a wrong year (2023–2025 instead of 2026-12), each mapped with
high confidence ([spec 006 tasks, Verification](../006-automatic-ingestion/tasks.md)). Two weather stories
of the same rain didn't merge because their dates were two years apart.

The gold set never showed it: all 13 English gold articles open with a dateline ("JAIPUR, August 25,
2025:"), and the four local-language ones state their dates.

## Goal

Every article whose publication date is known is sent with it, and the LLM dates relative expressions
from it. An event marked current but dated long before its article is flagged for review. Measured.

## User stories

- As a person reading the map, I want a fetched event dated on the day it happened, so that I can
  trust "last week" filters and so that reports of one flood merge.
- As a person reviewing reports, I want an event that claims to be current but carries an old date
  flagged, so that a wrong year doesn't slip onto the map at high confidence.

## Out of scope

| Item | Where |
|---|---|
| Giving the LLM the save date when the publication date is unknown | Not planned: a pasted old article would be dated today. `dtrack ingest --published` exists |
| GDELT's dates: the time GDELT saw a page (UTC), not its publication | Not planned: the page's own date is used when the listing has none (S006-4.4) |
| Event end dates and multi-day events | Later, with real data |
| Correcting stored dates without a new LLM answer | Not planned: `dtrack reextract` (S003-7) asks again with the date |

**Supersedes:** none. S006-6.2 ("the article sent unchanged") still holds: the text is unchanged, and
the date goes on a line before it.

## Acceptance criteria

### R1: The publication date goes with the article

- **S010-1.1** WHEN an article with a publication date is sent to the LLM, from `dtrack ingest`, `batch`,
  `fetch`, `reextract` or `eval`, THE SYSTEM SHALL send a line `Published: <weekday>, <YYYY-MM-DD>` (the
  weekday in English), a blank line, and then the article text unchanged. The article saved, and the text
  the checks read, SHALL be the article text alone.
- **S010-1.2** WHEN an article has no publication date, THE SYSTEM SHALL send the article text alone, as
  before.
- **S010-1.3** A stored answer (S002-3.1) and a stored eval answer (S003-4.2) SHALL be reused only for the
  same text, publication date (or none), model asked for and prompt version. Each `llm_calls` row SHALL
  record the publication date sent (`published_on`) and the exact message sent (`input_text`).
- **S010-1.4** The prompt fingerprint (S001-2.5) SHALL cover the date line's wording, so changing it
  needs a new prompt version.

### R2: Dates resolved from it, measured

- **S010-2.1** The prompt SHALL tell the LLM to date "today", "yesterday", "last night", weekdays and dates
  without a year from the publication date, and never to guess a year.
- **S010-2.2** The gold set SHALL include synthetic articles with no dateline and no year for their events,
  in English and in at least one other language: weekdays, "today" and "last night", and a day and month
  in the previous year (an article published in early January about late December).
- **S010-2.3** **Known defect to fix and measure:** with prompt 006.3, events dated only relatively get a
  guessed year. With the prompt this spec ships, the recorded score (S003-8.1) SHALL have every `date` of
  the gold articles of S010-2.2 right in every run, no false zero for deaths, and no field's accuracy lower
  than prompt 006.3's, both recorded on the same gold set.

### R3: An old date on a current event is flagged

- **S010-3.1** IF an event marked current (`is_current_event`) is dated more than 30 days before its
  article's publication date, or before the day it was saved when it has none, THEN THE SYSTEM SHALL flag
  it `old_date` with low confidence, so it goes to the review queue (S003-6.2). A month-only date counts
  from the month's last day. An event not marked current SHALL NOT get this flag.

### R4: Feed dates in the publisher's time zone

- **S010-4.1** WHEN an RSS or Atom entry's date carries a UTC offset, its publication date SHALL be the
  date at that offset (the publisher's own date), not the UTC date: `Fri, 05 Dec 2026 01:30:00 +0530` is
  2026-12-05. A date without an offset SHALL be taken as written.

### R5: Stored articles and the database

- **S010-5.1** WHEN `dtrack reextract` re-extracts a stored article (S003-7), THE SYSTEM SHALL send the
  article's stored publication date with it.
- **S010-5.2** A database made by spec 006 SHALL be upgraded in place: `llm_calls` gains `published_on`,
  empty for the rows already there, and every row is kept.
