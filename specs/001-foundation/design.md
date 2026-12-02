# Spec 001 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

```
pyproject.toml   uv.lock   .env.example   README.md
legacy/10.Disaster_news_to_database.py     original script, kept unchanged for reference
specs/                                      this folder
src/disaster_tracker/
  config.py     Settings from env / .env; pinned-model check               R2
  hazards.py    our hazard types → GLIDE + EM-DAT codes                     R5
  schema.py     LLM output schema (DisasterEvent, EventList), unchanged     -
  extract.py    system prompt, PROMPT_VERSION, Extractor, GeminiExtractor   R2.3
  geocode.py    attempt order, Nominatim client, rate limiter               R6
  articles.py   text fingerprint, URL normalisation                         R3
  models.py     SQLAlchemy tables                                           R4
  db.py         engine, create tables, seed hazard_types                    R4, R5
  pipeline.py   ingest_article(): dedup → extract → geocode → save          R3, R4
  export.py     GeoJSON export                                              R7
  cli.py        `dtrack ingest`, `dtrack export`                            R1
tests/          offline tests (fakes for LLM and geocoder), one live test
```

Each module does one job and has no import-time side effects. The script used to create
the LLM client when it was imported. Now `GeminiExtractor` imports `langchain_google_genai`
only when it is built, so `dtrack export` and the tests never load it.

## 2. Data model

```
hazard_types 1───* events 1───* reports *───1 articles
                     │              │
                     *              *
                     └──1 locations 1┘
```

- An **article** is one piece of text as received.
- A **report** is one event *as one article describes it*: its own place names and its own
  numbers. Numbers live here, so each one traces to exactly one article.
- An **event** is the real-world disaster. In this spec every report creates its own
  event (S001-4.3). Spec 005 merges reports into shared events and computes the event's
  headline figures from all of them.
- A **location** is one OpenStreetMap object, shared by every report that matched it.

### `articles`

| column | type | notes |
|---|---|---|
| id | int PK | |
| text | text, not null | exactly as given (S001-3.1) |
| fingerprint | char(64), not null, **unique** | SHA-256 of normalised text (S001-3.2) |
| url | text | as given |
| url_normalized | text, indexed | see §4 (S001-3.4) |
| title, outlet | text | |
| published_on | date | |
| language | text | ISO 639-1; empty until spec 006 |
| ingested_at | timestamp (UTC), not null | |

### `reports`

| column | type | notes |
|---|---|---|
| id | int PK | |
| article_id | FK → articles, not null | |
| event_id | FK → events, not null | |
| location_id | FK → locations | null when not geocoded |
| hazard_code | FK → hazard_types, not null | |
| landmark, place, district, state | text | as the article named them |
| country | text, not null | |
| country_code | text | |
| search_names | JSON list | alternative spellings from the LLM |
| event_date | text | `YYYY-MM-DD` or `YYYY-MM`. Partial dates are allowed, so this is not a DATE column |
| deaths, displaced, shelters_damaged | int, **nullable** | null = not reported (S001-4.5) |
| is_current | bool, not null | |
| summary | text, not null | |
| geocode_status | text, not null | `matched` / `not_found` / `error` (S001-6.5) |
| geocode_precision | text | `local` / `landmark` / `district` / `region` |
| geocode_query | text | the query that matched |
| geocode_error | text | the error message when status = `error` |
| llm_model | text, not null | model the API reported (S001-2.3) |
| prompt_version | text, not null | |
| extracted_at | timestamp (UTC), not null | |

### `events`

Same place, date, figure, `is_current` and `summary` columns as `reports`, plus
`hazard_code`, `location_id`, `created_at` and `updated_at`. In this spec they are copied
from the event's only report. In spec 005 they become the merged headline values.

### `locations`

