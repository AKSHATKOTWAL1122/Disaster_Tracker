# Spec 003 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

New and changed modules. Everything not listed is unchanged.

```
src/disaster_tracker/
  checks.py       sanity checks, flags, confidence, review status                  R5, R6.1–6.2
  gold.py         read and validate a gold set; its fingerprint                      R2
  scoring.py      name keys, event pairing, scoring one answer, consistency          R3, R4.3, R4.8
  evaluate.py     answers per (model, article) from the log or new requests;
                  the score file; --compare                                           R4
  review.py       the review queue: list, accept, reject                              R6.3–6.4
  reextract.py    which articles are out of date; re-extract one article              R7
  extract.py      (changed) model_version lookup; the fixed prompt (003.1)            R1, R8
  llm_calls.py    (changed) model_version on every row; version warning; request()    R1
  pipeline.py     (changed) checks, confidence and review status at save;
                  save_reports() shared with reextract                                R5, R6
  export.py       (changed) confidence, review_status; rejected events left out       R6.5
  models.py       (changed) columns below; migration 0003                             R9
  cli.py          (changed) eval, review, reextract                                   R4, R6, R7
evaluation/
  gold/           the shipped gold set (synthetic articles), README.md                R2.3
  scores/         one score file per recorded `dtrack eval` run                       R4.4, R8
```

## 2. Data model changes (migration `0003`)

| table | column | type | meaning |
|---|---|---|---|
| `llm_calls` | `model_version` | text, null | listed version of the model that answered (S003-1.1). Null: no answer, lookup failed, or a row from before spec 003 |
| `reports` | `confidence` | string(6), null | `high` / `medium` / `low`. Null = not checked (saved before spec 003) |
| `reports` | `flags` | JSON, null | list of `{"check", "field", "message"}`. `[]` = checked, nothing found |
| `reports` | `review_status` | string(10), null | `pending` / `accepted` / `rejected`. Null = nothing to review |
| `reports` | `reviewed_at` | timestamp (UTC), null | when it was accepted or rejected |
| `events` | `confidence` | string(6), null | the headline confidence: its report's until spec 005 merges reports |

No new table, so S002-8.4 (the list of tables) still holds. Flags are only read per report, never
searched inside, so a JSON column is enough and works the same on PostgreSQL (rule 12). All new
columns are nullable, so SQLite adds them without rebuilding a table.

## 3. Model version (R1)

`GeminiExtractor.model_version(name)` calls `self.llm.client.models.get(model=name).version`. It is a
free call that doesn't count against the generation quota. The name looked up is the model that
**answered**, not the one asked for. `gemini-2.5-flash` is listed as version `001` but is answered
by `gemini-3.5-flash-lite` (`3.5-flash-lite-07-2026`), so looking up the requested name would
record the wrong thing.

`LoggedExtractor` uses the lookup if its inner extractor has a `model_version` method. Test fakes
without one record no version. Results are cached per name for the life of the `LoggedExtractor`
(one run), failures included, so a broken lookup costs one attempt and one warning (S003-1.2).

Warnings after a successful request, in addition to spec 002's:

```
previous = newest earlier `ok` row with the same requested_model AND the same served_model
           AND a model_version
if previous.model_version != this version → "the version behind X changed: v1 answered on <date>, v2 now"
```

Rows from spec 002 have no version and are skipped, so upgrading doesn't produce a false warning.

## 4. Sanity checks (R5)

`check_events(events, text, reference) -> list[list[Flag]]`, one list per event. It is pure and
used in three places: ingest, reextract and eval. `reference` is the article's publication date, or
the day it was saved.

**Numbers in the text.** `numbers_in(text)` returns every whole number the text states:

| form | example | read as |
|---|---|---|
| digits, any grouping | `12,000`, `1,20,000`, `8500` | 12000, 120000, 8500 |
| digits + multiplier | `1.2 lakh`, `3 crore`, `1.5 million`, `12 thousand` | 120000, 30000000, 1500000, 12000 |
| words | `three`, `forty-five`, `two hundred and fifty`, `a dozen` | 3, 45, 250, 12 |
| words + multiplier | `two lakh`, `a lakh` | 200000, 100000 |

