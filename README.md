# Disaster tracker

News articles → disaster events → a traceable database → a QGIS map, a web dashboard and daily summaries.

Paste or pipe in a news article, or let `dtrack fetch` collect them from news feeds, GDELT and
ReliefWeb, on a schedule. Gemini pulls out every disaster event in it, in English, Hindi, Bengali,
Assamese, Hebrew and other languages, OpenStreetMap finds coordinates, and everything is saved with
a link to the article it came from. A GeoJSON layer is rebuilt for QGIS after every run, a web dashboard
shows the same map to people without QGIS, and `dtrack summary` writes what happened yesterday or this
week. The data lives in a SQLite file, or in PostgreSQL with PostGIS, where QGIS reads it live.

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
uv run dtrack batch articles/ more.jsonl  # many articles: .txt files, .jsonl files, folders
uv run dtrack fetch                       # new articles from the sources in sources.toml (see below)
uv run dtrack sources                     # each source's last listing and its items
uv run dtrack schedule --every 60 --install   # fetch every hour (macOS; prints a crontab line elsewhere)
uv run dtrack regeocode                   # try again the places whose lookup failed with an error
uv run dtrack gazetteer load gadm41_IND_2.json.zip   # official district boundaries (see below)
uv run dtrack locate                      # give stored reports their district codes and location checks
uv run dtrack events                      # events that several articles reported, latest and highest figures
uv run dtrack events show 4               # one event's timeline: every report's figures, date and article
uv run dtrack events near --landmark Brahmaputra --km 50   # or --point 26.14,91.74, or --event 4
uv run dtrack merge                       # merge stored reports into events again (after an upgrade or a setting change)
uv run dtrack review                      # list the reports flagged for a person to check
uv run dtrack summary day                 # yesterday's events in Markdown, each figure with its article
uv run dtrack summary week 2026-12-06     # the seven days ending on a date
uv run dtrack dashboard                   # the map, filters and timelines in a browser: http://localhost:8501
uv run dtrack review --accept 4 --reject 7
uv run dtrack eval                        # score the model and prompt against the gold set
uv run dtrack reextract --dry-run         # what a new model or prompt would re-extract
uv run dtrack export                      # rebuild the map layer only (no LLM, no key needed)
uv run dtrack copy-db --from sqlite:///data/disaster_tracker.db   # move your data into PostgreSQL (see below)
```

Data goes to `data/` (the `disaster_tracker.db` database, the `disaster_events.geojson` points
and the `disaster_landmarks.geojson` lines). Change the location in `.env`. Pasting the same article twice costs nothing: it's
recognised by its text and skipped.

### Many articles at once

`dtrack batch` takes `.txt` files (one article each), folders (their `.txt` and `.jsonl`
files, by name) and JSON Lines files with one article per line:

```json
{"text": "Floods in Dhemaji ...", "url": "https://...", "title": "...", "outlet": "...", "published": "2025-07-04"}
```

Only `text` is required, and a misspelled field is refused rather than ignored. A bad article
is reported with its file and line, and the batch carries on. After 3 failures in a row
(`--stop-after N`) it stops, which usually means the daily Gemini quota is spent. Run the
same command again later: finished articles are skipped, and answers Gemini already gave are
reused, so nothing is paid twice. The same holds after Control+C.

### Collecting articles automatically

```bash
cp sources.example.toml sources.toml      # then edit: news feeds, GDELT searches, ReliefWeb
uv run dtrack fetch                       # list every source, download new pages, ingest disaster news
uv run dtrack fetch --source "BBC Hindi" --max-articles 10
```

`sources.toml` lists three kinds of source:

- `[[rss]]`: any RSS or Atom feed (`name`, `url`). The example has Indian, Bangladeshi and Israeli
  outlets in English, Hindi, Bengali, Assamese and Hebrew.
- `[[gdelt]]`: a [GDELT](https://www.gdeltproject.org/) search (`query`, `timespan`, `max_records`).
  GDELT searches an English translation of every article, so write the query in English and pick the
  language or country with `sourcelang:hindi` or `sourcecountry:IN`. It is often busy: a failed
  listing is retried at the next run.
- `[[reliefweb]]`: [ReliefWeb](https://reliefweb.int/) reports, by `countries` (ISO alpha-3) and `query`.
  ReliefWeb's API needs an app name it has approved: request one at
  <https://apidoc.reliefweb.int/#appname> and put it in `.env` as `DT_RELIEFWEB_APPNAME`. Until then
  ReliefWeb sources are skipped.

Google News is not supported: its `robots.txt` forbids reading its feeds.

Each page is recorded once, by its URL, and processed once:

| status | meaning |
|---|---|
| `pending` | listed, not processed yet (the `--max-articles` limit, default 30, was reached) |
| `known_url` | an article with this URL is already stored |
| `blocked` | the site's `robots.txt` forbids it, or the site refused us |
| `not_article` | a PDF, an image, a page over 5 MB or gone (404) |
| `no_text` | under 400 characters of main text (a video page, a paywall) |
| `irrelevant` | no hazard word: never sent to Gemini |
| `ingested`, `duplicate` | saved, or the same text was already stored |
| `failed`, `gave_up` | an error; tried again at the next run, given up after 3 |

The fetcher reads each site's `robots.txt`, waits 2 s between two pages of a site (or the site's
`Crawl-delay`), and names itself with `DT_FETCH_USER_AGENT` (default: `DT_NOMINATIM_USER_AGENT`).
Links to other stories inside a page ("Also Read: …", "यह भी पढ़ें:", "আরও পড়ুন:") are taken out of its
text first, so another story's headline never becomes an event; `dtrack sources` shows what was taken
out. Only articles with a hazard word reach Gemini: flood, बाढ़, বন্যা, বানপানী, שיטפון and 10 to 36 words
per language in all. Other languages need words of their own under `[keywords]` in `sources.toml`; `dtrack
fetch` says when it skipped articles in a language that has none.

**Other languages.** Articles go to Gemini as they are, without translation. Gemini gives place names
in Latin script, as OpenStreetMap has them, and the summary in English. The figure check reads
Devanagari and Bengali digits and Hindi, Bengali, Assamese and Hebrew number words (`1.5 लाख`,
`আট হাজার`, `שלושה`), and `dtrack review` shows the sentences that state a report's figures.
Each article's language is stored in `articles.language`.

**On a schedule.** `dtrack schedule --every 60` prints the job that runs `dtrack fetch` every hour
in this folder; `--install` installs it as a launchd agent on macOS (it first runs an hour later),
`--remove` removes it, and `dtrack schedule` alone says whether it is installed. On Linux it prints
the line to add with `crontab -e`. The output goes to `data/fetch.log`. Only one fetch runs at a time:
a second one exits at once, changing nothing. Make the interval at least 15 minutes; with the
free Gemini tier, `--max-articles` keeps a day's runs within the daily quota.

**Dates.** A news page rarely writes its own date in the text: it says "today", "last night" or "on
Friday". So Gemini gets the article's publication date on a line before the text (`Published: Friday,
2026-12-04`), and dates those words from it. `dtrack fetch` takes the date from the feed (in the
publisher's own time zone) or the page; for `ingest` and `batch`, give it with `--published` or
`published`. Without one, Gemini gets the text alone and may guess a year, and the date check below
catches the guesses it can.

### Failures, retries and warnings

- Rate limits, server errors and timeouts are retried: Gemini up to 4 attempts (waiting 2, 4,
  8 s), Nominatim up to 3. A wait the server asks for is respected, up to 60 s.
- Every request to Gemini is logged in `llm_calls`: the text sent, the raw reply, the model
  that answered, tokens and timing.
- You get a `warning:` when the model that answered is not the one in `DT_LLM_MODEL`, or is
  not the one that answered last time. Google sometimes answers one model name with another.
- Nominatim answers are kept in `geocode_cache` for 90 days (`DT_GEOCODE_CACHE_DAYS`), so the
  same place is looked up once.

**Always check the `matched` line** in the output. The map lookup can pick a different
place with the same name.

### Checks, confidence and the review queue

Every figure is checked when it is saved. A check never changes or drops a value; it adds a
flag for a person to look at:

| Check | Flags | Confidence |
|---|---|---|
| number not in the text | a figure that appears nowhere in the article, in digits or words ("1.2 lakh", "eleven") | low |
| date | a date that can't be read, or is after the article's date | low |
| old date | an event marked current but dated more than 30 days before the article (a guessed year?) | low |
| link line | an event named only on an "Also Read: …" line, a link to another story (text you gave keeps its links) | low |
| zero | a figure of 0: "no deaths reported" means not reported (empty), not zero | medium |
| total of others | a figure equal to the sum of other events' figures in the same article | medium |
| large figure | ≥ 100 deaths, ≥ 100,000 displaced or ≥ 10,000 shelters | (needs review) |

With district boundaries loaded (next section), the place is checked too:

| Check | Flags | Confidence |
|---|---|---|
| outside district | the point is more than 2 km outside the district the article names | low |
| outside state | the point is more than 2 km outside the state the article names | low |
| district / state unknown | a name the boundary file doesn't have (often a district newer than the file) | (information only) |

Each report gets a `confidence` (high, medium or low: the most serious flag decides). Reports
that aren't high, or have a large figure, go to the review queue. `dtrack review` lists them
with the sentences that name the place. `--accept` keeps a report on the map, and `--reject`
takes it off the map but keeps it in the database.

### District boundaries and codes

Load the official district and state boundaries of the countries you track. Every point then
gets the code and name of the district and state it falls in, the checks above, and a fallback:
when OpenStreetMap can't find a place but the article names its district, the event is put inside
that district. Two sources work; download one (they are not included, for licence reasons):

| Source | Download | Licence | Notes |
|---|---|---|---|
| [GADM 4.1](https://gadm.org) | `https://geodata.ucdavis.edu/gadm/gadm4.1/json/gadm41_IND_2.json.zip` (districts) and `…_IND_1.json.zip` (states) | non-commercial use; no redistribution | every country; other spellings of names; India's districts predate 2016 splits (no Majuli) |
| [geoBoundaries](https://www.geoboundaries.org) | the `simplifiedGeometryGeoJSON` link at `https://www.geoboundaries.org/api/current/gbOpen/IND/ADM2/` (and `ADM1`) | per country (India: ODbL; Israel: CC0) | India's 2021 districts; load ADM1 too, or a repeated district name (Bilaspur) can't be told apart |

```bash
uv run dtrack gazetteer load ~/Downloads/gadm41_IND_2.json.zip
uv run dtrack gazetteer load ~/Downloads/gadm41_IND_1.json.zip
uv run dtrack gazetteer                   # what is loaded
uv run dtrack locate                      # bring reports already saved up to date
```

Each country uses one source, so codes never mix (`--replace` switches). Districts are matched
by name, tolerating spelling ("Marigaon" finds Morigaon, "Nowgong" finds Nagaon). The codes are
the file's own (GADM `IND.4.21_1`, with HASC `IN.AS.MA`); Census of India and LGD codes are not
in either file. `dtrack locate` asks Nominatim only for places not in its cache and never calls
Gemini. A reviewer's accept or reject is kept.

Precision now comes from what OpenStreetMap found, not from which name matched: a district
boundary is `district`, a town is `local`, a road or river is `landmark`. Roads and rivers matched
as landmarks also get their line, written to `disaster_landmarks.geojson`.

### One event, many reports

Ten outlets covering one flood are one event, not ten dots. A report joins an existing event when
another report of it:

- has the same kind of hazard (EM-DAT's disaster type: flood, flash flood and cloudburst are all floods;
  cyclone and storm are storms), in the same country;
- is dated at most 3 days apart (`DT_MERGE_DAYS`), both with a full date;
- is at most 10 km away (`DT_MERGE_KM`), or in the same district (needs the boundaries above).

Reports of one article are never merged: the LLM already lists one event per place. Reports with only
a month or no date, no point, or only a state-level point keep an event of their own, and so do
rejected reports and points outside their named district. A missed merge shows a second dot; a wrong
one would hide an event.

The event shows the **latest** figure (`deaths`, `displaced`, `shelters_damaged`) and the **highest**
(`deaths_max`, …): tolls are corrected down sometimes, and a later report may count one village only.
"Latest" goes by the article's publication date, so give it (`--published`, or `published` in a batch
file); without one, the event's own date is used. `dtrack events show ID` lists every report with its
figures, date, article and why it was merged.

