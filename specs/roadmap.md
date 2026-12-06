# Roadmap

The goal is a live, traceable record of disasters built from local news, including
local-language, district-level coverage of small events (local floods, landslides,
waterlogging). That is where ReliefWeb, GDACS and EM-DAT are thinnest.

## Build order

| # | Spec | What it delivers | From improvement list | Needs | Status |
|---|---|---|---|---|---|
| 001 | [Foundation & traceable data model](001-foundation/requirements.md) | Script becomes a tested package and CLI. Four tables (articles, reports, events, locations). Article text and URL kept. Duplicate articles skipped. GLIDE and EM-DAT hazard codes. Model pinned and recorded. | 1 (source text, fingerprint), 5 (tables, hazard codes), 6 (pin model) | — | **Done** |
| 002 | [Reliable & cheap external calls](002-reliable-calls/requirements.md) | Retries with increasing delays for Gemini and Nominatim. Geocode cache table. Extraction cache by article + model + prompt version. Every LLM input and output logged. Batch processing. Re-try of failed geocodes. **Model-change warning:** tell the user when the model that answers differs from the configured one, or from the previous run (constitution rule 6). | 3 (cache lookups), 6 (retry, log, batch, pin model) | 001 | **Done** |
| 003 | [Accuracy harness](003-accuracy-harness/requirements.md) | Hand-labelled gold set format and scorer (per-field accuracy). Sanity checks: number appears in text, date not in future, totals add up. Per-event confidence. Review queue for low-confidence or very large numbers. Baseline score recorded. Run-to-run consistency per model (same article, N runs), used to choose the model. Record each model's listed dated version (`models.get(name).version`, a free call) with every request: the reply names only the model, so a silent update behind the same name goes unseen (spec 002 design §11). Re-extract stored articles with a new model or prompt version, reusing the LLM log. **Known defect to fix and measure:** `gemini-3.1-flash-lite` gives deaths = 0 for "no deaths have been reported" (live test S001-8.3 fails on it until then). | 4 | 001, 002 | **Done** |
| 004 | [Location quality](004-location-quality/requirements.md) | Gazetteer of official boundaries (GADM or geoBoundaries, loaded by the user). Every point gets its district and state codes. District names matched by spelling variants, not exact text. Point-outside-district and outside-state checks lower confidence. Precision from the matched OSM object. Districts Nominatim can't find placed from the gazetteer. Roads and rivers stored as lines (a second map layer). `dtrack locate` updates stored reports. | 3 | 002 | **Done** |
| 005 | [Merge duplicate reports into events](005-merge-events/requirements.md) | Reports with the same hazard family, a nearby location (≤ 10 km or same district) and dates a few days apart become one event. A timeline of every reported figure with its date; the event shows the latest and the highest. `dtrack merge`; a person can split and join. | 2 | 001, 004 | **Done** |
| 006 | [Automatic ingestion](006-automatic-ingestion/requirements.md) | RSS, GDELT and ReliefWeb fetchers (Google News dropped: its robots.txt forbids its feeds). robots.txt and a delay per site. Article text extraction. URL check before fetching. Hazard-word filter before the LLM. Language detection; local-language articles (Hindi, Bengali, Assamese, Hebrew) extracted directly, names in Latin script. Figure checks read their digits and number words. Runs on a schedule (launchd, cron). | 1 | 002, 003, 005 | **Done** |
| 010 | [Event dates from the publication date](010-event-dates/requirements.md) | The publication date goes to the LLM on a line before the article, so "today" and "on Friday" are dated from it; stored answers keyed by it too. Feed dates in the publisher's time zone. A current event dated over 30 days before its article is flagged. Gold articles with no dateline, measured. Numbered 010 because 007–009 were already named; built before them. | 4 | 002, 003, 006 | **Done** |
| 011 | [Links to other stories](011-link-lines/requirements.md) | "Also Read: …" lines (English, Hindi, Bengali, Assamese, Hebrew markers) taken out of fetched pages before the hazard-word filter and the LLM, each removal noted. In text a person gives they stay, and an event named only on one is flagged low. Score files say which extra events would be mapped unflagged. Built right after 010 for the same reason. | 4 | 003, 006, 010 | **Done** |
| 007 | [PostgreSQL + PostGIS](007-postgis/requirements.md) | `DT_DATABASE_URL` moves everything to PostgreSQL with no other change; SQLite stays the default. On PostgreSQL, points, landmark lines and boundaries are PostGIS columns the database computes, and the two map layers are tables QGIS reads live. `dtrack copy-db` moves a database across, compared row by row before committing. `dtrack events near` (a point, an event or a river) on both databases; the README's PostGIS SQL agrees with it. The offline suite runs on both. | 5 | 001–006, 010, 011 | **Done** |
| 008 | [Dashboard & summaries](008-dashboard/requirements.md) | `dtrack summary day` and `week`: Markdown of a period's events, new or updated, figures as they stood at its end with their articles, totals that never count a missing figure as zero, what waits for review, failed sources. `dtrack dashboard`: Streamlit on this computer only, usage statistics off, read-only; the map layer's events on OpenStreetMap (Folium), filters, an event's timeline, the summaries. Text from articles and the LLM escaped everywhere. | 7 | 005, 006, 007 | **Done** |
| 009 | Alerts | Watch rules ("new flood with > 1,000 displaced in a district I watch") sent by email, Slack or Telegram. | 7 | 005, 006 | Planned |

