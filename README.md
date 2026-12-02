# Disaster tracker

News articles → disaster events → a traceable database → a QGIS map.

Paste or pipe in a news article. Gemini pulls out every disaster event in it, OpenStreetMap
finds coordinates, and everything is saved with a link to the article it came from. A
GeoJSON layer is rebuilt for QGIS after every run.

Built spec by spec: see [specs/README.md](specs/README.md) for the process,
[specs/roadmap.md](specs/roadmap.md) for what's done and what's next, and
[specs/constitution.md](specs/constitution.md) for the rules every change follows.

## Setup

```bash
uv sync                     # creates .venv with everything pinned in uv.lock
cp .env.example .env        # then put your Gemini key in .env as GOOGLE_API_KEY=...
```

## Use

```bash
uv run dtrack ingest article.txt --url https://example.org/story --outlet "The Daily" --published 2025-07-04
pbpaste | uv run dtrack ingest            # or pipe text in (macOS clipboard)
uv run dtrack ingest                      # or paste, then press Enter and Control+D
uv run dtrack export                      # rebuild the map layer only (no LLM, no key needed)
```

Data goes to `data/` (the `disaster_tracker.db` database and the `disaster_events.geojson`
layer). Change the location in `.env`. Pasting the same article twice costs nothing: it's
recognised by its text and skipped.

**Always check the `matched` line** in the output. The map lookup can pick a different
place with the same name.

## The data

| Table | One row per | Key columns |
|---|---|---|
| `articles` | piece of text received | full `text`, `url`, `fingerprint` (skips duplicates) |
| `reports` | event *as one article describes it* | its own place names and numbers, `article_id`, `llm_model`, `prompt_version`, `geocode_status` |
| `events` | real-world disaster | headline figures, `hazard_code`, `location_id` (one per report for now; spec 005 merges them) |
| `locations` | OpenStreetMap object | `lat`, `lon`, `osm_type` + `osm_id`, `display_name` |
| `hazard_types` | hazard | our code → GLIDE code and EM-DAT classification key |

A missing number is stored as empty (`NULL`), never `0`: "no deaths reported" is not "zero deaths".

## Opening it in QGIS

1. Drag `data/disaster_events.geojson` onto the map (or Layer › Add Layer › Add Vector Layer).
2. Add a basemap: Browser panel › XYZ Tiles › OpenStreetMap.
3. Layer Properties › Symbology › *Categorized* on `event_type` for a colour per hazard, or
   *Graduated* on `displaced` with size for bigger circles where more people are affected.
4. Filter out rough points with `"precision" != 'region'`.
5. After a new run: right-click the layer › Refresh.

Every feature carries `source_url` and `article_id`, so you can open the article behind any
dot. The full text is in the `articles` table.

## Development

```bash
uv run pytest               # offline: no network, no API key, runs in seconds
uv run pytest -m live       # real Gemini + Nominatim on the Assam sample (needs your key)
uv run ruff check .
```

`legacy/10.Disaster_news_to_database.py` is the original single script, kept for reference.