| column | type | notes |
|---|---|---|
| id | int PK | |
| geocoder | text, not null | `nominatim` |
| osm_type | text | `node` / `way` / `relation` |
| osm_id | bigint | |
| lat, lon | float, not null | WGS84 |
| feature_class, feature_type | text | Nominatim's `class` / `type`, e.g. `boundary` / `administrative` |
| display_name | text | Nominatim's full name, for checking by eye |
| created_at | timestamp, not null | |
| | **unique (geocoder, osm_type, osm_id)** | same OSM object → same row (S001-4.4) |

Precision and the matched query sit on the **report**, not the location. One OSM
object can be reached by a precise query in one article and a district-level query in
another.

### `hazard_types` (seeded from `hazards.py` on every start-up)

`code` PK · `label` · `glide_code` · `emdat_key` · `emdat_group` · `emdat_subgroup` ·
`emdat_type` · `emdat_subtype` · `note`

## 3. Hazard mapping (S001-5.1)

Sources, checked 2026-12-03:
- EM-DAT classification tree: <https://doc.emdat.be/docs/data-structure-and-content/disaster-classification-system/>
- GLIDE event codes: the "Select Event" list on <https://glidenumber.net/glide/public/search/search.jsp>

| our code | GLIDE | EM-DAT key | EM-DAT subgroup › type › subtype | note |
|---|---|---|---|---|
| flood | FL | nat-hyd-flo-flo | Hydrological › Flood › Flood (General) | |
| flash_flood | FF | nat-hyd-flo-fla | Hydrological › Flood › Flash flood | |
| cloudburst | FF | nat-hyd-flo-fla | Hydrological › Flood › Flash flood | **Our choice.** Neither standard has a cloudburst code. It is extreme short rainfall whose damage is flash flooding. We keep `cloudburst` as our own code. |
| cyclone | TC | nat-met-sto-tro | Meteorological › Storm › Tropical cyclone | |
| storm | ST | nat-met-sto-sto | Meteorological › Storm › Storm (General) | GLIDE ST = "Severe local storm" |
| earthquake | EQ | nat-geo-ear-gro | Geophysical › Earthquake › Ground movement | |
| tsunami | TS | nat-geo-ear-tsu | Geophysical › Earthquake › Tsunami | |
| landslide | LS | nat-hyd-mmw-lan | Hydrological › Mass movement (wet) › Landslide (wet) | **Our choice.** Most landslides in news are rain-triggered. Earthquake-triggered ones are EM-DAT `nat-geo-mmd-lan`, which needs the LLM to tell them apart (later spec). |
| drought | DR | nat-cli-dro-dro | Climatological › Drought › Drought | |
| heatwave | HT | nat-met-ext-hea | Meteorological › Extreme temperature › Heat wave | |
| wildfire | WF | nat-cli-wil-wil | Climatological › Wildfire › Wildfire (General) | |
| industrial_accident | AC | tec-ind-ind-ind | Industrial accident › Industrial accident (General) | EM-DAT group is *Technological* |
| other | OT | none | none | |

All other EM-DAT groups are *Natural*.

## 4. Fingerprints and URLs (R3)

**Fingerprint.** `sha256(" ".join(unicodedata.normalize("NFKC", text).casefold().split()))`.
NFKC makes look-alike Unicode forms equal, which matters for Hindi and Bengali text pasted from
different sites. Case-folding plus whitespace collapsing ignores copy-paste noise.

**Why skip duplicates by text and not by URL** (S001-3.3):
- The same wire story (PTI, Reuters) appears under many URLs. Matching on text catches it.
- A live-updated story keeps its URL while its numbers change (6 → 11 → 14 deaths). Those
  updates are exactly what spec 005's figure timeline needs, so a changed text at the same
  URL is a new article. Spec 006 adds a "fetched this URL recently" check before
  downloading, which is about saving bandwidth, not about which text to keep.

