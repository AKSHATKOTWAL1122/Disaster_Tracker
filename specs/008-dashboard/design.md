# Spec 008 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

```
src/disaster_tracker/
  summary.py      (new) Period, build_summary(), to_markdown(), figure_totals(), md()     R1, R5.1
  dashboard.py    (new) the map's data and filters, the Folium map and its popups, html(),
                  the Streamlit command and the launcher                                   R2, R3, R4.1, 4.2, R5.2
  ui/dashboard_app.py  (new) the Streamlit page: filters, counts, map, events, summary      R3, R4
  export.py       (changed) map_layers(): the two layers' features, for the dashboard        R3.1
  merge.py        (changed) date_range() and main_hazard() made public, for summaries        R1.3
  db.py           (changed) make_engine(read_only=True)                                       R2.4
  config.py       (changed) DT_MAP_TILES, DT_MAP_ATTRIBUTION                                  R3.4
  cli.py          (changed) dtrack summary, dtrack dashboard                                  R1, R2
```

New dependencies: `streamlit` 1.68 (Apache-2.0) and `folium` 1.0 (MIT, which draws with Leaflet). No
table changes, no migration, no prompt change.

The Streamlit page sits in a folder of its own, `ui/`. Streamlit puts the folder of the script it runs
first on `sys.path`; in the package folder that would make `config`, `web` or `schedule` importable as
top-level modules and able to hide a library's. `ui/` holds only the page.

## 2. What was checked (2026-12-06)

| What | Result | Decision |
|---|---|---|
| Size | Streamlit and Folium add about 300 MB to the environment (pyarrow 126 MB, pandas 54 MB, Streamlit 38 MB, numpy 24 MB, pydeck 23 MB); `.venv` was 224 MB | Main dependencies, imported only by `dtrack dashboard` and the page, so other commands start as fast as before (D1) |
| Streamlit's defaults | `browser.gatherUsageStats` is on: the browser sends usage statistics to Streamlit. `server.address` is unset: it listens on every network interface. `server.showEmailPrompt` asks for an email address on the first run | All three set on the command line (§5) |
| Streamlit when not headless | Opens a browser, prints an advertisement, and starts a thread that updates "agent skills" in a `.claude` or `.agents` folder it finds above the working folder (this project has one) | `server.headless true`; the address is printed instead |
| `streamlit.testing.v1.AppTest` | Runs the page in the test process with every socket blocked; the map's HTML is readable from the element (`proto.srcdoc`), and widgets can be set | The page is tested offline like the rest (rule 10) |
| `st.iframe` with an HTML string | "embedded as-is in an iframe that allows JavaScript execution and same-origin access to the Streamlit app. Never pass … LLM output" (its docstring) | Every text in the map is escaped by `dashboard.html()` (§6) |
| Folium's popups and tooltips | Inserted into a JavaScript template literal (`` $(`<div>…</div>`) ``) without HTML escaping. `escape_backticks` escapes `` ` `` and `\` but not `${`, so `${…}` in a place name would run as JavaScript | `html()` escapes HTML and turns `` ` ``, `$` and `\` into character references (§6) |
| Folium's page | Loads Leaflet, jQuery, Bootstrap and Font Awesome from cdn.jsdelivr.net, code.jquery.com and cdnjs.cloudflare.com | The browser needs the internet to draw the map; parked (out of scope) |
| OpenStreetMap's tile policy (operations.osmfoundation.org/policies/tiles) | Browsers may view tiles: attribution shown clearly on the map, a valid Referer, no bulk or pre-emptive downloading, no no-cache headers; "use exactly `https://tile.openstreetmap.org/{z}/{x}/{y}.png`". No volume is stated; heavy use may be blocked without notice | Folium's default is that URL and that credit. Heavier use sets `DT_MAP_TILES` (§7); constitution rule 9 (C6) |

## 3. Summaries (R1, `summary.py`)

**The period.** `Period(kind, first, last)`: a day, or the seven days ending on `last`. DATE defaults to
yesterday, the last whole day; a date after today is refused (a typo, or a summary of nothing).

**Which reports.** A report is *dated in the period* when its reported date (`merge.reported_on`, the
date the timeline already uses, S005-3.1) falls in it. Events are read with one query, narrowed by
`events.last_reported_on >= first` (or NULL, for events saved before spec 005 and not merged since):
`last_reported_on` is the latest reported date of the event's counted reports, so an event with a
counted report in the period always passes.

**Each event, as it stood at the period's end.** From its reports not rejected and dated up to `last`
(*known*), those dated in the period (*this period*):

