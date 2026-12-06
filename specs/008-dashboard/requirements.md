# Spec 008: Dashboard and summaries

**Status:** Done · **Depends on:** 005, 006, 007 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Everything the tool knows reaches people through QGIS: two GeoJSON layers, or the map tables in
PostgreSQL (spec 007). A district emergency officer or an NGO coordinator rarely has QGIS, and a
scheduled `dtrack fetch` (spec 006) now adds events every hour that nobody reads unless they open a
terminal. What they need is a map in a browser, and a short written account of what happened
yesterday or this week that they can paste into an email.

Both must keep the rules the map keeps: every figure traced to its article (rule 1), "not reported"
never shown as zero (rule 2), and rejected reports left out (S003-6.5). And both show text that came
from web pages and an LLM, so that text must stay text.

## Goal

`dtrack summary day` and `dtrack summary week` write a Markdown account of a period: its events, new
or updated, with figures as they stood at the period's end, each naming its article, totals by hazard
and state that never count a missing figure as zero, what waits for review, and how collection went.
`dtrack dashboard` starts a web page, on this computer only unless asked: the map layer's events on
OpenStreetMap, filters, an event's timeline of reports, and the same summaries. It reads the database
and changes nothing.

## User stories

- As a **district emergency officer** without QGIS, I open a page and see this week's floods in my
  state on a map, and click one to see who reported what, with links to the articles.
- As an **NGO coordinator**, I paste yesterday's summary into my morning email: what is new, what was
  updated, and where each number comes from.
- As the **person running the tool**, the summary tells me which reports wait for review and which
  sources failed, so I notice a dead feed.
- As **anyone reading a total**, I am told how many events stated a figure, so "6 deaths" is not read
  as "6 deaths in all 4 floods".

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Sending summaries by email, Slack or Telegram; making them on a schedule | spec 009 (alerts) |
| Reviewing, splitting or joining events from the dashboard | not planned: `dtrack review` and `dtrack events`; the dashboard is read-only |
| A login, or serving the dashboard on the internet | not planned: it listens on this computer; `--host` shares it on a trusted network |
| District boundaries drawn on the dashboard's map | parked: QGIS has them (`admin_areas`) |
| A map that works with no internet (tiles and Leaflet served locally) | parked |
| Charts of events over time | parked |
| Summaries in other languages than English, PDF or Word | not planned |

## Supersedes

None.

## Requirements and acceptance criteria

### R1: Summaries of a day or a week

- **S008-1.1** WHEN the user runs `dtrack summary day [DATE]`, THE SYSTEM SHALL summarise the reports
  dated that day, and WHEN the user runs `dtrack summary week [DATE]`, the reports dated in the seven days
  ending on DATE. DATE (YYYY-MM-DD) SHALL default to yesterday. A report's date is its reported date
  (S005-3.1): its article's publication date, else its own full date, else the day it was saved.
- **S008-1.2** The summary SHALL list each event that has a report dated in the period that a reviewer
  hasn't rejected, unless none of its reports dated up to the period's last day says the event is current
  (S003-6.5). An event whose every report was rejected SHALL NOT be listed (S003-6.5). An event with no
  point SHALL be listed and marked as not on the map.
- **S008-1.3** Each event SHALL be marked *new* if its earliest report (not rejected) is dated in the
  period, else *update*, and SHALL show its ID, hazard, place, dates, how many reports it has in the
  period and up to the period's end, its confidence, whether one of them waits for review, and the summary
  of its latest report. Events SHALL be listed by deaths, then displaced, highest first, then by ID.
- **S008-1.4** Each figure (deaths, displaced, shelters damaged) SHALL be the latest stated and the
  highest, taken from the reports dated up to the period's last day that a reviewer hasn't rejected, so
  that a report dated after the period doesn't change it. Each figure SHALL name the article it comes
  from: its outlet or URL, its date and its ID. A figure no report stated SHALL be shown as "not
  reported", never as 0.
- **S008-1.5** THE SYSTEM SHALL give totals by hazard and by state (the gazetteer's name, else the state
  the article gave): the number of events, new and updated, and for each figure the sum of the events'
  figures with the number of events that stated it. An event that stated no figure SHALL NOT count as 0
  in a sum, and a figure no event stated SHALL be "not reported".