A decimal without a multiplier (`46.2°C`) gives no number. The bare `2` in `2 lakh` is not added:
it would let a wrong figure of 2 pass.

| check | flag when | severity |
|---|---|---|
| `not_in_text` | a figure > 0 isn't in `numbers_in(text)` | low |
| `bad_date` | the date isn't `YYYY-MM-DD` or `YYYY-MM`, or isn't a real date | low |
| `future_date` | the date (or its month) is after the reference date | low |
| `zero_figure` | a figure is 0 | medium |
| `total_of_others` | a figure equals the sum of the same figure in ≥ 2 other events of the article | medium |
| `large_figure` | deaths ≥ 100, displaced ≥ 100,000, shelters damaged ≥ 10,000 | none (review only) |

`total_of_others` tries every subset of 2 or more of the other events. With more than 12 others it
tries only the sum of all of them, to bound the work. The message names the events whose figures
add up.

**Confidence:** the lowest severity among the flags: `low` before `medium` before `high` (no flags,
or only `large_figure`). **Review status:** `pending` if the confidence isn't `high` or there is a
`large_figure` flag. Otherwise null.

The thresholds are constants in `checks.py`. They are judgement calls: big enough that a
district-level article rarely reaches them, small enough that a figure that dominates a map gets a
second look.

## 5. Why rule-based confidence

| option | why not |
|---|---|
| the model rates its own confidence | not calibrated, and it changes the prompt and schema |
| agreement over N runs | costs N times as much for every article |
| token log-probabilities | not exposed through structured output in the library we use |

Rule-based confidence is free and explainable: every non-`high` confidence comes with its flag
messages. It is also **measured**. `dtrack eval` runs the same checks on every answer and reports
figure accuracy per confidence level and how many wrong figures were flagged (S003-4.8). If
`high` isn't more accurate than `low` on the gold set, the checks need work, and the score shows it.

## 6. The review queue (R6)

```
dtrack review                       # pending reports, oldest first
dtrack review --accept 3 7          # stays on the map; leaves the queue
dtrack review --reject 5            # stays in the database; leaves the map
```

Each listed report shows the flags' messages and up to two sentences of the article that contain
the place, district or landmark name, so the reviewer rarely needs to open the article. Any report
can be accepted or rejected, not only pending ones: a reviewer may spot a wrong `high` report. All
IDs are checked before anything changes (S003-6.4).

**Export.** An event is mapped when it is current, has a location, and has at least one report that
isn't rejected (`Event.reports.any(Report.review_status IS NULL OR != 'rejected')`). Each feature
gets `confidence` (the event's) and `review_status` (the first report's). In QGIS:
`"confidence" = 'high'`, or a rule-based style.

Correcting a figure by hand isn't offered. A hand-entered number needs its own record of who
changed what and why, or it breaks rule 1. That's a later spec.

## 7. Gold set (R2)

```
evaluation/gold/assam-floods.txt      the article, exactly as the LLM gets it
evaluation/gold/assam-floods.json     the labels
```

```json
{
  "source": "synthetic",
  "note": "Three places; 'no deaths have been reported' is null (rule 2).",
  "published": "2025-07-04",
  "covers": ["multi-event", "null-not-zero"],
  "events": [
    {"label": "Morigaon", "event_type": "flood", "place": ["Morigaon", null], "district": "Morigaon",
     "state": "Assam", "country_code": "in", "date": ["2025-07-04", "2025-07"],
     "deaths": null, "displaced": 8500, "shelters_damaged": null, "is_current_event": true}
  ]
}
```

- A list means "any of these". `null` inside a list allows "not given".
- Unknown keys are refused, as in batch input, so a typo can't silently stop a field being scored.
- `label` names the gold event in reports. By default it's the first of place, landmark, district or state.
- `covers` tags say which rule an article tests. A test checks the shipped set covers them all (S003-2.3).

**Why synthetic articles.** The repository is public, and real news text belongs to its publisher.
Each synthetic article is also written to test one or two rules, so a failure points at a rule.
Synthetic articles are easier than real ones, so real articles should be added. They go in a
private gold set under `data/` (git-ignored, same format, `dtrack eval --gold data/gold`). The
synthetic articles name real places but describe no real event.

