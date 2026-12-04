# Spec 005 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Migration 0005, models, settings.** New columns; `DT_MERGE_KM`, `DT_MERGE_DAYS`. [S005-2.4, 7.1]
- [x] **T2 merge.py: the link rule and choosing an event.** [S005-1.2, 1.4, 2.1–2.3]
- [x] **T3 merge.py: refresh.** The event's values from its reports. [S005-3.1–3.6]
- [x] **T4 Pipeline**: `save_reports` merges; reextract keeps shared events. Move the S001-4.3 and
  S003-7.3 tests to S005-1.1 and S005-4.6. [S005-1.1, 1.3, 4.6]
- [x] **T5 merge_all, locate, regeocode, review.** Move the S002-6.2 and S004-3.4 tests. [S005-4.1–4.5, 4.7]
- [x] **T6 Split and join.** [S005-5.1–5.3]
- [x] **T7 Export.** [S005-6.4]
- [x] **T8 CLI**: `merge`, `events`, ingest and batch lines. [S005-4.3, 6.1–6.3]
- [x] **T9 Verify**: full suite, lint, mutations, real Gemini answers and real Nominatim on a scratch
  database, live tests, README, roadmap → Done, then commit.

## Verification (2026-12-05)

**Tests.** `uv run pytest`: 414 passed offline. `uv run ruff check .`: clean. Every S005 criterion
is named by a test (`test_spec_coverage`); S001-4.3, S002-6.2, S003-7.3 and S004-3.4 are superseded,
and their tests now name the S005 criteria that replace them. `uv run pytest -m live`: 5 passed.

**Mutations.** 22 deliberate faults were applied one at a time, 20 to `merge.py`, one to review and
one to export. Examples: any hazard family linked; any country linked; the days limit off by one;
no same-district link; rejected or flagged reports linked; region points linked; months merged;
days compared before distance; the newest event chosen on a tie; "latest" by save order only; the
highest figure taken from the latest report; manual reports merged again; an old event ID given to
the first group instead of the largest; review not recomputing the event. The first run caught 21.
The survivor was "an event holding a report of the same article can still be joined at save": the
only test of S005-1.4 ran `merge`, not ingest. `test_an_event_holding_one_of_the_articles_reports_takes_no_other`
was added, and now all 22 are caught. Reading the tests again also showed that the days tie-break
test used dates 4 days apart, outside the window, so it never compared days. Its dates are now 3
and 2 days apart.

**The gold set through the real pipeline**, on a copy of `data/disaster_tracker.db` with
geoBoundaries IND loaded (scratch folder, not committed). `dtrack batch evaluation/gold` ran the 13
articles with Gemini's stored answers (0 requests) and real Nominatim (about 31 s): 21 reports, 18
mapped, **0 merges**. The gold articles describe different disasters, so any merge would have been
wrong.

**Follow-up articles.** Five short follow-ups were written by hand for events in the gold set,
with publication dates, and ingested with real Gemini (5 requests):

| Follow-up | Result | Right? |
|---|---|---|
| Dhemaji and Morigaon floods, a day later, new figures | both reports joined their events, 0.0 km and 1 day from the first reports | yes |
| Kendrapara cyclone, deaths 5 (first said 3) | joined the Kendrapara event, 0.0 km, 0 days | yes |
| Jagatsinghpur evacuees, 210,000 (first said 200,000), 2 days later | joined through the same district, 53.1 km from the first point | yes |
| A flood in Haflong, the same week as the Assam floods | a new event: no flood report nearby; the gold set's Haflong landslide is another hazard, dated only by month | yes |
| A new Dhemaji flood in September | a new event: 2 months after the July flood, same district | yes |

**One fault found.** The first run showed the Dhemaji event with the *old* figures as "latest"
(deaths 6). Gold articles have no publication date, so their reported date was the day they were
saved (2026-12-04), later than the follow-up's publication date (2025-07-05). Reported date now
falls back to the report's own full date before the save date (S005-3.1, design §6); `events show`
marks such dates with `*`. After the fix the events show the follow-ups' figures: Dhemaji deaths 8
(highest 8), displaced 14,500; Morigaon displaced 9,000; Jagatsinghpur displaced 210,000;
Kendrapara deaths 5.

**Notes a person can read.** geoBoundaries district codes are shape IDs such as
`76128533B32949331695897`, which tell a person nothing. Notes now give the district's name too:
`same district Jagatsinghpur (76128533B32949331695897) as report #19 (article #12), 53.1 km apart,
2 days apart`.

**Commands on the same database.** `dtrack merge` changed nothing: it agrees with what ingest did.
`dtrack locate` changed 0 reports, with 0 Nominatim requests (29 from the cache). `dtrack events
split 27`, then `dtrack merge` (report 27 stayed apart), then `dtrack events join 19 27` all worked.
