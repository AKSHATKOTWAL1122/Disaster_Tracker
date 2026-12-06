# Spec 008 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Dependencies**: `streamlit`, `folium`; constitution amendment C6 (rule 9: map tiles; Tech baseline).
- [x] **T2 Escaping**: `summary.md()`, `dashboard.html()`, `safe_url()`. [S008-5.1, 5.2]
- [x] **T3 Summaries**: `Period`, `build_summary()` (selection, new or update, figures as of the period's
  end, totals, review, collection), `to_markdown()`; `merge.date_range`, `merge.main_hazard` public.
  [S008-1.2–1.6]
- [x] **T4 `dtrack summary`**: day and week, default date, refusals, the file and `--out`, read only.
  [S008-1.1, 1.7, 1.8]
- [x] **T5 Read-only engine**: `make_engine(read_only=True)` on SQLite and PostgreSQL. [S008-2.4]
- [x] **T6 Map tiles settings**: `DT_MAP_TILES`, `DT_MAP_ATTRIBUTION`. [S008-3.4]
- [x] **T7 Map data and the map**: `export.map_layers`, `load_map_data`, filters, counts, the Folium map,
  colours, legend, hollow markers, popups. [S008-3.1–3.3, 4.1, 4.2]
- [x] **T8 `dtrack dashboard`**: the Streamlit command, the launcher, host, port, Control+C. [S008-2.1–2.3]
- [x] **T9 The page**: tabs, filters, map, events and timeline, summary and download, empty states,
  read-only use (AppTest). [S008-2.4, 3.1, 4.1–4.5, 5.2]
- [x] **T10 README**, roadmap.
- [x] **T11 Verify**: the suite on SQLite and PostgreSQL, lint, mutations, a real dashboard in a browser on
  a scratch database of the gold articles (what it binds to, what the browser requests), real summaries,
  then commit.

## Verification

Done 2026-12-06.

- **Suite**: 728 passed and 11 skipped (PostgreSQL only) on SQLite; 739 passed with
  `DT_TEST_POSTGRES` on PostgreSQL 19 + PostGIS 3.7. `ruff check` clean. Spec 008 has 27 tests (11 for the
  summaries, 16 for the dashboard); the coverage test finds every criterion named. The page is tested in
  Streamlit's own runner (`AppTest`), offline.
- **Mutations**: 10 faults, each caught by the test of its criterion: `<` `>` not escaped in Markdown, `$`
  left raw in the map's HTML, read-only ignored, a missing figure counted as 0, usage statistics left on, a
  period losing its first day, figures not taken as of the period's end, a pending event drawn filled, tiles
  added before the view, an undated event passing a date filter.
- **Real data**, in a scratch copy of the data folder's database (the eval cache; its checksum is
  unchanged, and nothing was written to `data/`): the 22 gold articles batch-ingested from their stored LLM
  answers (no LLM request; a dummy key), with live geocoding: 40 events, 36 current and mapped.
- **Summaries**: `dtrack summary week 2025-07-07` lists the four Assam events of the gold set, each figure
  with its article ("Deaths: **6**, from Gold assam, article #2, 4 July 2025"), "not reported" where none
  was given, and totals that say who stated them ("6 (1 of 3 events)"). `week 2025-08-31`: the Barmer flash
  flood, 2 deaths, 2,300 shelters. Both written to `summaries/` in the scratch data folder.
- **Dashboard** on that database, in Chromium:
  - It listens on 127.0.0.1:8517 only (`lsof`). The browser contacted only the dashboard, OpenStreetMap's
    tile server and the three CDNs Folium loads Leaflet from (jsDelivr, cdnjs, jQuery); no Streamlit
    telemetry. Tile requests carry the browser's own User-Agent and the Referer `http://localhost:8517/`.
  - The first run showed 12 of 24 tile requests abandoned: Leaflet loaded the starting view's tiles, then
    the view moved to the markers. The view is now set first (design §7): 36 of 36 tile requests succeed.
  - 36 markers in the hazard colours, hollow where a report waits for review, the legend, and "© OpenStreetMap
    contributors" linked to the copyright page. The popup of event #1 gives its figures ("Shelters damaged:
    not reported"), "review: none needed · 2 reports" and links to both articles. The Summary tab shows the
    same week as `dtrack summary week 2025-07-07`.
  - Hostile text planted in the scratch copy by SQL (a place with an `<img onerror>`, `**bold**`,
    `${alert(2)}` and a backtick; a district closing a `div` and opening a `script`; an outlet breaking an
    attribute; a `javascript:` URL): the popup, the events table, the event picker's options and value, and
    the timeline's heading all show it as written. No image or script element appeared, and the
    `javascript:` article is named, not linked.
  - Changed after looking: the counts are one block (five paragraphs took most of a screen); the layer
    switcher is a button and lists only the two overlays (open, it covered popups, and offered the one
    background as a choice); the events table says "none needed" where the popup does.
  - Control+C sent to its process group, as a terminal does: exit 0 in 0.5 s, no traceback.
