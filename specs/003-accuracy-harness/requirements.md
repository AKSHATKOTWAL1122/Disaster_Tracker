# Spec 003: Accuracy harness

**Status:** Done (2026-12-03) · **Depends on:** 001, 002 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Specs 001 and 002 store what Gemini says, trace it to its article, and never pay for it twice.
Nothing yet says whether what Gemini says is right:

- There is no measure of accuracy. A prompt change, a new model or a silent update by Google
  can make the numbers better or worse, and nobody would know (constitution rule 8).
- The default model `gemini-3.1-flash-lite` gives deaths = `0` for "no deaths have been
  reported". That breaks rule 2 ("not reported is not zero"), and live test S001-8.3 fails on it.
  The fix is a prompt change, and a prompt change must be measured.
- The model was chosen from 3 runs of one article (spec 001, amendment A1). That's thin.
- A doubtful number goes straight onto the map. Nothing checks that it appears in the article,
  that the date isn't in the future, or that a total wasn't stored next to its parts.
- Gemini's reply names the model that answered, not its dated version. Google could update the
  model behind a name, and spec 002's warnings would not notice (spec 002 design §11).
- Changing the prompt or the model leaves every stored article with numbers from the old one.

## Goal

A labelled set of articles and a scorer measure every prompt and every model, including how often
the same model gives the same answer. The scores are recorded, and the test suite refuses a prompt
or default model that has no recorded score. The known false-zero defect is fixed and the fix is
measured. Doubtful numbers are flagged, given a confidence, and queued for a person. Stored articles
can be re-extracted after a change. Every request records the dated model version.

## User stories

- As the **developer**, I change the prompt, run one command, and see what got better and what got
  worse, field by field, against the last recorded score.
- As the **person choosing the model**, I see accuracy and run-to-run consistency for each
  candidate on the same articles.
- As an **analyst**, a number the article doesn't contain, or a 0, is flagged before I trust it.
- As a **reviewer**, I get a list of doubtful reports with the reason and the article's sentence,
  and I can accept them or take them off the map.
- As a **QGIS user**, I can style or filter dots by confidence.
- As a **user who keeps a database**, after a prompt fix I can re-extract my stored articles,
  paying only for the ones that need a new answer.
- As a **careful user**, I'm told when Google changes the model version behind a model name.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Location checks (point outside its district, wrong place with the same name) | 004 |
| Hand corrections of a figure, with an audit trail. Review here is accept or reject | later spec |
| Extending the hazard list (cold wave, glacial lake outburst flood, …). Now measurable, but a separate change | parked (roadmap) |
| Local-language gold articles | 006 |
| Confidence from several runs or from the model's own probabilities | not planned (design §6) |

## Supersedes

| Old AC | Replaced by | Why |
|---|---|---|
| S001-7.1 (one Point per current event with coordinates) | S003-6.5 | A reviewer can now take an event off the map. A rejected event stays in the database |

## Requirements and acceptance criteria

### R1: Record the dated model version

- **S003-1.1** WHEN Gemini answers a request (status `ok` or `invalid`), THE SYSTEM SHALL record in
  `llm_calls.model_version` the version that Gemini's model list gives for the model that answered
  (`models.get(name).version`, for example `3.1-flash-lite-05-2026`). It SHALL look up each model
  name at most once per run.
- **S003-1.2** IF the version lookup fails, THEN THE SYSTEM SHALL record no version, warn once per
  model name, and still use the answer.
- **S003-1.3** WHEN the version of the answering model differs from the version recorded for the
  previous successful request for the same requested model that was answered by the same model,
  THE SYSTEM SHALL warn the user, naming both versions and the date of the previous request.
- **S003-1.4** WHEN `dtrack ingest` prints its result, THE SYSTEM SHALL show the model version next
  to the model name, and a stored answer SHALL show the version recorded with it.

### R2: Gold set

- **S003-2.1** THE SYSTEM SHALL read a gold set from a folder in which each article is two files
  with the same name: `NAME.txt` (the article text, exactly) and `NAME.json` (the labels:
  `published`, `source`, `note`, `covers` and `events`). Each gold event gives the expected value of
  any of these fields: `event_type`, `landmark`, `place`, `district`, `state`, `country_code`,
  `date`, `deaths`, `displaced`, `shelters_damaged`, `is_current_event`, plus an optional `label`.
  A field left out is not scored. A JSON list gives several accepted values. `null` means "not
  reported".