| value | from |
|---|---|
| listed? | some report this period, and some known report current; never if every report is rejected |
| new or update | new when the earliest known report is dated in the period |
| figures | per figure the latest stated by a known report (reported date, then report ID, as `merge.refresh`) and the highest; the source is the article of the report that gave the latest |
| place, point | `merge.point_report(known)`, else the first known report, as `refresh` does; no point → "not on the map" |
| hazard, dates | `merge.main_hazard(known)`, `merge.date_range(known)` |
| confidence | the lowest of the known reports' |
| review | whether a known report is pending |
| summary text | the latest known report's |

So a summary of a past week stays the same when later reports arrive (S008-1.4). It changes only when a
report dated in or before it is added or reviewed, which is what a person would want to see.

**Order.** Deaths, then displaced, highest first, stated figures before "not reported"; then event ID.

**Totals** (`figure_totals`, shared with the dashboard): per group the events, new and updated, and per
figure `(sum of the stated figures, how many events stated one)`. Printed as "6 (1 of 3 events)", or "not
reported". A state group is the gazetteer's level-1 name of the point report's code (`export.AreaNames`),
else the state the article gave, followed by the country.

**Review and collection.** Pending reports dated in the period, with their event, hazard and place.
Articles saved: `articles.ingested_at` within the period's days in UTC. Failed listings: `source_runs`
with status `failed` and `listed_at` in those days, counted per source with the last error.

**Markdown** (`to_markdown`):

```
# Disaster summary: Saturday 5 December 2026        (week: "Weekly disaster summary: 29 November to 5 December 2026")
Made by dtrack on … UTC. Dates are reported dates: … Figures are as stated up to 5 December 2026; "not reported" is not zero.
## Overview          the counts, then a table by hazard and a table by state
## Events            ### 1. Flood in Dhemaji, Assam, India: new (event #4)
                     - dates, reports, confidence, review
                     - Deaths: **6** (highest 7), from The Assam Tribune, [article #12](<https://…>), 5 July 2025
                     - Summary: …
                     - Articles this period: …
## To review         report #7 (event #4, flood, Dhemaji, Assam): run `dtrack review`
## Collection        articles saved; failed listings
```

Written to `<data folder>/summaries/day-YYYY-MM-DD.md` or `week-YYYY-MM-DD.md` (the period's last day)
with `export.write_atomically`, or to `--out`. The text goes to standard output and the "written to" line
to standard error, so `dtrack summary day > file.md` gives a clean file.

## 4. The dashboard's data (R3.1, R4; `dashboard.py`)

`export.map_layers(session)` is the export's own read (`_layers`), made public: the point features and
the landmark features, with the properties `_properties()` gives the files. The dashboard reads it on every
run of the page, so its markers are the file's features by construction, and a run's new events show at
the next reload without an export (S008-3.1). It adds:

- the articles behind the events (`article_ids`), for the links: outlet and URL per ID;
- the number of current events with no point and a report not rejected (S008-4.2).

Filters (`Filters`, `filter_events`): hazard codes, state labels (`admin1_name`, else `state`), district
labels (`admin2_name`, else `district`), confidence (`high`, `medium`, `low`, `not checked` for NULL),
and an optional range of `last_reported` dates; an event with no `last_reported` (saved before spec 005)
passes only when no range is set. An empty set passes everything. The district list offers only the
districts of the chosen states.

The page (`ui/dashboard_app.py`) is three tabs: **Map** (counts, the Folium map, the legend), **Events**
(a table of the filtered events, a choice of one, its timeline from `merge.event_view`), and **Summary**
(day or week, a date, `to_markdown`, a download button). Every widget re-runs the script, which reads the
database again: one query per run, fast enough for thousands of events (D4).

## 5. Starting it (R2)

```
dtrack dashboard [--port 8501] [--host localhost]
  port outside 1–65535                     -> exit 2
  host not localhost / 127.0.0.1 / ::1      -> warning: no login, anyone who can reach it reads everything
  launcher.port_free(host, port) is False  -> exit 2: in use, or not an address of this computer
  print the address and "Control+C stops it"
  python -m streamlit run ui/dashboard_app.py
      --server.address HOST --server.port PORT --server.headless true
      --server.showEmailPrompt false --browser.gatherUsageStats false
      --server.fileWatcherType none --client.toolbarMode viewer
  environment: DT_DATABASE_URL (and DT_MAP_TILES, DT_MAP_ATTRIBUTION) from the settings
  Control+C: wait for Streamlit to stop (10 s, then kill), exit 0
```

Flags given on the command line override any `.streamlit/config.toml`. The settings travel in the
environment, so the page opens the database the command was given (a test's, or `.env`'s) and the
password is never printed (S007-1.5). The page opens it with `make_engine(url, read_only=True)` and never
runs `init_db`: the command already brought the schema up to date.

**Read-only** (S008-2.4). The page never commits; on top of that the connection refuses writes:
SQLite `PRAGMA query_only = ON` on every connection, PostgreSQL `default_transaction_read_only=on` in the
connection's options. Both are connection settings in `db.py`, next to the foreign-key pragma and the UTC
setting (rule 12).

The launcher is injected (`main(…, launcher=…)`), so tests check the command, the environment and the
port handling without starting a server.

## 6. Text shown as written (R5)

Text from articles, feeds and the LLM: place names, summaries, outlets, titles, feed errors.

**HTML, for the map** (`dashboard.html`): `html.escape(text, quote=True)`, then `` ` `` → `&#96;`,
`$` → `&#36;`, `\` → `&#92;`. The result has no tag, no attribute break-out, and nothing Folium's template
literal reads specially, and the browser shows the original characters. A link is drawn only for an
`http` or `https` URL (`safe_url`), with `rel="noopener noreferrer"`. Landmark shapes go to Folium as
bare geometries, so no property reaches Folium's own JavaScript tooltips.

**Markdown, for summaries and the page** (`summary.md`): whitespace, line breaks included, becomes one
space, so text can't start a line (no heading, list item or table row); then a backslash goes before every
character Markdown or Streamlit read inline: `` \ ` * _ [ ] < > ! | $ ~ : @ & ``, and the dot of `www.`
(GitHub and Streamlit turn `www.…`, `http://…` and `name@host` into links; Streamlit reads `$…$` as math
and `:red[…]` as colour). CommonMark allows a backslash before any ASCII punctuation and shows the character
alone, so the text reads the same. On the page, text that is not Markdown (tables, choices) is shown as
plain text by Streamlit.

