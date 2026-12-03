# Spec 004 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T0 Research and design.** Licences, layouts and contents of GADM 4.1 and geoBoundaries for India
  (both files inspected locally); Nominatim's live `format=json` fields; `/lookup` geometry. Findings in design §2, §7, §10.
- [x] **T1 Dependencies, migration 0004, models.** shapely, pycountry; `admin_areas`; new columns. Constitution C3. [S004-9.1, 9.2]
- [x] **T2 geocode.py**: precision from the object; no country, no business; `NominatimClient.geometry()`. [S004-4.1–4.4, 6.1]
- [x] **T3 gazetteer.py: loading.** Layouts, country, validation, repair, one source per country, parents, list. [S004-1.1–1.7]
- [x] **T4 gazetteer.py: lookups.** Containing, place keys and fuzzy names, states, distance. [S004-2.3]
- [x] **T5 locate.py: Locator.** Fallback, codes, checks, geometry. checks.py severities. [S004-2.1, 2.2, 3.1–3.5, 5.1–5.3, 6.1, 6.2]
- [x] **T6 Pipeline, reextract, regeocode** locate before saving. Move the S003-6.1 tests to S004-3.4. [S004-3.4, 7.4]
- [x] **T7 Export**: admin properties, landmarks layer. [S004-6.3, 8.1]
- [x] **T8 CLI**: `gazetteer load` / `list`, `locate`, codes in the ingest output. [S004-1.7, 7.1–7.3, 8.2]
- [x] **T9 Verify**: full suite, lint, mutations, real files and real Nominatim on a scratch database,
  live tests, README, roadmap → Done, then commit.

## Verification (2026-12-03)

**Tests.** `uv run pytest`: 370 passed offline, in about 5 s. `uv run ruff check .`: clean. Every
S004 criterion is named by a test (`test_spec_coverage`); S002-8.4 and S003-6.1 are superseded
by S004-9.2 and S004-3.4. `uv run pytest -m live`: 5 passed, including the new real-Nominatim
test. Live results: Dhemaji matched at rank 10 and was labelled district, Morigaon at rank 18
and was labelled local, and NH 715's line came back from `/lookup`.

**Mutations.** 17 deliberate faults were applied one at a time. Examples: a 30 km tolerance;
rank 10–12 not counted as district; shops or countries accepted; a fallback on error; a
reviewer's decision overwritten; no one-source rule; parents not filled; the largest overlapping
area winning. The first run caught 14. The three survivors showed tests that didn't test what
they said:

- The region-point test was rescued by the district fallback before the check ran. It now uses
  an ambiguous Bilaspur.
- The line test had no landmark node. A hospital node was added.
- No fixture had overlapping areas. A neighbouring country's file was added.

After those fixes, all 17 are caught.

**Real boundary files** (downloaded to a scratch folder, not committed), loaded into a copy of
`data/disaster_tracker.db`:

| File | Areas | Load time | Notes |
|---|---|---|---|
| GADM 4.1 `gadm41_IND_2.json.zip` | 676 districts | < 1 s | read from the zip |
| GADM 4.1 `gadm41_IND_1.json.zip` | 41 states | < 1 s | |
| geoBoundaries ISR ADM2, ADM1 (CC0) | 15 + 6 | < 1 s | 14 of 15 districts got a state; the Golan is in no ADM1 area |
| geoBoundaries IND ADM2, ADM1 | 735 + 36 | 0.6 s each | refused while GADM held IN (exit 2), loaded with `--replace` (717 GADM areas removed); 734 of 735 got a state. Lakshadweep's label point is off the simplified state's islands |

**The gold set through the real pipeline.** `dtrack batch evaluation/gold` ran the 13 articles
with Gemini's stored answers (0 requests) and real Nominatim (about 34 s). It saved 21 reports,
18 of them mapped. For each report with a gold district, the district its point lies in was
compared with that gold district:

| | GADM 4.1 | geoBoundaries 2021 |
|---|---|---|
| Point in the gold district | 15 of 16 | 16 of 16 |
| The one that isn't | Majuli: GADM predates the 2016 district, so the point is in Jorhat and gets the info flag `district_unknown` | — |
| `outside_district` / `outside_state` on the real set | 0 / 0 | 0 / 0 |
| `state_unknown` (information only) | Delhi (GADM: `NCTofDelhi`); 3 Negev reports ("Negev" is a region, not one of Israel's districts) | the 3 Negev reports |
| Lines fetched | 1, Nahal Ashosh (a stream, matched as a way) | — |

"Jagatsinghpur" in the article was matched to GADM's "Jagatsinghapur" by the fuzzy name rule.

**A fault found and fixed.** The place query "Dahej" matched Dahej railway station, a node with
class `railway`, and it was labelled `landmark`. A node is a point in a place, so the landmark
classes now apply only to ways and relations. S004-4.1, design §7 and a test were updated.
`dtrack locate` then changed exactly that report (landmark → local).

**Wrong names caught.** In a copy of the database, three reports were given wrong district or
state names. `dtrack locate` flagged all three, sent them to review and set their confidence to
low:

- Morigaon labelled Nagaon: "10 km outside Nagaon … it is in Morigaon".
- Supaul labelled West Bengal: "108 km outside West Bengal … it is in Bihar".
- Kendrapara labelled Jagatsinghpur: "23 km outside Jagatsinghpur … it is in Kendrapara".

A second `dtrack locate` made 0 Nominatim requests; all 23 questions were answered from the cache.