**URL normalisation:** lower-case scheme and host. Drop the fragment and the tracking
parameters (`utm_*`, `fbclid`, `gclid`, `mc_cid`, `mc_eid`). Sort the remaining query
parameters. Remove the trailing `/` from the path. `www.` is kept, because removing it is
not always safe.

## 5. Ingest flow (`pipeline.ingest_article`)

```
text, metadata
  │ 1. blank? ─────────────────────────► EmptyArticleError   (no calls; S001-1.3)
  │ 2. fingerprint already stored? ────► Duplicate(article_id) (no calls; S001-3.3)
  │ 3. extractor.extract(text)  ───────► raises → nothing stored (S001-4.6)
  │ 4. geocode every event      ───────► never raises; status per event (S001-6.5)
  │ 5. one transaction:
  │      insert article
  │      for each event: get-or-create location → insert event → insert report
  │    any error → rollback, nothing stored (S001-4.6)
  ▼
IngestResult(article_id, outcomes=[…])
```

Geocoding (step 4) runs **before** the transaction opens. That keeps the SQLite write lock
short. At 1 request/second, five geocodes take five seconds, and other writers would wait
that long if the lock were held. If two processes ingest the same text at the same moment,
the unique constraint on `fingerprint` turns the second insert into a duplicate result
instead of a second copy.

## 6. Interfaces (constitution rule 10)

```python
class Extractor(Protocol):
    def extract(self, text: str) -> Extraction: ...       # Extraction(events, model, prompt_version)

SearchFn = Callable[[str, str | None], list[dict]]          # (query, country_code) -> Nominatim hits
```

- `GeminiExtractor` wraps `ChatGoogleGenerativeAI(...).with_structured_output(EventList,
  include_raw=True)`. `include_raw` gives back the raw message, and its
  `response_metadata["model_name"]` is the model version the API served. That value is
  what goes into `reports.llm_model`.
- `NominatimClient` is a `SearchFn`. A `RateLimiter` makes it wait until 1 second has passed
  since the previous request. The script instead slept a full second *after* every request,
  even when the next request came later anyway. The clock and the sleep function are
  injected, so the test doesn't really wait.
- `geocode_event(event, search)` holds the attempt order from the script (S001-6.1/6.2/6.3).
  It's a pure function over `search`, so the order can be tested with a fake.

## 7. Configuration (R2)