**Fingerprint.** SHA-256 over the sorted article names, each text's fingerprint (S001-3.2), and each
label file's canonical JSON (sorted keys). Renaming or reordering files changes nothing. Editing a
text or a label changes it (S003-2.4).

## 8. Scoring (R3)

**Name keys.** `name_key(s)` = NFKC, case-fold, apostrophes removed (`Ze'elim` → `zeelim`), any other
punctuation turned into a space (`Kochi–Munnar` → `kochi munnar`), spaces collapsed. Name `a`
*contains* name `b` when `" b "` occurs in `" a "`: whole words only, so `assam` is in
`upper assam` but `ass` is not.

**Names of an event.** Landmark, place and district (all accepted values, for gold), plus the
search names for extracted events. If there are none, the state. If still none, the country code.

**Pairing.** Every (gold, extracted) pair that shares a name (either contains the other) is a
candidate. Candidates are sorted by: same hazard first, then more shared names, then gold order,
then extracted order. They are taken greedily, each event at most once. Greedy is not always
optimal, but articles have a handful of events and the rule is easy to explain. Exhaustive search
would only matter in contrived cases.

**Field correctness.** Text fields (`landmark`, `place`, `district`, `state`) are correct when the
extracted key equals or contains an accepted key. `Dhemaji district` is correct for `Dhemaji`.
`Hasao` is not correct for `Dima Hasao`. `event_type`, `country_code` and `date` must be equal after
trimming and case-folding. Figures and `is_current_event` must be exactly equal. `null` equals only
`null`.

**Headline field accuracy** = correct ÷ labelled fields of all gold events. A gold event that wasn't
found has all its labelled fields counted wrong, so a model can't score well by finding less.
Extra events lower precision, not field accuracy.

**Figure counts** per field: `correct`, `wrong_number`, `missed`, `invented`, `false_zero` (a subset
of `invented`). With several accepted values, a wrong answer is `missed` if it is null, `invented`
if every accepted value is null, and otherwise `wrong_number`.

## 9. Consistency (R4.3)

For one model and N ≥ 2 answers to one article:

- **Identical answers:** each answer becomes a sorted list of its events' scored fields
  (name keys for text). The article counts if all N lists are equal.
- **Cell agreement:** a cell is (gold event, labelled field). Its value in each answer is the
  paired event's value (as a key), or "not found". The cell agrees if all N values are equal.

Both are independent of whether the answers are right. A model can be consistently wrong, as
`gemini-3.1-flash-lite` was on Morigaon. That is the useful kind of wrong: a prompt change can fix
it, and the fix shows on every run.

## 10. `dtrack eval` (R4)

```
dtrack eval [--gold DIR] [--model NAME ...] [--runs N] [--out FILE] [--compare FILE]
```

```
gold = load_gold(DIR)                                 # refuses the whole set on any problem
for model in models:
    for article in gold:
        rows = llm_calls where (fingerprint, model, PROMPT_VERSION, status in ok/invalid), oldest first, ≤ N
        missing = N − len(rows)
plan printed: "13 articles × 3 runs × 2 models = 78 answers: 52 stored, 26 to request"
if anything is missing: build GeminiExtractor(model) (needs the key); LoggedExtractor.request() × missing
        # request(): no stored-answer lookup, retries and logging as in spec 002
        # ExtractionError → its `invalid` row is the answer; any other error → exit 1, no file
score every answer; write the score file; print; optionally compare
```

**Why the log is reused (S003-4.2).** Rule 7: an answer already paid for isn't paid for again.
Re-scoring after a change to the scorer or a gold label is free and needs no key. A re-run after
an interruption pays only for the answers it never got.

**Why `invalid` answers count.** They are what the model did. Leaving them out would score a model
on its good answers only. They are stored in the log, so a re-run counts the same answer again
instead of asking until one parses.

**Why a request failure stops the run (S003-4.5).** A score with holes looks like a real score. The
answers received are logged, so the re-run is cheap.

**Prompt versions during development.** Stored answers are keyed on `PROMPT_VERSION`. The S001-2.5
test makes the committed version mean one prompt, but a draft prompt under the same version would
be reused for the final one. Draft prompts are therefore measured in scratch databases
(`DT_DATABASE_URL`). Only the committed prompt's answers go into the real log.

