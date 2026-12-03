# Spec 004 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

New and changed modules. Everything not listed is unchanged.

```
src/disaster_tracker/
  gazetteer.py    read GADM and geoBoundaries files; load admin_areas; parents;
                  Gazetteer: area containing a point, areas by name, distance, name keys   R1, R2.3
  locate.py       Locator: gazetteer fallback, codes, location checks, line geometry;
                  apply a location to a stored report; `dtrack locate`                     R2, R3, R5, R6, R7
  geocode.py      (changed) precision from the matched object; no country, no business;
                  NominatimClient.geometry() (/lookup)                                     R4, R6.1
  checks.py       (changed) severities of the location checks                              R3.3, R3.4
  pipeline.py     (changed) every event is located before the transaction;
                  save_reports() takes the located results                                 R2, R3, R5, R6
  reextract.py    (changed) locates as ingest does                                         R7.4
  regeocode.py    (changed) locates a fixed report                                         R7.4
  export.py       (changed) admin properties; the landmarks layer                          R6.3, R8.1
  config.py       (changed) DT_LANDMARKS_GEOJSON_PATH                                       R6.3
  models.py       (changed) admin_areas and new columns; migration 0004                    R9
  cli.py          (changed) gazetteer load / list, locate; codes in the ingest output       R1, R7, R8.2
```

New dependencies: `shapely` (geometry; it wraps GEOS, the library PostGIS uses) and `pycountry`
(ISO 3166 alpha-3 → alpha-2). Constitution amendment C3 adds them to the tech baseline.

## 2. Boundary sources (researched 2026-12-03)

Two sources are supported. Neither is shipped: the user downloads a file and loads it.

| | GADM 4.1 | geoBoundaries (gbOpen) |
|---|---|---|
| Licence | Free for academic and other non-commercial use. "Redistribution or commercial use is not allowed without prior permission" (gadm.org/license) | Per country. India ADM2: ODbL 1.0 (share-alike). India ADM1: CC BY 2.5 IN (DataMeet). Israel ADM2: CC0 |
| India level 2 | 676 districts. 634 under `IND`, 42 under GADM's own codes for disputed areas (`Z01`, `Z04`, `Z05`, `Z07`, `Z09`). 5.1 MB GeoJSON, 275,432 vertices, all MultiPolygon, all valid | 735 districts, 2021, "Pathways Data Pvt. Ltd., lgdirectory.gov.in". Simplified file 7.7 MB, 311,092 vertices, 694 Polygon + 41 MultiPolygon, all valid |
| Code | `GID_2`, e.g. `IND.4.21_1` (Morigaon). Persistent since GADM 3.6 | `shapeID`, e.g. `76128533B17968019348564` |
| Parent | `GID_1`, `NAME_1` on every district | none: `shapeGroup` is the country. Parents come from loading ADM1 (R1.6) |
| Other names | `VARNAME_2` (and `NL_NAME_2`), split by `|` **or** `,` (both occur: `Kampur|Ramrup`, `Kampur,Ramrup`) | none |
| Spelling | squashed: `KamrupMetropolitan`, `DimaHasao`, `Lahul&Spiti`, state `ArunachalPradesh` | spaced: `Kamrup Metropolitan` |
| Census / LGD code | `CC_2` is `NA` for every Assam district; `HASC_2` is a Statoids code (`IN.AS.MA`) | none (`shapeISO` empty) |
| Coordinates | `urn:ogc:def:crs:OGC:1.3:CRS84` (longitude, latitude) | the same |

URLs: GADM `https://geodata.ucdavis.edu/gadm/gadm4.1/json/gadm41_IND_2.json.zip` (level 1:
`…_IND_1.json.zip`). geoBoundaries: the API record `https://www.geoboundaries.org/api/current/gbOpen/IND/ADM2/`
gives the download links (`gjDownloadURL`, `simplifiedGeometryGeoJSON`).

Consequences:
- **No Census or LGD codes.** The roadmap and constitution rule 5 hoped for them. No openly licensed
  boundary file with a labelled Census 2011 or LGD code could be verified (DataMeet-derived
  repositories carry unlabelled `dt_code` / `st_code`; the LGD code table returned 403). Spec 004
  records each source's own code, which rule 5 lists (GADM). A crosswalk is parked.