- **S003-2.2** IF any gold file is unusable (a `.txt` without its `.json` or the reverse, invalid
  JSON, an unknown key, a hazard type the schema doesn't have, a figure that isn't a whole number
  ≥ 0 or `null`, a `published` date that isn't YYYY-MM-DD), THEN THE SYSTEM SHALL refuse the
  whole gold set, name the file and the problem, and send no request.
- **S003-2.3** THE project SHALL ship a gold set in `evaluation/gold/` of at least 12 articles,
  each marked `"source": "synthetic"`, that together cover every rule of the prompt and rule 2:
  several events in one article, "not reported" is `null`, an explicit zero, shelters counted
  apart from people, families not counted as people, roads and rivers as landmarks, an old event
  that is not current, an article with no disaster, unrelated headlines ignored, no adding up of
  numbers, numbers in words or in lakh, and a date known only to the month.
- **S003-2.4** THE gold set SHALL have a fingerprint that changes when any article text or any
  label changes, and only then.

### R3: Scoring one answer

- **S003-3.1** WHEN scoring an answer against a gold article, THE SYSTEM SHALL pair extracted events
  with gold events by location names (landmark, place and district, plus the extracted search
  names; the state when none of these is given). Pairs with the same hazard come first, then pairs
  sharing more names. Each event is paired at most once. Names are compared ignoring case,
  punctuation and spacing, and one name matches another that contains it as whole words.
- **S003-3.2** A paired event's field SHALL be correct when the extracted value matches an accepted
  value: place names as in 3.1 (the extracted name may contain the gold name), other text exactly
  after case and spacing, figures and `is_current_event` exactly. `null` matches only `null`.
- **S003-3.3** THE score SHALL give event recall (gold events paired ÷ gold events), event precision
  (extracted events paired ÷ extracted events), the accuracy of each field over paired events, and
  the headline **field accuracy**: correct fields ÷ all labelled fields of all gold events, where
  every field of an unpaired gold event counts as wrong.
- **S003-3.4** For each figure (`deaths`, `displaced`, `shelters_damaged`) THE score SHALL count:
  correct, wrong number, missed (a number expected, `null` given), invented (`null` expected, a
  number given), and among the invented the **false zeros** (`null` expected, `0` given).
- **S003-3.5** THE score SHALL list every wrong field (article, gold event label, accepted values,
  value given), every gold event not found and every extra event.

### R4: `dtrack eval`: accuracy and consistency per model

- **S003-4.1** WHEN the user runs `dtrack eval`, THE SYSTEM SHALL get N answers per gold article
  (`--runs N`, default 3) for each model (`--model NAME`, repeatable; default the configured model),
  score every answer, and print for each model the mean field accuracy, event recall and precision,
  the accuracy of each field, the figure counts (3.4), the consistency (4.3), the models and
  versions that answered, and the wrong fields with how many runs got each one wrong.
- **S003-4.2** THE SYSTEM SHALL use answers already in `llm_calls` for the same text, requested model
  and prompt version (status `ok` or `invalid`, oldest first) and request only the missing ones.
  New requests are retried and logged as in spec 002. An `invalid` answer is scored as an answer
  with no events. IF no request is needed, THEN no API key SHALL be needed.
- **S003-4.3** WHEN N ≥ 2, THE SYSTEM SHALL report run-to-run consistency for each model: the share
  of articles whose N answers are identical in every scored field, and the share of (gold event,
  field) cells in which all N answers give the same value (a gold event that wasn't found counts as
  one value).
- **S003-4.4** WHEN every answer has been scored, THE SYSTEM SHALL write a score file (JSON) to
  `--out`, by default `evaluation/scores/DATE_prompt-VERSION.json` (with `-2`, `-3`… if it exists).
  It holds the date, prompt version and prompt fingerprint, the gold set's folder, fingerprint and
  size, N, and for each model: the model asked for, the models and versions that answered, the
  requests made and answers reused, their tokens, every metric, and the result of every
  (article, gold event, field) cell in every run.
- **S003-4.5** IF a request fails for any reason other than an invalid answer, after its retries,
  THEN THE SYSTEM SHALL stop, write no score file and exit with status 1. The answers received so
  far stay in the log, so running it again doesn't pay for them.
- **S003-4.6** WHEN `--compare FILE` is given, THE SYSTEM SHALL print, for each model in both
  files, the change in field accuracy, event recall and precision, false zeros and consistency,
  and list the cells that went from right to wrong and from wrong to right (by majority of runs).
  IF the two files used different gold sets, THEN THE SYSTEM SHALL say the scores are not comparable.
- **S003-4.7** `dtrack eval` SHALL NOT write to the `articles`, `reports`, `events` or `locations`
  tables.
- **S003-4.8** WHEN the gold set and the extracted events are scored, THE SYSTEM SHALL also run the
  sanity checks (R5) on every answer, and report how many wrong figures were flagged, how many
  correct figures were flagged, and the figure accuracy at each confidence level.

### R5: Sanity checks

- **S003-5.1** WHEN a report is saved, THE SYSTEM SHALL flag as `not_in_text` every figure above 0
  that doesn't appear in the article as a number: in digits (with Western or Indian grouping:
  `12,000`, `1,20,000`), in words (`three`, `forty-five`), or with a multiplier (`1.2 lakh`,
  `two lakh`, `3 crore`, `1.5 million`, `12 thousand`).