**Score file** (`format: 1`): `created_at`, `prompt_version`, `prompt_fingerprint`,
`gold` (`path`, `fingerprint`, `articles`, `events`), `runs`, and `models`: a list with, per model,
`requested_model`, `served_models` (name → count), `model_versions` (version → count), `requests`
(`made`, `reused`, `input_tokens`, `output_tokens`, `invalid`), `accuracy` (the means of the runs,
plus `per_run`), `fields`, `figures`, `consistency`, `checks`, `wrong` (cell → values given and
counts), `missed` and `extra` events, and `cells` (article, gold event, field, accepted values, the
value per run, the number of runs correct).

**`--compare OLD`.** For each model in both files it shows the old → new value of every headline
number. For each cell present in both, "right" means correct in a majority of runs, and the cells
that changed side are listed. If the gold fingerprints differ, the comparison still prints, under a
"not comparable: different gold sets" warning.

**The rule 8 guard (S003-8.1, 8.2).** `tests/test_recorded_scores.py` reads `evaluation/scores/*.json`
and requires a file with the current `prompt_fingerprint()`, the shipped gold set's fingerprint,
`runs ≥ 2` and a model entry for `DEFAULT_MODEL`. In that entry, false zeros for deaths must be 0.
Changing the prompt already forces a version bump (S001-2.5). Now it also forces a recorded
measurement.

## 11. `dtrack reextract` (R7)

**Which model and prompt an article's answer came from:**

| the article has | its key |
|---|---|
| reports linked to a call | that call's (requested_model, prompt_version) |
| spec 001 reports (no call) | (llm_model, prompt_version). Spec 001 recorded the model that answered; for the models used then, that was the name asked for |
| no reports | the newest `ok` call for its fingerprint |
| none of these | unknown: re-extract |

An article is up to date when every key equals (configured model, `PROMPT_VERSION`).

**Re-extracting one article:**

```
extraction = logged.extract(article.text)          # stored answer if there is one (S003-7.2)
geocodes   = geocode_event(e, cached_search) ...   # outside the transaction, as at ingest
one transaction:
    old = the article's reports, as events (for the printed changes)
    delete its reports, then their events           # locations are shared: kept
    save_reports(article, extraction, geocodes)     # exactly ingest's code (S003-7.3)
changes = pair(old, new) by names (§8): figure changes, added, removed
```

**Why replace and not keep both.** Until spec 005 every event has exactly one report, and every
query (export, review, regeocode) would otherwise have to pick the current set. The old answer is
not lost: it stays in `llm_calls` with its raw reply, and the article's text is unchanged. Spec
005, which merges reports from several articles into one event, must revisit this.

Review decisions on the old reports are lost with them. The new reports are checked afresh.

The loop stops after 3 failures in a row (a spent quota) and handles Control+C like `dtrack batch`.
`--dry-run` prints the plan and how many articles have no stored answer for the configured model
and prompt, which is the number of requests it would make.

## 12. The prompt fix (R8)

The defect: "no deaths have been reported" → `deaths = 0` with `gemini-3.1-flash-lite`. Rule 2
was in the schema's descriptions ("None if not reported") but not in the system prompt's rules.

The order of work (rule 8): record the baseline score of `001.1` first, then change the prompt,
then record `003.1` with the same gold set, runs and models. Drafts were measured on the default
model, 3 runs each, in scratch databases, so the project's LLM log holds only the two recorded runs.

| Draft | Change | Field accuracy | False zeros | Events matched | Result |
|---|---|---|---|---|---|
| `001.1` | legacy prompt (baseline) | 91.1% | 24 (deaths 15) | 100% | Sainj (anniversary) never found |
| 1 | the plan below: system prompt rules only | 98.5% | 6 (deaths 6) | 95.2% | Morigaon and Joshimath still 0 |
| 2 | one rule naming all three figures and "were reported" | 96.5% | 21 | 95.2% | worse: Negev zeros came back |
| 3 | draft 1 + the rule on the `deaths` and `shelters_damaged` field descriptions | 99.5% | 0 | 95.2% | the defect is gone |
| **4** | draft 3 + the past-events rule reworded | **100%** | **0** | **95.2%** | **shipped as `003.1`** |
| 5 | draft 4 + "ALSO READ" lines named | 98.5% | 9 | 100% | Negev shelters zeros came back |

