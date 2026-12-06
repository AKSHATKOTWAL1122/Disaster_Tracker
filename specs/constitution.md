# Constitution

These rules apply to every spec. A spec may not break one without first amending this
file, and the amendment must say why.

## Data principles

1. **Every number has a source.** Every figure (deaths, displaced, damaged shelters, …)
   is stored on a *report* that links to the *article* it came from. The article's full
   original text and URL are kept. If a number can't be traced to an article, it isn't stored.

2. **"Not reported" is not zero.** A missing figure is `NULL` from the LLM through the
   database to the map. Only a figure the article actually states can be `0`.

3. **Coordinates come from a geocoder or a boundary dataset, never from the LLM.**
   LLMs make up coordinates confidently.

4. **Flag, don't drop.** Doubtful data (a point outside the district it should be in, a
   number not found in the text, a date in the future) is kept and flagged for a person
   to review. It is never silently deleted or "fixed".

5. **Standards over home-made lists.** Hazard types map to GLIDE codes and EM-DAT
   classification keys. Administrative areas carry the code of the boundary dataset they
   come from (a GADM `GID`, a geoBoundaries `shapeID`), with HASC or ISO 3166-2 where the
   file has one (amendment C3). Our own labels may be finer, but they always carry the
   standard code too.

## Engineering principles

6. **Record what actually ran. A model name is a request, not a guarantee.** Providers
   answer some model names with a different model (amendment C1). So:
   - moving aliases such as `*-latest` are refused;
   - every report records the model the API says *answered*, plus the prompt version;
   - when the answering model differs from the one asked for, or changes between runs, the
     user is told (spec 002);
   - the model is chosen by measured accuracy and run-to-run consistency (spec 003), never
     trusted because of its name or a `temperature=0` setting.

7. **Never pay twice.** An article that has already been processed is not sent to the LLM
   again with the same model and prompt version.

8. **Prompt and schema changes are measured.** Once the accuracy harness exists (spec 003),
   no change to the prompt, the extraction schema or the model is merged without re-running it
   and recording the before and after scores.

9. **Be a good citizen of free services.** Follow each service's usage policy: Nominatim
   allows at most 1 request per second and requires an identifying User-Agent. News sites:
   obey `robots.txt`, read with our own User-Agent, and wait at least 2 s between two pages of
   a site, or its `Crawl-delay`. GDELT: at most one request every 5 s. ReliefWeb: only with an
   app name it approved. A source whose terms forbid automated reading is not used (amendment C4).
   Map tiles: OpenStreetMap's standard tiles only as a person's browser views them, with their credit
   on the map and nothing downloaded ahead; heavier use configures another tile service (amendment C6).

10. **External services sit behind interfaces.** The LLM, geocoder, news fetchers and
    notifiers are injected. Tests use fakes, so the normal test suite runs offline, with no
    API key, for free. Real-service tests are marked `live` and are opt-in.

11. **All-or-nothing writes.** Processing one article either saves everything it produced or
    saves nothing, so a failed run can simply be repeated.

12. **Dialect-neutral database code.** Data lives in SQLite or in PostgreSQL with PostGIS, through
    SQLAlchemy, and the same code runs on both (amendment C5). PostgreSQL-only SQL is allowed only in
    `spatial.py` and in migrations, behind a dialect check. The offline test suite passes on both:
    `DT_TEST_POSTGRES` runs it on PostgreSQL.

13. **Specs first, tests name their criteria.** No feature code without a spec. Every
    acceptance criterion has a test whose docstring contains its ID.

## Tech baseline