### Why this order

- **001 first**: every later spec writes into the four-table model, so it has to exist first.
- **002 before anything at scale**: retries and caches stop failures and repeated API costs
  from growing with the number of articles.
- **003 before prompt changes and automatic fetching**: you need a baseline score before
  changing what the LLM is asked, and before trusting thousands of unread extractions
  (constitution rule 8).
- **004 before 005**: merging needs trustworthy coordinates and district codes. Merging
  on badly geocoded points would join unrelated events.
- **005 before 006**: without merging, automatic fetching turns one flood covered by ten
  outlets into ten dots.
- **010 right after 006**: spec 006's first real fetch dated most events in the wrong year, because the
  LLM never saw the publication date. Automatic fetching makes that the common case, so it came first.
- **011 right after 010**: the other wrong event spec 006's fetch put on the map, an "Also Read" link
  line, came back under prompt 010.2. A prompt can't hold it in place; code can.
- **007 after the model settles**: moving the database once is cheaper than migrating
  PostGIS through five rounds of schema changes.
- **008 after 007**: the dashboard reads the same map layer as QGIS, from either database.

## Ideas parked for later specs

- *(from 008)* Send the summaries (email, Slack, Telegram) and make them on a schedule: with spec 009's
  notifiers, which can send the same Markdown.
- *(from 008)* District boundaries on the dashboard's map, and events counted per district as a choropleth.
- *(from 008)* A dashboard map that works without the internet: Leaflet and its tiles served locally.
- *(from 008)* Charts of events and figures over time, per hazard and state.

- *(from 006 and 010)* **The same rain, two hazard types.** Two Hebrew stories of one storm's rain gave
  `flood` and `storm` reports for the same towns, so they don't merge (spec 005 merges within a hazard
  family). Their dates agree since spec 010 (its design §8). Either a clearer hazard description,
  measured, or merging `storm` with `flood` when the storm report is about rain. Needs the merge gold set.
- *(from 006)* Near-duplicate articles: wire copies of one story with a different first line are two
  articles and two LLM requests. Their reports merge into one event (spec 005), so the map is right; only
  the cost is doubled.
- *(from 006)* Check `irrelevant` pages again after the hazard word lists grow; they are never re-fetched now.
- *(from 006)* ReliefWeb's PDF attachments (situation reports): only the report's body is read.
- *(from 006)* Pages that need JavaScript or a login give `no_text`. Not planned: it would mean a browser
  or pretending to be one (constitution rule 9).
- *(from 006)* Google News: not planned while its robots.txt forbids its feeds.
- *(from 006)* Conflict news: a Hebrew story about 80 drones striking Nizhny Novgorod Oblast gave a
  `storm` report there. The hazard list has no conflict type, and the model picked a wrong hazard rather
  than `other`. Belongs with extending the hazard list (above), measured.