| env var | default | |
|---|---|---|
| `GOOGLE_API_KEY` | none | needed only by `dtrack ingest` |
| `DT_LLM_MODEL` | `gemini-3.1-flash-lite` (was `gemini-2.5-flash`, see [A1](#a1-2026-12-03-model-names-are-not-pins)) | refused if it contains `latest` |
| `DT_DATA_DIR` | `./data` | holds the database and GeoJSON by default |
| `DT_DATABASE_URL` | `sqlite:///<data dir>/disaster_tracker.db` | any SQLAlchemy URL |
| `DT_GEOJSON_PATH` | `<data dir>/disaster_events.geojson` | |
| `DT_NOMINATIM_URL` | `https://nominatim.openstreetmap.org/search` | |
| `DT_NOMINATIM_USER_AGENT` | `disaster-tracker/0.1 (spec-driven learning project)` | set your own contact details here |

The `.env` file is found by searching upward from the current folder. Real environment
variables override `.env` values.

~~`gemini-2.5-flash` is a *stable* model code: Google's stable codes don't change behind your
back.~~ **Wrong, see [A1](#a1-2026-12-03-model-names-are-not-pins).** Google answers some model
names with a different model. The `-latest` aliases are still refused, because they change by
design. But no name is a guarantee, which is why each report records the model that really
answered (S001-2.3).

## 8. GeoJSON (R7)

Features are built from `events ⋈ locations ⋈ hazard_types`, plus each event's first report
and its article (for `source_url`, `geocoded_from` and `precision`). `is_current_event` stays
an integer `1` so QGIS filters written for the old file keep working. The file goes to
`<path>.tmp` and is then moved over the old file with `os.replace`, which is atomic on one
filesystem.

## 9. CLI (R1)

```
dtrack ingest [FILE|-] [--url URL] [--title T] [--outlet NAME] [--published YYYY-MM-DD]
dtrack export
```

Exit codes: `0` success (a duplicate counts as success), `1` the LLM or database failed,
`2` bad input or configuration. `main(argv, extractor=None, search=None)` accepts fakes, so the
CLI can be tested end to end offline.

## 10. Decisions

| # | Decision | Why | Revisit in |
|---|---|---|---|
| D1 | SQLAlchemy ORM on SQLite, plain lat/lon floats, no geometry column | No server needed. Geometry arrives with PostGIS | 007 |
| D2 | Skip duplicates by text fingerprint, not URL | Catches syndicated copies and keeps live updates (§4) | 006 |
| D3 | One event per report | Merging needs location quality first | 005 |
| D4 | LLM schema and prompt copied unchanged; `PROMPT_VERSION = "001.1"`. A test compares a SHA-256 of (system prompt + the JSON schema sent to Gemini) with a recorded value, so an edit can't slip through without a version bump (S001-2.5) | Changes must be measured first (constitution rule 8). Spec 002's extraction cache will be keyed on this version | 003 |
| D5 | A geocode error doesn't fail the article. Its status is stored | Re-geocoding failures later is cheap. Re-extracting is not | 002 |
| D6 | Tables created with `create_all`, no migration tool yet | No existing database to upgrade. The old script's `.db` isn't in this folder | 002 |
| D7 | `argparse`, not a CLI framework | One fewer dependency for two commands | — |
| D8 | Tests block real network connections in an autouse fixture | Proves S001-8.1 on every run, not just by convention | — |

## 11. Amendments

Factual corrections and changed defaults made after this spec was Done. No acceptance
criterion changed. See [specs/README.md](../README.md#correcting-a-finished-spec).

### A1 (2026-12-03): model names are not pins

**What was wrong.** §7 said `gemini-2.5-flash` was a stable model code that wouldn't change.
From 2026-12-01, Google answers `gemini-2.5-flash` with `gemini-3.5-flash-lite`. The installed
`langchain-google-genai` 4.5.4 documents this reroute (`_REROUTED_GEMINI_25_MODELS`), and the
API's own response confirmed it. That model uses fixed sampling, so the library drops
`temperature=0`.

**Evidence.** The first live run (S001-8.3) passed. The test checked the served model only
loosely, so it didn't notice the reroute. A CLI run straight afterwards gave Morigaon deaths =
`0`, though the article says "no deaths have been reported". A side-by-side run, Assam sample,
extraction only, 3 runs per model:

| Model asked for | Model that answered | Same answer all 3 runs | Morigaon deaths |
|---|---|---|---|
| `gemini-2.5-flash` | gemini-3.5-flash-lite | no | 0, None, 0 |
| `gemini-3.5-flash` | gemini-3.6-flash *(a reroute the library doesn't list)* | no | None ×3 |
| `gemini-3.1-flash-lite` | gemini-3.1-flash-lite | yes | 0 ×3 |

**Changes.**
1. The default model is now `gemini-3.1-flash-lite`: the only one that answered as itself and
   gave identical answers. Its error (0 for "no deaths reported") is the same on every run, so
   a prompt change can fix it and spec 003 can measure the fix. A random error can't be fixed
   that way.
2. Constitution rule 6 is reworded: a model name is a request, not a guarantee (constitution
   amendment C1).
3. Spec 002 will warn when the model that answers differs from the configured one, or from the
   previous run.

**Known defect left open.** With the new default, the live test (S001-8.3) fails on its
Morigaon `deaths is None` check. That is the real behaviour, and it is left failing on purpose
until spec 003 fixes the prompt and measures the fix.

Three runs of one article is thin evidence. The real model choice comes from spec 003's
measured accuracy and consistency.
