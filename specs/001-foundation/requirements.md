# Spec 001: Foundation and traceable data model

**Status:** Done (2026-12-03) · **Depends on:** nothing · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

`10.Disaster_news_to_database.py` works: paste an article, Gemini pulls out every disaster
event, Nominatim finds coordinates, rows go into SQLite, and a GeoJSON file appears for
QGIS. But:

- The article text and URL are thrown away, so no number can be traced back to its source.
- Pasting the same article twice pays for the LLM twice and puts two dots on the map.
- The one `events` table mixes "what an article said" with "what happened". Merging
  duplicate reports (spec 005) needs those kept apart.
- Hazard types are a home-made list, so the data can't be combined with EM-DAT or GLIDE.
- Nothing records which model produced a number, so a silent model update can't be detected.
- It is one script with no tests, so later specs have nothing safe to build on.

## Goal

Keep the script's behaviour, but every number is traceable to its article, an article is
never processed twice, hazard types carry standard codes, and the code is a tested package
that later specs can extend.

## User stories

- As an **analyst**, I can open any dot on the map and see which article (URL and saved
  text) its numbers came from.
- As a **user on a budget**, I can paste the same article again by mistake without paying
  for a second LLM call or getting a duplicate dot.
- As a **researcher**, I can join my events to EM-DAT or GLIDE-coded datasets by hazard code.
- As a **QGIS user**, my existing layer styles (categorised on `event_type`, graduated on
  `displaced`) keep working after the upgrade.
- As the **developer of later specs**, I can change the pipeline with tests that run in
  seconds, offline, without an API key.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Retries, geocode cache, extraction cache keyed by model and prompt, LLM logging, batching | 002 |
| Accuracy measurement, sanity checks, confidence, review queue | 003 |
| Boundary datasets, point-in-district checks, roads and rivers as lines | 004 |
| Merging reports from different articles into one event | 005 |
| Fetching articles automatically, translation | 006 |
| PostgreSQL / PostGIS | 007 |
| Any change to the LLM prompt or extraction schema | after 003 (constitution rule 8) |

## Requirements and acceptance criteria

### R1: Command-line tool

- **S001-1.1** WHEN the user runs `dtrack ingest FILE`, or pipes text into `dtrack ingest`,
  THE SYSTEM SHALL extract the events, geocode them, store them, re-export the GeoJSON, and
  print one block per event: hazard, where, date, figures, coordinates, the query that
  matched, and the summary. This is the same information the script printed.
- **S001-1.2** WHEN the user runs `dtrack export`, THE SYSTEM SHALL rebuild the GeoJSON from
  the database without calling the LLM or the geocoder, and without needing an API key.
- **S001-1.3** IF the input text is empty or only whitespace, THEN THE SYSTEM SHALL exit with
  a non-zero status and an error message, and call no external service.

### R2: Configuration and pinned model

- **S001-2.1** THE SYSTEM SHALL read its settings (API key, model name, database URL,
  GeoJSON path, Nominatim User-Agent) from environment variables or from a `.env` file in the
  project folder. Every setting except the API key has a default.
- **S001-2.2** IF the configured model name is a moving alias (it contains `latest`), THEN
  THE SYSTEM SHALL refuse to start and explain that the model must be pinned.
- **S001-2.3** WHEN a report is saved, THE SYSTEM SHALL record on it the model name the API
  says served the request (or the configured name, if the API doesn't say) and the prompt
  version.
- **S001-2.4** IF the API key is missing when the LLM is needed, THEN THE SYSTEM SHALL exit
  with a non-zero status and a message naming `GOOGLE_API_KEY` and `.env`, with no traceback.
- **S001-2.5** IF the system prompt or the extraction schema sent to the LLM changes and the
  prompt version is not bumped, THEN the test suite SHALL fail. A recorded prompt version
  must always mean one exact prompt.

### R3: Articles: keep the source, never process twice

- **S001-3.1** WHEN an article is ingested, THE SYSTEM SHALL store its full text exactly as
  given, plus its URL, title, outlet name and publication date when they are supplied.
- **S001-3.2** THE SYSTEM SHALL give every article a content fingerprint: the SHA-256 of its
  text after Unicode NFKC normalisation, case-folding and collapsing all whitespace. Two texts
  that differ only in case or spacing get the same fingerprint.
- **S001-3.3** IF an article's fingerprint matches an article already stored, THEN THE SYSTEM
  SHALL call neither the LLM nor the geocoder, store nothing, and report the ID of the stored
  article it duplicates.
- **S001-3.4** WHEN an article has a URL, THE SYSTEM SHALL also store a normalised URL: lower-case
  scheme and host, no fragment, no tracking parameters (`utm_*`, `fbclid`, `gclid`, `mc_cid`,
  `mc_eid`), remaining parameters sorted, and no trailing slash on the path.
- **S001-3.5** WHEN the LLM finds no disaster events in an article, THE SYSTEM SHALL still
  store the article with zero reports, so it is never sent to the LLM again.

### R4: Data model

- **S001-4.1** *(superseded by S002-8.4)* THE SYSTEM SHALL keep its data in four tables (`articles`, `reports`, `events`,
  `locations`) plus a `hazard_types` lookup table.
- **S001-4.2** WHEN a report is saved, THE SYSTEM SHALL link it to exactly one article and
  one event. The figures (deaths, displaced, shelters damaged) are stored on the report, as the
  article stated them.
- **S001-4.3** *(superseded by S005-1.1)* WHEN a report is saved, THE SYSTEM SHALL create a new event for it, copying the
  report's hazard, date, figures, current-event flag, summary and location. (Spec 005 will
  replace this one-to-one rule with merging.)