- **Names repeat.** GADM: 7 district names exist in two states (Aurangabad, Balrampur, Bijapur,
  Bilaspur, Hamirpur, Pratapgarh, Raigarh), and 9 (state, district) pairs appear twice, once under
  `IND` and once under a `Z` code (Anjaw, Chamoli, Pithoragarh, …): one district cut in two parts.
  geoBoundaries without ADM1 has the same 7 repeated names and no state to tell them apart.
- **Vintage differs.** GADM's 27 Assam districts predate the 2016 and later splits (Majuli,
  Biswanath, Hojai…). A named district missing from the file is therefore not evidence of an
  error (R3.3).

## 3. Data model (migration `0004`)

New table `admin_areas` (one row per area of one source):

| column | type | meaning |
|---|---|---|
| `id` | int PK | |
| `source` | string(20) | `gadm` / `geoboundaries` |
| `level` | int | 1 state, 2 district |
| `code` | text | the source's code. Unique with `source` and `level` |
| `name` | text | as the source spells it |
| `variant_names` | JSON | list of other names |
| `country_code` | string(2) | ISO alpha-2, lower case, as the LLM gives it (`in`) |
| `parent_code`, `parent_name` | text, null | from the file (GADM) or filled from level 1 (R1.6) |
| `alt_code` | text, null | GADM `HASC_n` (Statoids), or geoBoundaries `shapeISO` (ISO 3166-2, when not empty) |
| `min_lon`, `min_lat`, `max_lon`, `max_lat` | float | bounding box, for a quick first filter |
| `label_lon`, `label_lat` | float | a point inside the area: its centroid when that is inside, else shapely's `point_on_surface` |
| `area_km2` | float | to pick the largest part of a district cut in two (R5.1) |
| `geometry` | binary | WKB, longitude/latitude (EPSG:4326) |
| `source_file`, `loaded_at` | text, timestamp | what was loaded, when |

Index on (`country_code`, `level`).

New columns (all nullable, so SQLite adds them without rebuilding a table):

| table | columns | meaning |
|---|---|---|
| `reports`, `events` | `admin_source`, `admin1_code`, `admin2_code` | where the point is (R2.1). On the event: its report's until spec 005 merges reports |
| `locations` | `place_rank`, `address_type` | Nominatim's `place_rank` and `addresstype` (R4.4) |
| `locations` | `admin_code` | the area's code, for a point placed from the gazetteer (R5). Unique with `geocoder` |
| `locations` | `geometry` | WKB line or area of a landmark (R6) |

**Codes are text, not foreign keys** (D2). Reloading a source replaces its rows, and a reference by
row ID would break. GADM codes are persistent across versions; a code that disappears from a new
file is simply not found.

## 4. Loading (R1)

```
read FILE (.json/.geojson, or a .zip with exactly one)  →  FeatureCollection?
layout = gadm if "GID_0" in the first feature's properties, geoboundaries if "shapeID"   (else refuse)
level  = gadm: highest n with GID_n present; geoboundaries: shapeType "ADM1" / "ADM2"
for every feature: code, name, variants, parent, alt code, alpha-3 → country; shape(geometry)
   invalid polygon → shapely.make_valid, keep the polygonal parts, count it
   any problem → collect "feature 12 (Morigaon): …"
problems → refuse the file, nothing written (S004-1.4)
one transaction: other sources in these countries? refuse, or delete with --replace (S004-1.5)
                 delete this source's areas of this level in these countries; insert; fill parents (S004-1.6)
```

The whole file is read and checked before the transaction opens, so a refused file changes nothing.
`NA` and `""` are missing values (GADM writes `NA`). Coordinates are checked against the
longitude/latitude ranges. A file with a `crs` member must name CRS84 or EPSG:4326.

**Country.** `pycountry.countries.get(alpha_3=…)`. GADM's `Z..` and `X..` codes are not ISO codes:
those features take `--country`, or the one ISO country among the file's features (the India file
gives `IND`). A file with several ISO countries and non-ISO codes needs `--country`.

**One source per country** (D3). A point gets one answer, and a report's codes are one source's.
Switching sources is explicit (`--replace`), and `dtrack locate` then gives stored reports the new codes.

**Parents** (S004-1.6). After every load, for each level-2 area of the source with no `parent_code`:
the level-1 area of the same source and country that contains its label point. This gives
geoBoundaries districts their state once ADM1 is loaded, in either order.

## 5. Gazetteer lookups (R2)

`Gazetteer(sessions)` reads the area list (no geometry: about 1,500 rows for India at two levels)
once, and each geometry the first time it is needed. One instance lives for one command.