A person can correct a merge, and automatic merging leaves the reports involved where they are:

```bash
uv run dtrack events split 27             # take report 27 out of its event
uv run dtrack events join 19 27           # put report 27 into event 19
```

After upgrading from an earlier version, or after changing `DT_MERGE_KM` or `DT_MERGE_DAYS`, run
`dtrack merge` once. `dtrack locate` and `dtrack regeocode` merge again by themselves.

## Dashboard and summaries

`dtrack dashboard` starts a web page at <http://localhost:8501> (Control+C stops it):

- **Map**: the same events as the QGIS layer, on OpenStreetMap, coloured by kind of hazard. A hollow circle
  has a report waiting for review. Click one for its figures and links to its articles; the roads and rivers
  layer can be turned off. Filters on the left: hazard, state, district, confidence, dates.
- **Events**: the filtered events as a table; choose one to see every report's figures, date and article.
- **Summary**: a day's or a week's summary, as below, to read or download.

It reads the database each time the page loads, so events a scheduled fetch saved show after a reload. It
changes nothing: reviewing, splitting and joining stay on the command line. It listens on this computer only.
`--host 0.0.0.0` shares it on your network, but there is no login, so anyone who can reach it reads every
article. `--port N` picks another port. The map needs the internet (its tiles, and the Leaflet library from a
CDN). OpenStreetMap's tiles are for light use; for more viewers, set `DT_MAP_TILES` and
`DT_MAP_ATTRIBUTION` to another tile service (see `.env.example`).

