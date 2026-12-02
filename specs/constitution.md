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
   classification keys. Administrative areas map to official codes (GADM, Census of
   India) as soon as spec 004 adds them. Our own labels may be finer, but they always
   carry the standard code too.

## Engineering principles

6. **Reproducible extractions.** The LLM model is pinned in config, and moving aliases
   such as `*-latest` are refused. Every report records the exact model that produced it
   and the prompt version, so numbers can be compared across runs.

7. **Never pay twice.** An article that has already been processed is not sent to the LLM
   again with the same model and prompt version.

8. **Prompt and schema changes are measured.** Once the accuracy harness exists (spec 003),
   no change to the prompt, the extraction schema or the model is merged without re-running it
   and recording the before and after scores.

9. **Be a good citizen of free services.** Follow each service's usage policy: Nominatim
   allows at most 1 request per second and requires an identifying User-Agent.

10. **External services sit behind interfaces.** The LLM, geocoder, news fetchers and
    notifiers are injected. Tests use fakes, so the normal test suite runs offline, with no
    API key, for free. Real-service tests are marked `live` and are opt-in.

11. **All-or-nothing writes.** Processing one article either saves everything it produced or
    saves nothing, so a failed run can simply be repeated.

12. **Dialect-neutral database code.** Until the PostGIS spec, data lives in SQLite through
    SQLAlchemy. Code must not depend on SQLite-only SQL, so moving to PostgreSQL is a
    configuration change plus geometry columns.

13. **Specs first, tests name their criteria.** No feature code without a spec. Every
    acceptance criterion has a test whose docstring contains its ID.

## Tech baseline

| Concern | Choice |
|---|---|
| Language | Python ≥ 3.12, `src/` layout, packaged with `uv` (`uv.lock` committed) |
| LLM | Gemini through `langchain-google-genai`, structured output (Pydantic) |
| Geocoding | OpenStreetMap Nominatim (free tier) |
| Database | SQLite through SQLAlchemy 2 ORM; PostgreSQL + PostGIS in a later spec |
| Map output | GeoJSON (EPSG:4326) for QGIS |
| Tests | `pytest`; lint with `ruff` |
| Secrets | `.env` in the project folder (git-ignored); `.env.example` is committed |