- **S008-1.6** The summary SHALL list the reports dated in the period that wait for review (S003-6.2) and
  say how to review them; give the number of articles saved in the period (by the day they were saved,
  UTC); and name each source whose listing failed in the period (S006-2.6), with how many times and its
  last error.
- **S008-1.7** THE SYSTEM SHALL print the summary as Markdown, and write it to `summaries/day-DATE.md` or
  `summaries/week-DATE.md` in the data folder (DATE being the period's last day), replacing a file of the
  same name in one step, or to `--out FILE`. It SHALL only read the database: no LLM, no network, no key,
  nothing changed.
- **S008-1.8** IF DATE is not a date, or is after today, THEN THE SYSTEM SHALL exit with status 2. A
  period with no event SHALL give a summary that says so.

### R2: Starting the dashboard

- **S008-2.1** WHEN the user runs `dtrack dashboard`, THE SYSTEM SHALL start the web dashboard
  (Streamlit) on the configured database at `http://localhost:8501` (`--port N` for another port), print
  its address, and run until stopped with Control+C, then exit with status 0.
- **S008-2.2** The dashboard SHALL listen only on this computer unless `--host ADDRESS` is given, and then
  THE SYSTEM SHALL warn that anyone who can reach that address can read every article, since there is no
  login. It SHALL NOT send usage statistics (Streamlit sends them unless told not to) and SHALL NOT ask for
  an email address.
- **S008-2.3** IF the port is in use, or is not between 1 and 65535, THEN THE SYSTEM SHALL exit with
  status 2 and a message, and start nothing.
- **S008-2.4** The dashboard SHALL open the database read-only: no use of the page changes a row, and the
  database itself refuses a write made through the dashboard's connection, on SQLite and on PostgreSQL.

### R3: The map

- **S008-3.1** The dashboard's map SHALL show the events of the map layer and nothing else (S003-6.5,
  S005-6.4): one marker for each feature of `disaster_events.geojson`, at its point, and the lines
  and areas of `disaster_landmarks.geojson` as a layer that can be turned off. It SHALL read the database
  each time the page is loaded, so events a run saved show after a reload, with no export needed.
- **S008-3.2** Markers SHALL be coloured by hazard family (EM-DAT disaster type, as merging uses it), with
  a legend, and an event with a report waiting for review SHALL be drawn hollow.
- **S008-3.3** A marker's popup SHALL show the event's ID, hazard, place, dates, latest and highest
  figures ("not reported" when missing, never 0), confidence, review status, number of reports, and a link
  to each of its articles.
- **S008-3.4** The basemap SHALL be OpenStreetMap's standard tiles, credited "© OpenStreetMap
  contributors", unless `DT_MAP_TILES` gives another tile URL (http or https, with `{z}`, `{x}` and `{y}`);
  then `DT_MAP_ATTRIBUTION` SHALL be shown as its credit. IF `DT_MAP_TILES` is not such a URL, or
  `DT_MAP_ATTRIBUTION` is missing, THEN every command SHALL exit with status 2.

### R4: Filters, events and summaries on the dashboard

- **S008-4.1** The dashboard SHALL filter by hazard, state, district, confidence, and the dates an event was
  last reported between. The map, the counts and the events table SHALL show only events that pass every
  filter; a filter left empty passes every event.
- **S008-4.2** The counts SHALL give the number of filtered events and, for each figure, its sum and the
  number of events that stated it (as S008-1.5), and the number of current events that have no point and
  so are not on the map.
- **S008-4.3** WHEN the user chooses an event, THE SYSTEM SHALL show its timeline as `dtrack events show`
  does (S005-6.2): each report's reported date, figures, article (outlet and a link), how it joined the
  event, and its review status.
- **S008-4.4** The dashboard SHALL show the day or week summary for a chosen date, the same text as
  `dtrack summary` gives, and offer it as a Markdown file to download.
- **S008-4.5** An empty database, or filters no event passes, SHALL show a message, not an error.

### R5: Text shown as written

- **S008-5.1** In a summary, text from an article, a feed or the LLM (names, summaries, outlets, errors)
  SHALL appear as written. It SHALL NOT add a heading, a list item, a table cell, a link, an image,
  emphasis, math or HTML. Only an article's own http or https URL SHALL be a link.
- **S008-5.2** On the dashboard and its map, popups and tooltips included, such text SHALL appear as
  written and SHALL NOT add HTML, a script, an image or a link. Only an article's own http or https URL
  SHALL be a link.
