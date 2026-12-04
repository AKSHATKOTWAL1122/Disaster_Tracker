# Spec 006 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Dependencies, settings, migration 0006, models.** feedparser, trafilatura, py3langid;
  constitution amendment C4; `DT_SOURCES`, `DT_FETCH_USER_AGENT`, `DT_RELIEFWEB_APPNAME`. [S006-9.1]
- [x] **T2 sources.py**: read and check the sources file. [S006-1.1, 1.2]
- [x] **T3 web.py**: robots.txt, delays, retries, limits. [S006-3.2–3.4]
- [x] **T4 feeds.py**: RSS, GDELT, ReliefWeb. [S006-2.1, 2.3, 2.4]
- [x] **T5 pages.py, relevance.py, language.py.** [S006-4.1–4.4, 5.1–5.3, 6.1]
- [x] **T6 Numbers and sentences in other languages** (checks, review). [S006-6.3, 6.4]
- [x] **T7 fetch.py**: list, record, process. [S006-2.2, 2.5, 2.6, 3.1, 5.4, 7.1–7.3]
- [x] **T8 schedule.py**: lock, launchd, cron. [S006-8.1–8.4]
- [x] **T9 CLI**: `fetch`, `sources`, `schedule`. [S006-1.3, 7.4, 7.5]
- [x] **T10 Gold articles and prompt 006.3**, measured with `dtrack eval`. [S006-6.2, 6.5, 6.6]
- [x] **T11 Verify**: full suite, lint, mutations, a real fetch on a scratch database, live tests,
  README, roadmap → Done, then commit.

## Verification (2026-12-05)

**Tests.** `uv run pytest`: 594 passed offline (414 before this spec). `uv run ruff check .`: clean. Every
S006 criterion is named by a test (`test_spec_coverage`); no earlier criterion is superseded.
`uv run pytest -m live`: 6 passed, 1 skipped. The new live tests read BBC Hindi's feed through robots.txt
and extracted a Hindi page's main text; GDELT answered 429 three times in both live runs (the test skips
then), though it answered during the real fetch below.

**Mutations.** 40 deliberate faults, one at a time, against the spec 006 tests: robots.txt 404 forbidding
all and 403 allowing all; no delay between pages; Crawl-delay ignored; a 403 page or a PDF or a page over
5 MB accepted; GDELT 1 s apart; ReliefWeb asked without an app name; no known_url check; no relevance
filter; gave_up one attempt late; stored answers counted towards the limit; download failures counted
in a row; oldest first; an unreadable robots.txt blocking for good; tomorrow's date dropped; ReliefWeb
pages downloaded; a skipped source counted as failed; items recorded by raw URL; 40 characters accepted;
the headline always added; Latin hazard words matched inside words; nukta kept; Hebrew final letters not
folded; no Hebrew prefixes; no Bengali counting words; no danda; no figure fallback in review; RunAtLoad
true; 5-minute schedules; cron minutes over 60; install not unloading the old agent; no lock; duplicate
source names; a busy lock or Control+C exiting 1; language not detected. All 40 were caught.

**Prompt 006.3, measured** (design §9, `evaluation/scores/2026-12-05_prompt-003.1.json` and
`…_prompt-006.3.json`, 17 gold articles × 3 runs, `gemini-3.1-flash-lite`, version
`3.1-flash-lite-05-2026`). Prompt 003.1 on the new gold set: field accuracy 99.3%, 6 false zeros (Hindi
Sitamarhi and Hebrew Wadi al-Na'am, every run). Two drafts failed: 006.1 fixed the zeros but Assamese
names came back in Assamese script; 006.2 (no mention of language) fixed nothing and kept the Assamese
script. 006.3: field accuracy 100%, 0 false zeros, every field at or above 003.1, all 17 articles
identical in every run. 126 requests in all: 003.1 12 (39 stored answers reused), 006.1 51, the 006.2
trial 12, 006.3 51 (12 of them its 4-article trial, reused in the full run).

**A real fetch** on a scratch database (`dtrack fetch --max-articles 8`; Northeast Now, BBC Hindi,
Sangbad Pratidin, Ynet, one GDELT query, ReliefWeb without an app name). All 6 sources listed or skipped
(99 items; ReliefWeb skipped with the link to request an app name). 53 items processed: 44 irrelevant
(no hazard word: Israeli and Bengali politics, sport), 8 ingested, 1 blocked (HTTP 403). 46 left pending.
A Malayalam GDELT article about a Nepal flood was skipped and the note named `ml` (S006-5.4). Exit 0.
The code did what the spec says. What the LLM made of the pages is the finding:

- **Event dates are wrong on real pages.** 5 of the 7 dated articles got a wrong year: Ynet's Sarov
  story of 2026-12-04 ("today (Friday)") became 2024-08-15, and again 2025-05-22 in a second story; the
  Hermon snow 2024-12-06; the Guruvayur explosion 2024-11-22. The LLM is never told the publication date
  (it gets only the text, since spec 001), so it guesses the year of "today" and "on Friday". The gold
  articles state their dates, so the eval never showed it. The only date check is for future dates
  (S003-5.4). Every one of these reports was mapped with high confidence. It also stopped two Ynet
  weather stories from merging (dates two years apart, and flood vs storm for the same rain).
- An "Also Read: … flood-hit areas in Lucknow" link line became a mapped flood (the spec 003 parked defect).
- A drone attack became a `storm` (no conflict hazard type).
- Keyword false positives cost requests but nothing worse: "landslide" victory (0 events), "ঝড়" in a
  political headline (2 `other` events, festival scenes).

These are recorded in the roadmap. The dates must be fixed before `dtrack schedule --install` is used
for real.

**The schedule, for real.** `dtrack schedule --every 60 --install` from a scratch folder: the agent was
written and loaded (`launchctl print`: run interval 3600 s, runs = 0, so nothing ran at install);
`dtrack schedule` said so; `--remove` unloaded and deleted it (`launchctl print` then finds nothing). This
showed that launchd doesn't create the log's folder, so `--install` now does (tested).

**Not verified:** ReliefWeb's API with an approved app name (none yet: request one at
<https://apidoc.reliefweb.int/#appname>); the recorded request and answer shapes come from its documentation.
Cron was checked only as text (no Linux machine).