| Concern | Choice |
|---|---|
| Language | Python ≥ 3.12, `src/` layout, packaged with `uv` (`uv.lock` committed) |
| LLM | Gemini through `langchain-google-genai`, structured output (Pydantic) |
| Geocoding | OpenStreetMap Nominatim (free tier) |
| Database | SQLAlchemy 2 ORM on SQLite (the default) or PostgreSQL 13+ with PostGIS 3, through psycopg 3 (amendment C5) |
| Schema changes | Alembic migrations, shipped inside the package; one per spec that changes a table (amendment C2) |
| Geometry | Shapely 2 (GEOS, the library PostGIS uses); shapes stored as WKB (amendment C3). On PostgreSQL, PostGIS geometry columns computed by the database from them (amendment C5) |
| Boundaries | GADM or geoBoundaries files the user downloads and loads; never committed or shipped (licences) |
| Country codes | `pycountry` (ISO 3166) |
| Map output | GeoJSON (EPSG:4326) for QGIS; a web dashboard for everyone else: Streamlit (on this computer, headless, usage statistics off) drawing a Folium (Leaflet) map, reading the database read-only (amendment C6) |
| Summaries | Markdown, printed and written to a file (amendment C6) |
| News collection | `feedparser` (RSS/Atom), `trafilatura` (main text of a page), `py3langid` (language); GDELT DOC 2.0 and ReliefWeb v2 APIs (amendment C4) |
| Tests | `pytest`; lint with `ruff` |
| Secrets | `.env` in the project folder (git-ignored); `.env.example` is committed |

## Amendments

| # | Date | Rule | Change | Why |
|---|---|---|---|---|
| C1 | 2026-12-03 | 6 | "The model is pinned in config" became "a model name is a request, not a guarantee": record the answering model, warn on change, choose by measurement | Google answers `gemini-2.5-flash` with `gemini-3.5-flash-lite` (from 2026-12-01), and `gemini-3.5-flash` with `gemini-3.6-flash`. Both ignore `temperature=0`. The same article gave Morigaon deaths `None` on one run and `0` on the next. Evidence: spec 001 design, amendment A1 |
| C2 | 2026-12-03 | Tech baseline | Added Alembic for schema changes | Spec 002 adds a column to an existing table, and `create_all` can't do that. Batch processing (spec 002) is when users start keeping a database, so upgrades must keep the data. Evidence: spec 002 design §7 |
| C3 | 2026-12-03 | 5, Tech baseline | Rule 5: areas carry their boundary dataset's own code, not "GADM, Census of India". Added Shapely, pycountry and user-loaded boundary files | No openly licensed boundary file with labelled Census 2011 or LGD district codes could be verified: GADM's `CC_2` is `NA` for Assam, geoBoundaries has only its `shapeID`. A crosswalk is parked. Point-in-polygon and distance need a geometry library; GADM forbids redistribution. Evidence: spec 004 design §2 |
| C4 | 2026-12-05 | 9, Tech baseline | Rule 9 covers news sites (robots.txt, 2 s or Crawl-delay per site), GDELT (5 s) and ReliefWeb (approved app name). Added feedparser, trafilatura and py3langid | Spec 006 downloads pages from many sites. Google News's robots.txt forbids its feeds, so it is not used. GDELT answers 429 to faster requests; ReliefWeb's v2 API refuses an unapproved app name (403). Python's robots.txt reader sends its own User-Agent, which firewalls refuse, so robots.txt is read with ours. Evidence: spec 006 design §2 |
| C5 | 2026-12-06 | 12, Tech baseline | Rule 12: data in SQLite or PostgreSQL + PostGIS, the same code on both, PostgreSQL-only SQL only in `spatial.py` and migrations, the test suite run on both. Added psycopg 3 | Spec 007 moves the data to PostGIS for live QGIS layers and spatial SQL, and keeps SQLite so the tool and its tests need no server. PostgreSQL enforces lengths and types SQLite ignored, so only running every test on both shows code that works on one. Evidence: spec 007 design §2, §9 |
| C6 | 2026-12-06 | 9, Tech baseline | Rule 9 covers map tiles (OpenStreetMap's tile policy). Added Streamlit and Folium for the web dashboard, and Markdown summaries | Spec 008 gives people without QGIS a map in the browser and a written summary. OpenStreetMap's tile policy allows browsers to view its tiles with the credit shown, but no bulk downloading, and may block heavy use without notice. Streamlit by default sends usage statistics, listens on every network interface and asks for an email address; the dashboard turns all three off. Evidence: spec 008 design §2, §7 |
