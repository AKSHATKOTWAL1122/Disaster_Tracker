# Spec 005: Merge duplicate reports into events

**Status:** Done (2026-12-05) · **Depends on:** 001, 004 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Since spec 001 every report gets an event of its own (S001-4.3). A report is one event as one
article describes it, so when three outlets cover the same flood in Dhemaji, the map shows three dots
with three different death tolls. Nothing says which figure is newest or largest.

Spec 006 will fetch articles automatically. Without merging, one flood covered by ten outlets becomes
ten dots (roadmap, "why this order"). Spec 004 gave every located report the code of the district
its point is in, so reports can now be compared by district code instead of by spelling.

## Goal

A new report joins the event it describes when another report of that event has the same kind of
hazard, is nearby (within 10 km, or in the same district) and is dated a few days apart. The event's
figures are the latest and the highest any of its reports stated, and its timeline shows every figure
with the date and article it came from. Stored reports can be merged again with one command. A person
can split a wrong merge or join a missed one, and automatic merging never undoes that.

## User stories

- As a **QGIS user**, one flood covered by three outlets is one dot, with the latest death toll and
  the highest one.
- As an **analyst**, I can see every figure an event's reports gave, when and from which article, and
  why a report was merged.
- As a **reviewer**, I can take a report out of an event it doesn't belong to, or put it into the right
  one, and the next automatic merge leaves my decision alone.
- As the **developer of spec 006**, I can ingest many articles and get one event per real-world
  disaster without any extra step.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Merging reports that have only a month or no date. "Landslides near Joshimath in August" would join every landslide there that month (design D4) | parked: needs a measured merge set |
| A merge gold set: pairs of articles labelled "same event" or "different events", scored like the figures | parked; this spec verifies on real Gemini answers by hand (tasks.md) |
| Distance from a river's or road's line instead of from its point | parked (spec 004 parked cutting lines to a district) |
| Events that cross a border. EM-DAT records one event per country, and so does this spec | not planned |
| A limit on how long an event can last. Daily reports of a monsoon flood chain into one event | parked: wait for real data from spec 006 |
| Correcting a figure by hand, with an audit trail | later spec (as in 003) |
| Undoing a person's split or join, other than by another split or join | parked |
| PostGIS distance queries | 007 |

## Supersedes