## 7. Map tiles (R3.4)

Default: Folium's `OpenStreetMap`, which is `https://tile.openstreetmap.org/{z}/{x}/{y}.png` with
"© OpenStreetMap contributors" linked to the copyright page, as the policy asks. A browser viewing the map
meets the policy's technical rules (its own User-Agent, a Referer, its cache). For heavier use, or many
viewers, `DT_MAP_TILES` names another service's URL template and `DT_MAP_ATTRIBUTION` its credit (HTML,
from the person configuring it; it is shown as given). Both are checked with the other settings, so a bad
value stops every command (exit 2), as `DT_MERGE_KM` does.

Nothing is fetched that isn't shown: the map's view is fitted to the markers before the tile layer is added
(Folium writes its script in the order of the map's children). Added the other way round, Leaflet first
requested the tiles of the starting view and abandoned them when the view moved: 12 of 24 tile requests in
the first real run, 0 of 36 after the change (tasks.md, Verification).

## 8. The map (R3.2, R3.3)

| family (`merge.family`) | colour |
|---|---|
| Flood (flood, flash flood, cloudburst) | `#1f6fb4` blue |
| Storm (cyclone, storm) | `#7b3fa0` purple |
| Mass movement (wet) (landslide) | `#8c5a2b` brown |
| Earthquake (earthquake, tsunami) | `#c0392b` red |
| Extreme temperature (heat wave) | `#e67e22` orange |
| Wildfire | `#d81b60` crimson |
| Drought | `#9a8c3a` olive |
| Industrial accident | `#4d4d4d` dark grey |
| other | `#999999` grey |

A circle marker per event, radius 7. Filled when nothing waits for review; drawn hollow (white fill, a
thicker coloured edge) when `review_status` is `pending`. The legend is a box drawn on the map. Landmarks
are a `FeatureGroup` ("Roads, rivers and sites") with a layer control to turn it off: folded into a
button, since open it covers popups, and listing only the two overlays (the one background is no choice).
The view fits the filtered markers, at most zoom 10. The tooltip is the hazard and the place; the popup the values of S008-3.3, each article a
link.

## 9. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Streamlit and Folium as main dependencies, imported lazily | The roadmap chose them. One `uv sync` gives every command; an optional extra would make the test suite and the README depend on how it was installed |
| D2 | The dashboard reads the map layer's features (`map_layers`), not the GeoJSON file or `map_events` | Live data with one definition of what is on the map; the file can be older than the database |
| D3 | Read-only, and no review or merge actions on the page | A person's decision needs an audit trail and a name (spec 003 D10); `dtrack review` has it. A read-only page is safe to share on a trusted network |
| D4 | No caching of data on the page; the engine is cached per database URL | Each reload must show the database as it is (S008-3.1); one query per run is fast at this size |
| D5 | Figures in a summary as they stood at the period's end | A past summary must not change because of later news; a person comparing two weeks needs each week's own figures |
| D6 | Summaries in Markdown, printed and written to a file | Readable as plain text, pastes into email and chat, renders on GitHub and on the page; spec 009 can send the same text |
| D7 | Headless Streamlit on localhost, usage statistics off | §2: Streamlit's defaults send statistics, listen on every interface, and write outside the project |
| D8 | Escaping in our code, not trusting Folium's | §2: Folium's template literals run `${…}` |
