# Spec 001 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Project skeleton.** `pyproject.toml` (uv, hatchling, `dtrack` entry point), `src/`
  layout, `.env.example`, `README.md`. Move the original script to `legacy/`. Test fixtures
  block the network and remove API keys from the environment. [S001-8.1]
- [x] **T2 Config.** `Settings`, `load_settings()`, the pinned-model check, the missing-key
  error. [S001-2.1, 2.2, 2.4]
- [x] **T3 Hazard codes.** `hazards.py` mapping, plus a test that the mapping and the LLM schema
  list the same hazard types. [S001-5.1, 5.3]
- [x] **T4 Articles.** Fingerprint and URL normalisation. [S001-3.2, 3.4]
- [x] **T5 Database.** `models.py` and `db.py` (tables, hazard seeding). [S001-4.1, 5.2]
- [x] **T6 Extraction.** Copy the schema and prompt unchanged. `Extraction`, `GeminiExtractor`
  with `include_raw` model recording, and the prompt-fingerprint guard. [S001-2.3, 2.5]
- [x] **T7 Geocoding.** Attempt order, highway filter, country restriction, rate limiter,
  `NominatimClient`, outcome statuses. [S001-6.1–6.6]
- [x] **T8 Pipeline.** `ingest_article()`: duplicate skip, all-or-nothing transaction, one event
  per report, shared locations, NULL figures, articles with no events.
  [S001-3.1, 3.3, 3.5, 4.2–4.6, 6.5]
- [x] **T9 Export.** GeoJSON features, legacy property names plus new ones, atomic write,
  filtering. [S001-4.5, 5.2, 7.1–7.4]
- [x] **T10 CLI.** `dtrack ingest` and `dtrack export`, exit codes, printed output. [S001-1.1–1.3, 2.4]
- [x] **T11 Spec checks.** The AC coverage test and the live Assam test. [S001-8.2, 8.3]
- [x] **T12 Verify.** Full suite, lint, a CLI run end to end, roadmap status → Done.

## Verification (2026-12-03)

**Offline suite:** `uv run pytest` gave **78 passed**, 1 deselected (the live test), in under
1.5 s. No network access and no API key: sockets are blocked by an autouse fixture.
`uv run ruff check .`: clean.

**AC coverage:** 35 / 35 criteria are named by at least one test (`tests/test_spec_coverage.py`).

**Parity with the legacy script:** a test runs the legacy file's `SYSTEM_PROMPT`, `DisasterEvent`
and `EventList` and checks that the prompt and the JSON schema sent to Gemini are identical
(decision D4).

**Do the tests catch breakage?** Each behaviour below was broken on purpose, and the named test
failed for the right reason. The code was restored afterwards.

| Mutation | Caught by |
|---|---|
| Duplicate check removed | `test_the_same_article_twice_costs_nothing_and_adds_nothing` |
| GeoJSON written as `[lat, lon]` | `test_points_in_lon_lat_order` |
| Highway filter removed | `test_streets_are_skipped_unless_searching_for_the_landmark` |
| Commit after each event instead of once | `test_database_failure_midway_rolls_back_the_whole_article` (`[1,1,1,1] != [0,0,0,0]`) |
| An AC's only test docstring loses its ID | `test_every_acceptance_criterion_has_a_test` |

The commit-per-event mutation also exposed a real gap. The duplicate-race handler treated any
integrity error as "already stored". It now only does so when the fingerprint constraint failed,
and `test_same_text_stored_by_another_process_mid_run_is_reported_as_duplicate` covers the race.

**Installed `dtrack` command, run in an empty folder:**
`export` with no key → exit 0 and an empty layer. Blank input → exit 2. No key → exit 2 with a
message naming `GOOGLE_API_KEY` and `.env`. `DT_LLM_MODEL=gemini-flash-latest` → exit 2.

**Real Nominatim, canned extraction** (no Gemini key in this project): the Assam sample's 3 events
all matched (Dhemaji `relation 2026407`, Morigaon `node 567383141`, Haflong `relation 10052294`).
The GeoJSON has 3 features in `[lon, lat]`. The database has 1 article, 3 reports, 3 events and
3 locations. Re-running reported "Already processed: … article #1".

**S001-8.3 (live Gemini), run 2026-12-03 after the key was added:**
- On `gemini-2.5-flash`: **passed**. But the API reported that `gemini-3.5-flash-lite` answered,
  and a second run gave Morigaon deaths = 0. This led to [amendment A1](design.md#11-amendments).
- On the new default `gemini-3.1-flash-lite`: every check passes except Morigaon `deaths is None`
  (got `0`). This is a known defect, left failing until spec 003 fixes the prompt. The check now
  runs last, so it doesn't hide the others.

**Findings passed on to later specs:**
- *Precision label (spec 004):* "Dhemaji" matched the **district boundary** but is labelled
  `local`, because the label says which *query* matched, not what kind of place was found. Spec
  004 should set precision from the matched OSM object (`boundary/administrative` + admin level)
  and from the gazetteer.
- *Spelling (spec 004):* OSM calls the district "Marigaon", while the news says "Morigaon". This is
  the case official district codes are meant to solve.