| Old AC | Replaced by | Why |
|---|---|---|
| S001-4.3 (a new event for every report) | S005-1.1 | A report now joins the event it describes |
| S002-6.2 (a fixed report's event gets its location only if it has none) | S005-4.5 | The event's location is chosen from all of its reports (S005-3.3) |
| S003-7.3 (re-extraction replaces an article's events) | S005-4.6 | An event can hold reports of other articles, so it is kept and recomputed |
| S004-3.4 (confidence; the event gets its report's) | S005-3.5 | An event with several reports takes the lowest confidence among them |

## Requirements and acceptance criteria

### R1: A new report joins the event it describes

- **S005-1.1** WHEN a report is saved (`dtrack ingest`, `batch`, `reextract`), THE SYSTEM SHALL put it in
  an existing event IF the report is linked (R2) to at least one report of that event, and the event
  holds no report of the same article. Otherwise THE SYSTEM SHALL create a new event for it. It is saved
  in the article's one transaction (S001-4.6). *(Supersedes S001-4.3.)*
- **S005-1.2** IF several events qualify, THEN THE SYSTEM SHALL choose the one with the nearest linked
  report, then the smallest gap in days, then the oldest event (lowest ID). Saving a report SHALL NOT
  join two existing events together.
- **S005-1.3** THE SYSTEM SHALL record how each report got its event in `merge_status`: `new` (it
  started the event), `merged` (it joined one), or `manual` (a person put it there, R5). For `merged`,
  `merge_note` SHALL name the report it is linked to, its article, the distance and the days between
  them, and say when the link is "same district" rather than distance.
- **S005-1.4** Two reports of the same article SHALL never be put in one event automatically: the LLM
  lists one event per location affected, so its separate events stay separate.

### R2: When two reports are linked

- **S005-2.1** Two reports SHALL be linked when all of these hold:
  (a) they come from different articles;
  (b) their hazards have the same EM-DAT disaster type (flood, flash flood and cloudburst are all
  `Flood`; cyclone and storm `Storm`; earthquake and tsunami `Earthquake`). `other` has no EM-DAT type
  and is never linked;
  (c) they have the same country code;
  (d) both dates are full dates (YYYY-MM-DD), at most `DT_MERGE_DAYS` days apart (default 3);
  (e) both points have precision `local`, `landmark` or `district`, and are at most `DT_MERGE_KM`
  kilometres apart (default 10), or lie in the same district (the same gazetteer source and `admin2_code`).
- **S005-2.2** A report SHALL NOT be linked to anything when a reviewer rejected it, or when it has an
  `outside_district` or `outside_state` flag that a reviewer hasn't accepted. A doubtful point must not
  pull other reports into an event.
- **S005-2.3** A report with only a month or no date, without a point, or with a point at precision
  `region` SHALL be linked to nothing, so it keeps an event of its own until a person joins it (R5).
- **S005-2.4** THE SYSTEM SHALL read `DT_MERGE_KM` (a number above 0) and `DT_MERGE_DAYS` (a whole
  number, 0 or more) from the environment or `.env`. IF either is not valid, THEN THE SYSTEM SHALL exit
  with status 2 and a message naming the setting.

### R3: The event's values

- **S005-3.1** THE SYSTEM SHALL compute an event's values from its reports that a reviewer hasn't
  rejected (from all of them, if every one is rejected), every time its reports change: when one is
  saved, moved, located again or reviewed. A report's *reported date* is its article's publication
  date; without one, the report's own full date; without that, the day the article was saved.
- **S005-3.2** For each figure (`deaths`, `displaced`, `shelters_damaged`) THE SYSTEM SHALL store on the
  event the latest stated value (latest reported date, then the report saved last) and, in `deaths_max`,
  `displaced_max` and `shelters_damaged_max`, the highest stated value. A figure that no report states
  SHALL stay NULL (rule 2).
- **S005-3.3** THE SYSTEM SHALL take the event's point, place names, country and area codes from one
  report: one with a point and without an unaccepted `outside_district` or `outside_state` flag, at the
  best precision (`local`, then `landmark`, `district`, `region`), the earliest saved on a tie.
- **S005-3.4** THE SYSTEM SHALL set `event_date` to the earliest and `end_date` to the latest full date
  of its reports (their months, when no report has a full date), `last_reported_on` to the latest
  reported date, the hazard to the most common one among its reports (the earliest saved on a tie),
  `is_current` when any report is current, and the summary to that of the latest reported report.
- **S005-3.5** WHEN a report is saved, THE SYSTEM SHALL give it a confidence: `low` with a `not_in_text`,
  `future_date`, `bad_date`, `outside_district` or `outside_state` flag; otherwise `medium` with a
  `zero_figure` or `total_of_others` flag; otherwise `high`. Reports saved before spec 003 have no
  confidence ("not checked"). The event SHALL get the lowest confidence of the reports its values come
  from (S005-3.1), and none when none of them was checked. *(Supersedes S004-3.4.)*
- **S005-3.6** An event with one report SHALL get exactly that report's values, as before this spec.

### R4: Merge stored reports again

- **S005-4.1** WHEN the user runs `dtrack merge`, THE SYSTEM SHALL apply R1 and R2 to every stored report
  again, in the order they were saved, in one transaction. Reports a person placed (`manual`) SHALL stay
  in their events. The result SHALL be the events that saving the reports one by one in that order, with
  the current settings, would have made. It SHALL need no API key and make no network request.
- **S005-4.2** Each existing event SHALL keep its ID for the new group that holds most of its reports.
  An event left with no report SHALL be deleted, and a group with no event left gets a new one.
- **S005-4.3** WHEN `dtrack merge` finishes, THE SYSTEM SHALL print each event whose reports changed
  (old → new report IDs) and each event removed, then how many reports, events and merged events there
  are, export both map layers, and exit with status 0.
- **S005-4.4** WHEN `dtrack locate` or `dtrack regeocode` has saved its reports, THE SYSTEM SHALL merge
  every stored report again as `dtrack merge` does, because points, codes and flags may have changed.
- **S005-4.5** WHEN a report retried by `dtrack regeocode` now matches, THE SYSTEM SHALL store the match
  as ingest does (status, precision, query, shared location, area codes, location checks), clear the
  error, and compute its event's values again (R3). *(Supersedes S002-6.2.)*
- **S005-4.6** For each article, in one transaction, `dtrack reextract` SHALL delete its reports, delete
  the events left with no report, compute again the values of the events that still have reports, and
  save the new reports exactly as ingest does (geocoded through the cache, located, checked, linked to
  their LLM call, merged). The article and the locations are kept, and the old answer stays in
  `llm_calls`. IF anything fails, THEN the article SHALL keep its old reports and events. *(Supersedes S003-7.3.)*
- **S005-4.7** WHEN a reviewer accepts or rejects reports (`dtrack review`), THE SYSTEM SHALL compute
  their events' values again, in the same transaction, so a rejected report's figures stop counting.

### R5: A person's corrections

- **S005-5.1** WHEN the user runs `dtrack events split REPORT…`, THE SYSTEM SHALL move each report into
  a new event of its own.
- **S005-5.2** WHEN the user runs `dtrack events join EVENT REPORT…`, THE SYSTEM SHALL move the reports
  into that event, whatever R1 and R2 say.
- **S005-5.3** A split or join SHALL mark every report of every event it touches `manual`, with a note
  saying what was done and when. Automatic merging SHALL never move a `manual` report, but new reports
  can still join its event. Events left with no report SHALL be deleted, the values of the others
  computed again, all in one transaction, and both map layers exported. IF any ID is not a report or
  not an event, THEN THE SYSTEM SHALL change nothing and exit with status 2.

### R6: Seeing events

- **S005-6.1** WHEN the user runs `dtrack events` (or `dtrack events list`), THE SYSTEM SHALL print each
  event with more than one report: its ID, hazard, place, dates, number of reports, and each stated
  figure as latest and highest. Then it SHALL print how many events there are, and how many have more
  than one report. It SHALL need no API key.
- **S005-6.2** WHEN the user runs `dtrack events show ID`, THE SYSTEM SHALL print the event's values,
  then its timeline: one line per report in reported-date order, with the reported date, report and
  article IDs, outlet or URL, the figures, the merge status and note, and the review status. IF the ID
  is not an event, THEN it SHALL exit with status 2.
- **S005-6.3** WHEN `dtrack ingest` prints an event, THE SYSTEM SHALL say which event the report went
  to: a new one, or an existing one with its number of reports and the merge note. `dtrack batch` SHALL
  print per article how many of its reports joined existing events.
- **S005-6.4** THE SYSTEM SHALL add to each feature `end_date`, `deaths_max`, `displaced_max`,
  `shelters_damaged_max`, `last_reported` and `article_ids` (the IDs of every article behind the event).
  `precision` and `geocoded_from` SHALL describe the report that gives the event its point.
  `review_status` SHALL be `pending` when any counted report is pending, else `accepted` when any is
  accepted, else empty. The property names earlier specs export SHALL be kept.

### R7: The database

- **S005-7.1** WHEN the system opens a spec 004 database, THE SYSTEM SHALL upgrade it in place and keep
  every row. Existing reports have no merge status, and existing events no end date, highest figures or
  last reported date, until `dtrack merge` runs. The tables stay those of S004-9.2.