- **S001-4.4** WHEN two reports geocode to the same OpenStreetMap object (same `osm_type` and
  `osm_id`), THE SYSTEM SHALL link both to the same `locations` row.
- **S001-4.5** THE SYSTEM SHALL keep a figure the article doesn't state as `NULL` in the
  database and `null` in the GeoJSON, never `0`.
- **S001-4.6** IF the LLM call or any database write fails while processing an article, THEN
  THE SYSTEM SHALL store nothing for that article, so the same article can be submitted again.

### R5: Standard hazard codes

- **S001-5.1** THE SYSTEM SHALL map every hazard type the LLM can return to a GLIDE hazard code
  and an EM-DAT classification key, following the table in design.md. `other` maps to GLIDE `OT`
  and no EM-DAT key.
- **S001-5.2** THE SYSTEM SHALL store the mapping in the `hazard_types` table, and the GeoJSON
  SHALL include `glide_code`, `emdat_key` and `emdat_subgroup` for every feature.
- **S001-5.3** IF a hazard type is added to the extraction schema without a mapping, THEN the
  test suite SHALL fail.

### R6: Geocoding (same behaviour as the script, now testable)

- **S001-6.1** THE SYSTEM SHALL try geocoding queries in this order: place, each search name,
  landmark, district, state. It SHALL skip any query already tried and never search for the
  country on its own.
- **S001-6.2** THE SYSTEM SHALL ignore street and road results (OSM class `highway`) unless the
  query is the event's landmark.
- **S001-6.3** WHEN the event has a country code, THE SYSTEM SHALL restrict searches to that
  country.
- **S001-6.4** THE SYSTEM SHALL leave at least 1 second between requests to Nominatim and send
  an identifying User-Agent on each one.
- **S001-6.5** WHEN geocoding finishes, THE SYSTEM SHALL record one status on the report:
  `matched`, `not_found` or `error`. A geocoding error SHALL NOT stop the article from being saved.
- **S001-6.6** WHEN a match is found, THE SYSTEM SHALL store its latitude, longitude, precision
  (`local`, `landmark`, `district` or `region`), the query that matched, the OSM class and type,
  the OSM object type and ID, and Nominatim's display name.

### R7: GeoJSON export for QGIS

- **S001-7.1** *(superseded by S003-6.5)* THE SYSTEM SHALL export one Point feature per event that is current and has
  coordinates. Coordinates SHALL be in `[longitude, latitude]` order (EPSG:4326).
- **S001-7.2** THE SYSTEM SHALL keep every property name the old export used: `id`, `event_type`,
  `landmark`, `place`, `district`, `state`, `country`, `country_code`, `date`, `deaths`,
  `displaced`, `shelters_damaged`, `is_current_event`, `summary`, `geocoded_from`, `precision`.
  `id` is now the event's ID. It SHALL add `glide_code`, `emdat_key`, `emdat_subgroup`,
  `source_url`, `article_id` and `report_count`.
- **S001-7.3** THE SYSTEM SHALL write the GeoJSON atomically: write a temporary file, then rename
  it over the old one. QGIS never sees a half-written file.
- **S001-7.4** Events that are not current, or have no coordinates, SHALL stay in the database
  but not appear in the GeoJSON.

### R8: Safe to change

- **S001-8.1** THE test suite SHALL pass with no network access and no API key.
- **S001-8.2** THE test suite SHALL fail if any acceptance criterion in any spec has no test
  whose docstring contains its ID.
- **S001-8.3** WHEN run with `pytest -m live` and a valid API key, a live test SHALL send the
  Assam sample article through real Gemini and Nominatim and check that 3 events come back
  (2 floods, 1 landslide), that Morigaon's deaths are `None`, and that every event got
  coordinates. *(Run by the user. It needs a key, so it can't run in the offline suite.)*