- **S003-5.2** THE SYSTEM SHALL flag every figure equal to 0 as `zero_figure`, so a person confirms
  the article states zero rather than "not reported".
- **S003-5.3** WHEN one event's figure equals the sum of the same figure in two or more other events
  of the same article, THE SYSTEM SHALL flag it as `total_of_others`: a total stored next to its
  parts counts the same people twice.
- **S003-5.4** IF an event's date is after the article's publication date (or after the day it was
  saved, when there is no publication date), THEN THE SYSTEM SHALL flag it as `future_date`. IF the
  date is not YYYY-MM-DD or YYYY-MM, or is not a real date, THEN THE SYSTEM SHALL flag it as `bad_date`.
- **S003-5.5** THE SYSTEM SHALL flag as `large_figure` any deaths of 100 or more, displaced of
  100,000 or more, and shelters damaged of 10,000 or more.
- **S003-5.6** THE SYSTEM SHALL store each flag on its report (check, field, message). A check SHALL
  never change or remove a value (rule 4).

### R6: Confidence and the review queue

- **S003-6.1** *(superseded by S004-3.4)* WHEN a report is saved, THE SYSTEM SHALL give it a confidence: `low` with a
  `not_in_text`, `future_date` or `bad_date` flag; otherwise `medium` with a `zero_figure` or
  `total_of_others` flag; otherwise `high`. Its event SHALL get the same confidence. Reports saved
  before this spec have no confidence ("not checked").
- **S003-6.2** THE SYSTEM SHALL set a report's review status to `pending` when its confidence is not
  `high` or it has a `large_figure` flag.
- **S003-6.3** WHEN the user runs `dtrack review`, THE SYSTEM SHALL list the pending reports, oldest
  first, each with its ID, article ID and URL, hazard, place, figures, confidence, every flag's
  message, and the article's sentences that name the place. It SHALL need no API key.
- **S003-6.4** WHEN the user runs `dtrack review --accept ID…` or `--reject ID…`, THE SYSTEM SHALL
  set those reports' review status to `accepted` or `rejected` with the time, and re-export the
  GeoJSON. IF any ID is not a report, THEN THE SYSTEM SHALL change nothing and exit with status 2.
- **S003-6.5** THE SYSTEM SHALL export one Point feature per event that is current, has coordinates
  and has at least one report that isn't rejected. Coordinates SHALL be in `[longitude, latitude]`
  order (EPSG:4326). Each feature SHALL carry `confidence` and `review_status`. A rejected event
  stays in the database. *(Supersedes S001-7.1.)*

### R7: Re-extract stored articles

- **S003-7.1** WHEN the user runs `dtrack reextract`, THE SYSTEM SHALL re-extract every stored
  article whose answer came from a different requested model or prompt version than the configured
  ones, and leave the others alone. (Reports from spec 001, which have no logged call, are judged
  by their recorded model and prompt version; an article with no reports by its newest logged
  answer; an article with neither is re-extracted.)
- **S003-7.2** THE SYSTEM SHALL use a stored answer when there is one (S002-3.1), so finished
  articles cost nothing to re-extract again.
- **S003-7.3** *(superseded by S005-4.6)* For each article, in one transaction, THE SYSTEM SHALL replace its reports and their
  events with new ones made from the new answer exactly as ingest makes them (geocoded through the
  cache, checked, linked to their LLM call). The article and the locations are kept, and the old
  answer stays in `llm_calls`. IF anything fails, THEN the article SHALL keep its old reports.
- **S003-7.4** THE SYSTEM SHALL print, per article, every figure that changed (old → new, events
  paired as in 3.1) and the events added and removed. At the end it SHALL print how many articles
  were re-extracted, were already up to date and failed, export the GeoJSON, and exit with status 0
  only if none failed. It SHALL stop after 3 failures in a row, and on Control+C keep the finished
  articles and exit with status 130.
- **S003-7.5** WHEN `--dry-run` is given, THE SYSTEM SHALL list the articles it would re-extract and
  how many of them need a new request, and SHALL make no request and change nothing.

### R8: The prompt fix, measured

- **S003-8.1** IF no score file in `evaluation/scores/` was made with the current prompt (by
  fingerprint), the default model, the shipped gold set (by fingerprint) and at least 2 runs, THEN
  the test suite SHALL fail. This makes constitution rule 8 a check rather than a promise.
- **S003-8.2** THE recorded score for the current prompt and the default model SHALL show no false
  zero for deaths on the shipped gold set: the known defect from spec 001 amendment A1.
- **S003-8.3** THE score for prompt `001.1` (before the fix) with the default model SHALL stay
  recorded in `evaluation/scores/`, so the fix can be compared with what came before.

### R9: Upgrade the database

- **S003-9.1** WHEN the system opens a spec 002 database, THE SYSTEM SHALL upgrade it in place and
  keep every row. Existing reports have no confidence and no review status, and existing log rows
  have no model version.