`dtrack summary day [DATE]` and `dtrack summary week [DATE]` (DATE defaults to yesterday; a week is the
seven days ending on it) write Markdown you can paste into an email:

- every event with a report dated in the period, **new** or an **update**, most deaths first;
- each figure as the articles stated it up to the period's last day, with the article it comes from, so a
  week's summary doesn't change when later news arrives;
- totals by hazard and by state, saying how many events stated each figure: "6 (1 of 3 events)" means the
  other two didn't say, not that they had none;
- the reports waiting for review, the articles saved, and the sources whose listing failed.

A report is dated by its article's publication date, else by the event's own date, else by the day it was
saved. The summary is printed and saved as `data/summaries/day-DATE.md` (or `week-DATE.md`), or where
`--out FILE` says; `dtrack summary day > file.md` gives just the Markdown.

## Measuring accuracy

`dtrack eval` asks the model about every article in the gold set (`evaluation/gold`), 3 times
each by default, and compares the answers with the hand-written labels:

- **field accuracy**, and which fields and figures are wrong;
- **false zeros**: 0 where the article gives no number;
- **consistency**: whether the same article gets the same answer every run;
- **checks**: how many wrong figures were flagged, and how often each confidence level is right.
- **extra events**: events the labels don't have, with how many runs each was current and unflagged
  (it would be on the map with high confidence) and which checks flagged it.

