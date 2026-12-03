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
| 004 | Location quality | Gazetteer of official boundaries (GADM, Census of India district codes). District matched by code, not spelling. Point-in-boundary check with flags. Roads and rivers stored as lines or areas. | 3 | 002 | Planned |
| 005 | Merge duplicate reports into events | Reports with the same hazard family, a nearby location (≤ 10 km or same district) and dates a few days apart become one event. A timeline of every reported figure with its date; the event shows the latest and the highest. | 2 | 001, 004 | Planned |
| 006 | Automatic ingestion | RSS, Google News, GDELT and ReliefWeb fetchers. Article text extraction. URL check before fetching. Language detection; local-language articles (Hindi, Bengali, Hebrew…) extracted directly. Runs on a schedule. | 1 | 002, 003, 005 | Planned |
| 007 | PostgreSQL + PostGIS | Same data model on PostGIS, geometry columns, QGIS live connection (no more GeoJSON refresh), spatial queries ("events within 50 km of this river"), data migration from SQLite. | 5 | 001–005 | Planned |
| 008 | Dashboard & summaries | Web map for people who don't use QGIS (Streamlit + Folium). Daily and weekly summary reports from the database. | 7 | 005 | Planned |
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
- **007 after the model settles**: moving the database once is cheaper than migrating
  PostGIS through five rounds of schema changes.

## Ideas parked for later specs

- Extend the LLM hazard list (cold wave for Delhi, glacial lake outburst flood, riverine vs
  coastal flood, mudslide, avalanche). Waits for spec 003 so the change can be measured.
- *(from 002)* Retry `not_found` geocodes once spec 004's gazetteer can find what Nominatim
  couldn't. `dtrack regeocode` only retries errors today.
- *(from 001 verification → 004)* Set geocode precision from the **matched OSM object**, not the
  query. "Dhemaji" matched the district boundary but was labelled `local`.
- *(from 001 verification → 004)* Spelling differences between the news and OSM ("Morigaon" in
  the news, "Marigaon" on OSM) are what official district codes are meant to fix.

- *(from 003)* A private gold set of real articles (`data/gold/`, same format) before any more
  prompt tuning. The 13 synthetic articles were enough to fix the false zeros, but the prompt
  drafts showed that small wording changes move other fields. Re-check the model choice on it.
- *(from 003)* `gemini-3.1-flash-lite` takes the "ALSO READ: Earthquake … off Japan's coast"
  headline as a past event (not exported, its 0 flagged). Fix and measure with the real gold set.
- *(from 003 → 004)* Add location checks to confidence (a point outside its district's boundary).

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