**What shipped** (prompt `003.1`): three lines added to the system prompt,

```
- A number the article does not give is null, never 0. "No deaths have been reported", "no loss of
  life so far" and "no damage to homes was reported" all mean null. Use 0 only when the article
  plainly says none happened, e.g. "no one was killed".
- displaced counts people who left their homes. People who are only "affected" are not displaced.
- If the article itself recalls an earlier disaster at a place it reports on (e.g. an anniversary),
  extract that too, with is_current_event false. Headlines of other stories ("Also read: ...") are
  not part of the article.
```

and the same rule on two field descriptions in the schema (D9 changed, see §14):

- `deaths`: "… None if not reported. 'No deaths have been reported' or 'no deaths were reported'
  is not a number: None. 0 only if the article says as a fact that nobody died".
- `shelters_damaged`: "… None if not reported, including 'no damage was reported'. 0 only if the
  article says as a fact that nothing was damaged".

**What the drafts showed.**

1. A rule only in the system prompt was not enough for the two hardest cases. A rule on the
   field description, where the model writes the value, fixed them.
2. `gemini-3.1-flash-lite` gives the same answer in every run, but its answer depends on wording
   elsewhere in the prompt. Draft 5 changed only the last line, and the Negev `shelters_damaged`
   zeros came back. A prompt change must be measured even when it looks unrelated (rule 8).
3. Draft 4 has one known fault. It extracts the "ALSO READ: Earthquake … off Japan's coast; no
   damage reported" headline as an earthquake with `is_current_event` false and
   `shelters_damaged` 0. A non-current event is not exported, so it is not on the map, and the
   0 is flagged for review. Draft 5 fixed it but brought other errors back. Iterating further
   on 13 synthetic articles would fit the prompt to the gold set, so this waits for the private
   gold set of real articles (D1).

The spec 001 test that pinned the prompt to the legacy script's (decision D4 in spec 001, "revisit
in 003") becomes `test_the_prompt_is_the_legacy_prompt_plus_the_measured_spec_003_changes`: the
legacy prompt plus exactly the three lines above, and the legacy schema plus exactly the two
descriptions.

The recorded scores are in [tasks.md](tasks.md#verification).

## 13. CLI

```
dtrack eval [--gold DIR] [--model NAME ...] [--runs N] [--out FILE] [--compare FILE]
dtrack review [--accept ID ...] [--reject ID ...]
dtrack reextract [--dry-run]
```

`ingest` and `batch` now print each event's confidence and flags. The model line reads
`model gemini-3.1-flash-lite (3.1-flash-lite-05-2026), prompt 003.1`. Exit codes are as before:
`eval` exits 1 on a failed request and 2 on a bad gold set or bad option.

## 14. Decisions

| # | Decision | Why | Revisit in |
|---|---|---|---|
| D1 | Synthetic gold articles in the repo, real ones in a private gold set | Public repo; one rule per article (§7) | 006 (local languages) |
| D2 | Greedy pairing by shared names, same hazard first | Small articles; easy to explain (§8) | — |
| D3 | An unfound gold event's fields count as wrong | A model must not score better by finding less | — |
| D4 | Rule-based confidence, measured against the gold set | Free, explainable, calibratable (§5) | 004 adds location checks |
| D5 | Flags in a JSON column on reports | No new table; read per report only | 007 |
| D6 | eval reuses `ok` and `invalid` answers from the log | Rule 7; a re-score is free (§10) | — |
| D7 | Re-extract replaces reports and events | One report per event until 005 (§11) | 005 |
| D8 | Version looked up for the served model, once per run | The reply doesn't carry it; the list does (§3) | — |
| D9 | ~~The prompt fix touches the system prompt only~~ The prompt fix adds three prompt rules and the null rule to two field descriptions | Measured: the prompt rule alone left 6 false zeros; on the field descriptions it left none (§12) | — |
| D10 | Review is accept or reject, no hand edits | Hand edits need an audit trail (rule 1) | later spec |