- `containing(lon, lat, level)`: areas whose bounding box holds the point, then `geometry.covers(point)`.
  If more than one area covers it (two countries' files overlap at a border), the smallest wins.
- `named(name, country, level, parents=None)`: areas by name (R2.3). Each name and variant becomes a
  **place key**: Unicode NFKD, accents dropped, case folded, `&` → `and`, the words `district`,
  `zila`, `zilla`, `jila` dropped (unless that leaves nothing), then only letters and digits kept.
  `Kamrup Metropolitan`, `KamrupMetropolitan` and `kamrup metropolitan district` are all
  `kamrupmetropolitan`. Exact keys first. Otherwise `difflib.SequenceMatcher` ratio ≥ 0.85, and only
  when one key has the best ratio (`marigaon` ~ `morigaon` is 0.875). All areas with that key are returned.
- `states(name, country)`: the level-1 codes for a state name: level-1 areas by name, plus the parent
  codes of level-2 areas whose `parent_name` matches. GADM level 2 alone can therefore answer
  "which districts are in Assam", without loading level 1.
- `distance_km(areas, lon, lat)`: 0 inside; otherwise the shortest distance to any of the areas, in a
  local projection around the point (x = longitude × cos(latitude) × 111.32 km, y = latitude × 110.57 km).
  Accurate to about 1% at these distances, which is enough for a 2 km threshold.

## 6. The locate step (pipeline)

```
extract  →  geocode (Nominatim through the cache; R4 filters and precision)
         →  Locator.locate(event, outcome):
              1. fallback from the gazetteer        (not_found or region only; R5)
              2. codes: area containing the point   (R2)
              3. location checks → flags            (R3)
              4. line geometry for a landmark       (R6; only if its location has none yet)
         →  ONE transaction: article, reports (+ codes, all flags, confidence), events, locations (+ geometry)
```

Steps 1 to 4 run before the transaction, as geocoding does, because step 4 may wait for Nominatim.
`Locator` with no gazetteer and no geometry fetcher passes the outcome through unchanged, so code
and tests from earlier specs behave exactly as before (S004-2.2).

`Located` = (geocode outcome, admin codes or none, location flags, geometry or none). `save_reports`
takes one per event, so ingest and `reextract` save in exactly the same way.

## 7. What Nominatim found (R4)

`format=json` from the public server includes `place_rank`, `addresstype` and `name`, although the
documentation lists `place_rank` for `jsonv2` only (checked 2026-12-03). Results without a rank
(test fakes, another server) keep the query's precision.

```
skip the hit if  class == "highway" and not the landmark query     (S001-6.2, unchanged)
                 class in {shop, office, craft}                      (S004-4.3: "Route 90" the deli)
                 place_rank ≤ 4                                       (S004-4.2: a country)
precision = landmark  if class in {highway, waterway, railway, bridge, man_made, aeroway} and not a node
            landmark  if the landmark query found it and rank ≥ 13 (not an administrative area)
            region    rank 5–9    district  rank 10–12    local  rank ≥ 13
            the query's precision when there is no rank
```

A node of those classes is a point in a place, so its rank decides: in the verification, the place
query "Dahej" matched Dahej railway station (`railway/station`, rank 30), which is `local`.

Checked against live answers: `Dhemaji` → relation 2026407, `boundary/administrative`, rank 10,
`state_district` → `district` (spec 001 labelled it `local`). `Morigaon` → node, `place/town`,
rank 18 → `local`. `Brahmaputra` → ways of `waterway/river`, rank 19 → `landmark`.

The geocode cache stores whole answers (S002-5.5), so the new rules apply to stored answers too.

## 8. Location checks and confidence (R3)

For a report with a point, in the event's country, and only when the gazetteer has areas there:

| check | when | confidence |
|---|---|---|
| `outside_district` | named district found; precision local / landmark / district; > 2 km from every area of that name | low |
| `outside_state` | named state found; > 2 km from it (its level-1 area, else its districts) | low |
| `district_unknown` | a district is named, the country has level-2 areas, none matches | none (info) |
| `state_unknown` | a state is named, the country has state information, none matches | none (info) |

**2 km** (D6): both files are simplified (about 400 vertices per district on average), so a town on
a border can fall just outside its own district. The verification measures how often that happens.

Message example: `the point is 23 km outside Morigaon (gadm IND.4.21_1); it is in Nagaon (IND.4.22_1)`.

`SEVERITY` in checks.py gains the four checks; `confidence()` and `needs_review()` don't change, so the
location checks follow the same rules as spec 003's.

## 9. The gazetteer fallback (R5)

Only for `not_found` and for a `region` match, never for `error` (D10): an error means Nominatim
didn't answer, and `regeocode` should ask again. A state-level dot is replaced by a district one only
when the article names a district the gazetteer finds unambiguously: one area, or several parts with
the same parent name (GADM's `IND` and `Z07` parts of Anjaw). Several areas with no known parent
(geoBoundaries' two Bilaspurs, without ADM1) are ambiguous, so no fallback.

The match is a `GeocodeMatch` with `geocoder` = the source, `admin_code` = the area's code,
`feature_class` = `gazetteer`, `feature_type` = the source, and no OSM type or ID. `location_for`
reuses the location row by (`geocoder`, `admin_code`), as it does by OSM object.

## 10. Lines and areas (R6)

`NominatimClient.geometry(osm_type, osm_id)` calls `/lookup?osm_ids=W123&format=json&polygon_geojson=1
&polygon_threshold=0.0005` (about 50 m) through the same rate limiter and retry policy as a search.
The lookup URL is the search URL with its last path segment replaced. Checked live: a Brahmaputra
segment comes back as a LineString of 16 vertices.

Only for precision `landmark` and OSM type `way` or `relation` (a node is just a point). The Locator
first looks for a location row of that object with a geometry, so each object is fetched once. A
failure leaves the geometry empty; `dtrack locate` tries again (S004-6.2). A failure never fails the
article.

Nominatim returns a long river as separate ways, so a line is a stretch, not the whole river. A road
like a national highway can still be long; cutting it to the event's district is parked.

## 11. `dtrack locate` (R7)

```
for each report (by ID):
    outcome = geocode_event(report, cached_search)     # the cache answers; Nominatim only for missing / expired
    if outcome is an error: leave the report as it is; count it as failed
    located = locator.locate(report, outcome)
    one transaction: status, precision, query, location (+ geometry), codes;
                     flags = figure/date flags kept + new location flags; confidence; review status;
                     the event too while it has only this report
    print what changed
```

Review status (S004-7.2): `accepted` and `rejected` are a person's decision and stay. Otherwise it
becomes `pending` when the report needs review, and empty when it no longer does.

## 12. Output (R6.3, R8)

Point layer: `admin_source`, `admin1_code`, `admin1_name`, `admin2_code`, `admin2_name`. Names are
looked up in `admin_areas` at export, so they follow the loaded file.

Landmarks layer: the same events and properties, with the location's line or area as geometry
(`shapely.from_wkb` → GeoJSON). Written atomically next to the point layer whenever it is written.

`dtrack ingest` prints, under `coords:`, `area: Morigaon (IND.4.21_1), Assam (IND.4_1) [gadm]`.

## 13. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Support GADM and geoBoundaries; ship neither | Licences (§2). GADM is global with variant names and parents; geoBoundaries' India districts are newer (2021, LGD-based) and openly licensed. The user picks |
| D2 | Codes as text on reports and events, no foreign key to `admin_areas` | Reloading replaces rows; GADM codes persist across versions |
| D3 | One source per country | One answer per point; a report's codes are from one source |
| D4 | Shapely + WKB | GEOS is what PostGIS uses, so spec 007 gives the same answers. WKB converts directly (`ST_GeomFromWKB`) and keeps every coordinate exactly |
| D5 | Place keys with every space removed, then a 0.85 fuzzy match | GADM squashes names; news and OSM differ by a letter (Morigaon / Marigaon) |
| D6 | 2 km tolerance | Simplified boundaries (§8) |
| D7 | Precision from `place_rank` | It is in the live `format=json` answer (§7) and describes the object found |
| D8 | Refuse shops, offices and crafts | "Route 90" in Israel returned only a deli (§7). Amenities stay: a hospital or temple can be the affected site |
| D9 | Lines only for landmark ways and relations, once per object | A line is what a landmark is; a district has the gazetteer |
| D10 | No fallback on `error` | Keep it retryable by `dtrack regeocode` |
| D11 | `district_unknown` doesn't lower confidence | GADM predates many district splits (§2) |
| D12 | Region points get no district code | A state's centre lies in some district by accident; spec 005 would merge on it |