Answers already in `llm_calls` are reused, so running it again, or with more runs, only pays
for what's missing. `--model` (repeatable) compares models. The score is written to
`evaluation/scores/`; `--compare` an earlier score file shows what changed and which fields
went from right to wrong or back.

**Changing the prompt, the schema or the default model:** run `dtrack eval --compare` the latest
score file and commit the new score file. The tests fail until there is a score for the current
prompt and default model (constitution rule 8). The [gold set README](evaluation/gold/README.md)
explains the format. Its articles are synthetic, because this repository is public; keep real
articles in a private gold set under `data/gold/` and pass `--gold data/gold`. Four of its 17
articles are in Hindi, Bengali, Assamese and Hebrew.

Every logged request also records the model's dated version from Google's model list
(`llm_calls.model_version`). You get a `warning:` when it changes, since the figures from the
two versions may not be comparable.

`dtrack reextract` brings stored articles up to the configured model and prompt. It replaces
their reports and events, reusing answers `dtrack eval` already got, and prints every figure
that changed. Use `--dry-run` first to see how many need a new request.

## The data

| Table | One row per | Key columns |
|---|---|---|
| `articles` | piece of text received | full `text`, `url`, `fingerprint` (skips duplicates) |
| `reports` | event *as one article describes it* | its own place names and numbers, `article_id`, `event_id`, `llm_model`, `prompt_version`, `geocode_status`, `admin_source` + `admin1_code` + `admin2_code`, `confidence`, `flags`, `review_status`, `merge_status` + `merge_note` (how it got its event) |
| `events` | real-world disaster, merged from its reports | latest figures and highest (`deaths_max`, …), `event_date` to `end_date`, `last_reported_on`, `hazard_code`, `location_id`, `confidence` (the lowest of its reports) |
| `locations` | OpenStreetMap object, or district placed from the boundaries | `lat`, `lon`, `osm_type` + `osm_id`, `display_name`, `place_rank`, `geometry` (a road's or river's line, WKB); `geocoder` + `admin_code` for a district point |
| `admin_areas` | district or state from a boundary file | `source`, `level` (1 state, 2 district), `code`, `name`, `parent_code`, `country_code`, `geometry` (WKB) |
| `hazard_types` | hazard | our code → GLIDE code and EM-DAT classification key |
| `llm_calls` | request sent to Gemini (retries included) | `input_text` (the message sent), `published_on` (the date sent with it), `raw_output`, `requested_model`, `served_model`, `model_version`, `status`, tokens; each report's `llm_call_id` points here |
| `geocode_cache` | question asked of Nominatim | the whole answer (`hits`) and when it was fetched |
| `feed_items` | page a source listed | `url`, `source`, `status` (see above), `detail` (why), `language`, `attempts`, `article_id` |
| `source_runs` | time a source was listed | `source`, `status` (ok, failed, skipped), `items`, `new_items`, `error` |
| `map_events`, `map_landmarks` | point, or line or area, on the map | the same columns as the GeoJSON layers' properties; rebuilt by every run |

