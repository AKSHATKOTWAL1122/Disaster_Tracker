# Spec 003 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T0 Design.** Write design.md. Decisions made before it was written (2026-12-03), all carried into it:
  - Gold set = `evaluation/gold/NAME.txt` + `NAME.json`. The articles are **synthetic**, because
    the repo is public and real news text is copyrighted. Real articles go in a private gold set
    under `data/gold/` (git-ignored), in the same format. Score files go in `evaluation/scores/`.
  - Planned seed articles (13, about 20 events): assam-floods, idukki-road-landslide (NH 85,
    explicit zero), barmer-shelters (kutcha houses ≠ people), negev-roads (Route 90 / Route 40 /
    Ze'elim), kullu-anniversary (not current; families), bihar-lakh (1.2 lakh, "eleven"),
    odisha-cyclone ("two lakh", "Three"), assam-totals (9 = 6 + 3), delhi-heatwave-unrelated
    (ALSO READ lines), no-disaster (markets), uttarakhand-month (2025-08, "Forty-five"),
    dahej-industrial, majuli-no-loss-of-life ("affected" ≠ displaced). Each label carries `covers` tags.
  - Pairing is greedy: same hazard first, then more shared names. Names compare by `name_key`
    (NFKC, casefold, apostrophes dropped, other punctuation turned into spaces), and a name also
    matches when it is contained as whole words.
  - Confidence is rule-based from flags (transparent, free, measured against the gold set). A
    model's own confidence isn't calibrated, and N runs per article costs N times as much.
  - Flags live in a JSON column `reports.flags`, so there is no new table and S002-8.4 holds.
    Migration 0003 adds `llm_calls.model_version`, `reports.confidence/flags/review_status/reviewed_at`
    and `events.confidence`.
  - The version lookup is `GeminiExtractor.model_version(name)` via `self.llm.client.models.get`.
    `LoggedExtractor` uses it duck-typed and caches it per name.
  - `LoggedExtractor.request(text)` makes a fresh request with no stored-answer lookup, for eval.
    eval reads `ok` and `invalid` rows itself.
  - Re-extract replaces reports and events, because events are one per report until spec 005.
    Revisit in 005.
  - Prompt drafts use scratch databases. Only the baseline and the final prompt are logged in `data/`.
  - D4's legacy-prompt test (`test_prompt_and_schema_are_unchanged_from_the_legacy_script`) must be
    replaced by one that names exactly what changed from the legacy prompt.
- [x] **T1 Migration 0003 + models.** [S003-9.1, 1.1]
- [x] **T2 Model version** in extract.py / llm_calls.py, plus the version-change warning and CLI output. [S003-1.1–1.4]
- [x] **T3 checks.py**: numbers in text (digits, words, lakh/crore/million), zero, total of others, dates, large. [S003-5.1–5.6]
- [x] **T4 Pipeline**: flags, confidence and review status saved at ingest; a shared `_save_reports` helper. [S003-6.1, 6.2]
- [x] **T5 Export**: `confidence`, `review_status`, rejected events left out. Move the S001-7.1 test to S003-6.5. [S003-6.5]
- [x] **T6 review.py + `dtrack review`.** [S003-6.3, 6.4]
- [x] **T7 gold.py + the seed gold set.** [S003-2.1–2.4]
- [x] **T8 scoring.py**: pairing, field scores, figure counts, consistency, check calibration. [S003-3.1–3.5, 4.3, 4.8]
- [x] **T9 evaluate.py + `dtrack eval`**: reuse the log, score file, `--compare`. [S003-4.1–4.7]
- [x] **T10 reextract.py + `dtrack reextract`.** [S003-7.1–7.5]
- [x] **T11 Live baseline**: eval with prompt 001.1 on gemini-3.1-flash-lite, gemini-3.5-flash-lite and
  one flash model, 3 runs each, logged in the default database. [S003-8.3]
- [x] **T12 Prompt fix** (PROMPT_VERSION 003.1): try drafts in scratch databases, record the final
  score, add the rule 8 guard tests. [S003-8.1, 8.2]
- [x] **T13 Verify**: full suite, lint, mutations, live S001-8.3, README, roadmap → Done, then commit.

## Verification (2026-12-03)

**Offline suite:** `uv run pytest`: 276 passed, no network, no key, no real waiting. `uv run ruff
check .`: clean. Every spec 003 criterion is named by at least one test
(`test_every_acceptance_criterion_has_a_test`). S001-7.1 is superseded by S003-6.5 and no longer
named.

**Mutations** (each applied alone, the suite run, then undone): 14 of 14 caught.

| Mutation | Caught by |
|---|---|
| A 0 is not flagged | `test_every_zero_is_flagged` |
| Medium confidence counted as high | `test_confidence_comes_from_the_most_serious_flag` |
| A large figure doesn't need review | `test_review_is_needed_below_high_confidence_or_for_a_large_figure` |
| A date after the article is allowed | `test_dates_after_publication_or_malformed_are_flagged` |
| Ingest checks dates against today, not the article's date | `test_dates_are_checked_against_the_articles_publication_date` |
| Rejected reports are exported | `test_rejecting_takes_the_event_off_the_map_but_keeps_it` |
| `True` scored as `1` | `test_a_field_is_correct_when_it_matches_an_accepted_value` |
| eval doesn't reuse invalid answers | `test_an_invalid_answer_counts_as_an_answer_with_no_events` |
| reextract ignores the prompt version | `test_only_articles_answered_by_another_model_or_prompt_are_planned` |
| reextract leaves events with no reports | `test_reports_and_events_are_replaced_as_ingest_makes_them` |
| The model version isn't logged | `test_the_score_file_records_everything_needed_to_compare_later` |
| The gold fingerprint ignores the labels | `test_the_fingerprint_changes_with_texts_and_labels_only` |
| review applies decisions before checking the IDs | `test_an_unknown_id_changes_nothing` |
| A stored answer loses its version | `test_ingest_shows_the_model_version_also_for_a_stored_answer` |

The first run missed the date mutation: no test went through ingest with a publication date
earlier than the day it was saved. `test_dates_are_checked_against_the_articles_publication_date`
was added, and the mutation is now caught.

**Recorded scores** (`dtrack eval`, 13 articles, 20 events, gold fingerprint `e62f5b71a402da60`,
3 runs per article and model, real Gemini, logged in the default database):

| Model (listed version) | Prompt | Field accuracy | Events found | Extracted that match | False zeros (deaths) | Cells agreeing across runs | Output tokens |
|---|---|---|---|---|---|---|---|
| `gemini-3.1-flash-lite` (`3.1-flash-lite-05-2026`) | 001.1 | 91.1% | 95.0% | 100% | 24 (15) | 100% | 10,335 |
| | **003.1** | **100%** | **100%** | 95.2% | **0 (0)** | **100%** | 11,685 |
| `gemini-3.5-flash-lite` (`3.5-flash-lite-07-2026`) | 001.1 | 98.2% | 100% | 98.4% | 9 (6) | 94.6% | 11,237 |
| | 003.1 | 99.3% | 100% | 95.2% | 4 (3) | 96.5% | 11,301 |
| `gemini-3.6-flash` (`3.6-flash-07-2026`) | 001.1 | 99.0% | 100% | 100% | 6 (6) | 94.1% | 41,824 |
| | 003.1 | 99.8% | 100% | 100% | 0 (0) | 96.1% | 43,276 |

Score files: `evaluation/scores/2026-12-03_prompt-001.1.json` (S003-8.3) and
`evaluation/scores/2026-12-03_prompt-003.1.json` (S003-8.1, 8.2). How the prompt got there,
draft by draft, is in [design §12](design.md#12-the-prompt-fix-r8).

**Choosing the model (R4.3):** keep `gemini-3.1-flash-lite`. It is the most accurate on this gold
set, the only one that gives the same answer in every run, and the cheapest (the flash model
writes about 3.7 times as many output tokens). Two caveats: the prompt drafts were measured on
this model only, so the gold set favours it; and 13 synthetic articles are a small sample. The
choice should be measured again on a private set of real articles (D1).

**Known fault left:** with 003.1, `gemini-3.1-flash-lite` extracts the "ALSO READ: Earthquake …
off Japan's coast" headline as a non-current earthquake, with `shelters_damaged` 0. It isn't
exported, and its 0 is flagged. A fix (draft 5) brought back other false zeros, so it was not
shipped (design §12).

**Real upgrade and re-extract.** Spec 002's code (HEAD, a scratch worktree) ingested the Assam
sample with real Gemini and Nominatim into a scratch database. Morigaon deaths came back `0`, the
known defect. Then the new code:
- `dtrack review` upgraded the database to revision `0003`. The three reports have no confidence
  and no review status, and the log row has no model version (S003-9.1). 0 reports to review.
- `dtrack reextract --dry-run`: "article #1: was gemini-3.1-flash-lite, prompt 001.1 (needs a
  request)", and nothing changed.
- `dtrack reextract`: one request, printed `Morigaon: deaths 0 → None`, exit 0. All three reports
  `high`, no flags. The new log row has version `3.1-flash-lite-05-2026` and prompt `003.1`, and
  the old row is kept.
- `dtrack reextract` again: 0 to re-extract, 1 already up to date.

**Live tests** (`uv run pytest -m live`): 4 passed, including:
- S001-8.3 (the Assam sample end to end), which failed on Morigaon `0` until this spec;
- `test_a_real_request_records_the_listed_model_version`.

**Found during verification: Gemini requests had no time limit** (spec 002 design, amendment A1).
A draft eval stopped on one request for 23 minutes. The library's default timeout is none. Also,
`google-genai` raises `httpx2` errors, which the spec 002 retry check didn't recognise, so a real
timeout wasn't retried. Requests now time out after 120 s, and `httpx2` network errors are
transient. Tests were added under S002-1.1. The fixed eval then ran to the end.