- *(from 006)* A private gold set of real local-language articles. The synthetic four showed that place
  names in Assamese script come and go with unrelated prompt wording (spec 006 design §9).

- Extend the LLM hazard list (cold wave for Delhi, glacial lake outburst flood, riverine vs
  coastal flood, mudslide, avalanche). Waits for spec 003 so the change can be measured.
- *(from 005)* A merge gold set: pairs of articles labelled "same event" or "different events", scored
  like the figures. Spec 005's verification used 5 synthetic follow-up articles by hand (tasks.md).
- *(from 005)* Merge reports dated only by month ("landslides near Joshimath in August"), or undated
  ones by their article's date. Needs the merge gold set first.
- *(from 005)* A limit on how long an event can last: daily reports of a monsoon flood chain into one
  event. Wait for real data from spec 006.
- *(from 005)* Distance to a river's or road's line instead of its point; undoing a person's split or join.
- *(from 005)* SQLite gives a new event the highest deleted event ID again, so an ID in an old note or
  QGIS selection can later name another event. PostgreSQL (spec 007) never reuses IDs, except once after
  `copy-db`: the sequence starts after the highest copied ID (spec 007 design §9).
- *(from 007)* A NUL character in an article's text: SQLite stores it, PostgreSQL text can't. The article
  fails on PostgreSQL (counted, never half-saved) and `copy-db` names it. Strip it on the way in if a real
  page ever has one.
- *(from 007)* A foreign key from `reports.llm_call_id` (spec 002 D6) and JSONB for flags (spec 003 D5),
  now that PostgreSQL is supported. Neither changes an answer; both need a migration on both databases.
- *(from 007)* Clip a river's line to the event's district before measuring (`events near --event`
  measures to the whole Brahmaputra).
- *(from 004)* Census of India 2011 / LGD district codes. Neither GADM nor geoBoundaries carries
  them (spec 004 design §2). Needs a crosswalk or a boundary file that has them.
- *(from 004)* Clip a river's line to the event's district. A Brahmaputra relation is the whole
  river; spec 004 keeps the point on the map and the whole line on the landmarks layer.
- *(from 004)* A location gold score: the district each gold event is in, scored like the figures.
  Spec 004's verification compared points with the gold districts by hand (tasks.md).
- *(from 004)* Districts below level 2 (tehsils, blocks) for local events.

- *(from 003)* A private gold set of real articles (`data/gold/`, same format) before any more
  prompt tuning. The 13 synthetic articles were enough to fix the false zeros, but the prompt
  drafts showed that small wording changes move other fields. Re-check the model choice on it.
- *(from 011)* Link lines that spec 011 doesn't catch: a link inside a paragraph, markers in languages
  beyond the five (or set in `sources.toml`), and, in text a person gives, a local-language article's
  link, whose place names the LLM writes in Latin script so the check can't find them.
- *(from 011)* Run the checks again on stored reports without a new answer (`dtrack recheck`): a new
  check reaches stored reports only through `dtrack reextract` after a prompt or model change.

## Who it's for

| Use case | Who | What they get |
|---|---|---|
| Disaster situation tracking | NDMA / SDMAs, district emergency centres, NGOs | A live map of what's happening today, built from local news that official reports miss |
| Filling gaps in disaster databases | Researchers; EM-DAT / DesInventar-style databases | Small and medium events that never reach the official databases |
| Checking climate risk models | Climate risk analysts, coursework | Compare where floods were actually reported with HEC-RAS or hazard maps. Do the hotspots match? |
| Insurance and parametric triggers | Insurers, reinsurers, microinsurance | An early signal of losses by district, and evidence for claims |
| Supply chain risk | Logistics and manufacturing | Alerts when a road, port or supplier's district is hit |
| Humanitarian response planning | UN OCHA, Red Cross, local NGOs | Where people are displaced and how many |
| Local government planning | Municipal corporations | Year-on-year flooding and waterlogging hotspots |
| Media and research | Journalists, think tanks | A searchable record, e.g. "landslides in Uttarakhand, 2015–2026" |