A missing number is stored as empty (`NULL`), never `0`: "no deaths reported" is not "zero deaths".

To see exactly what Gemini returned for a report:

```sql
SELECT c.served_model, c.raw_output FROM reports r JOIN llm_calls c ON c.id = r.llm_call_id WHERE r.id = 3;
```

The database upgrades itself when a new version of the program needs new tables or columns
(Alembic migrations). A database made by an older version keeps all its rows.

## PostgreSQL and PostGIS (optional)

SQLite needs nothing installed. With PostgreSQL, QGIS reads the tables directly, so a scheduled
fetch shows on the map at the next refresh, and you can ask spatial questions in SQL.

1. Install [Postgres.app](https://postgresapp.com) (PostgreSQL with PostGIS), open it and click
   *Initialize*. In its settings, let it start at login if `dtrack schedule` runs fetches.
2. Make a database: `/Applications/Postgres.app/Contents/Versions/latest/bin/createdb disaster_tracker`
3. In `.env`: `DT_DATABASE_URL=postgresql://localhost/disaster_tracker`
   (add `user:password@` before `localhost` if your server needs them; passwords are never printed).
4. Move what you have: `uv run dtrack copy-db --from sqlite:///data/disaster_tracker.db`. Every row is
   copied with its ID, read back and compared before anything is committed; the SQLite file is kept.

Every command then works as before, on PostgreSQL. The first run enables PostGIS in the database.
The database itself keeps these geometry columns (SRID 4326, spatially indexed), computed from the
stored coordinates: `map_events.geom` and `map_landmarks.geom` (the two map layers),
`locations.geom` and `locations.landmark_geom` (every place found, and its road's or river's line),
and `admin_areas.geom` (the loaded district and state boundaries).

`dtrack events near` answers "what happened near here" on either database. The same question in SQL,
on PostGIS (QGIS: Database › DB Manager › SQL Window, or `psql`):

```sql
-- Events within 50 km of the roads, rivers and sites whose name contains 'Brahmaputra'
SELECT e.id, e.hazard_code, e.place, e.event_date, e.is_current,
       round((ST_Distance(l.geom::geography, r.geom::geography) / 1000)::numeric, 1) AS km
FROM events e
JOIN locations l ON l.id = e.location_id
CROSS JOIN (SELECT ST_Union(landmark_geom) AS geom FROM locations
            WHERE landmark_geom IS NOT NULL AND display_name ILIKE '%Brahmaputra%') AS r
WHERE ST_DWithin(l.geom::geography, r.geom::geography, 50 * 1000)
  AND EXISTS (SELECT 1 FROM reports p WHERE p.event_id = e.id AND p.review_status IS DISTINCT FROM 'rejected')
ORDER BY km, e.id;
```

PostGIS measures on the ellipsoid, `dtrack events near` in a flat projection around each event,
as the district checks do; the two agree within 1%.

## Opening it in QGIS

1. Drag `data/disaster_events.geojson` onto the map (or Layer › Add Layer › Add Vector Layer).
2. Add a basemap: Browser panel › XYZ Tiles › OpenStreetMap.
3. Layer Properties › Symbology › *Categorized* on `event_type` for a colour per hazard, or
   *Graduated* on `displaced` with size for bigger circles where more people are affected.
4. Filter out rough points with `"precision" != 'region'`, or unchecked ones with
   `"confidence" = 'high' OR "review_status" = 'accepted'`. Rejected reports are not exported.
   `report_count` says how many reports an event merges, `article_ids` which articles, and
   `last_reported` when it was last in the news.
5. After a new run: right-click the layer › Refresh.
6. Roads and rivers: add `data/disaster_landmarks.geojson` too. Same properties, drawn as lines.

With PostgreSQL, use the database instead of the files: Browser panel › PostgreSQL › New Connection
(host `localhost`, port `5432`, database `disaster_tracker`), then add `map_events` and
`map_landmarks` (and `admin_areas` for the boundaries). They have the same columns as the files, so
the same styles and filters work. A run's changes show at the next redraw, with nothing to reload;
Layer Properties › Rendering › *Refresh layer at interval* redraws on its own.
7. Districts: with boundaries loaded, `admin2_name` and `admin2_code` are on every point. To
   count events per district, load the boundary file you downloaded as a layer and join on
   `GID_2` (GADM) or `shapeID` (geoBoundaries) = `admin2_code`.

Every feature carries `source_url` and `article_id` (the article that first reported it) and
`article_ids` (all of them), so you can open the articles behind any dot. The full text is in the
`articles` table.

## Development

```bash
uv run pytest               # offline: no network, no API key, no real waiting, runs in seconds
uv run pytest -m live       # real Gemini, Nominatim, a news feed and GDELT (needs your key)
DT_TEST_POSTGRES=postgresql://localhost/postgres uv run pytest   # every test again, on PostgreSQL + PostGIS
uv run ruff check .
uv run dtrack eval --compare evaluation/scores/<latest>.json   # after a prompt, schema or model change
```

After changing `src/disaster_tracker/models.py`, add a migration, or the tests fail:

```bash
uv run alembic revision --autogenerate -m "spec NNN: what changed"
```

`legacy/10.Disaster_news_to_database.py` is the original single script, kept for reference.
