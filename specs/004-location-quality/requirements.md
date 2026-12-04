# Spec 004: Location quality

**Status:** Done (2026-12-03) · **Depends on:** 002 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Specs 001 to 003 put a dot on the map for every event that Nominatim can find, and check the figures.
Nothing yet checks the dot:

- **A district is a spelling.** The article says "Morigaon", OpenStreetMap says "Marigaon", and GADM
  writes "KamrupMetropolitan" without the space. Spec 005 will merge reports "in the same district".
  Merging on spellings would miss some matches and join unrelated places.
- **Nothing checks that the dot is in the district the article names.** Nominatim can return a
  place with the same name somewhere else, and the README tells the user to check the `matched` line by eye.
- **The precision comes from the query, not from what was found.** "Dhemaji" matched the district's
  boundary (OSM `place_rank` 10, `addresstype` `state_district`), but was labelled `local` because
  it was the place query (spec 001 verification).
- **A business can stand in for a road.** In Israel, the query "Route 90" returns only a deli called
  "המעדנייה Route 90" (checked 2026-12-03). It is accepted because the landmark query allows any result.
- **Roads and rivers are single dots.** A road closure or a river in flood is drawn as one point.
- **`not_found` is final.** When Nominatim finds no place, the event has no dot, even when the
  article names a district that official boundaries know.
- **Confidence ignores location** (spec 003 left this to 004).

## Goal

The database holds official administrative boundaries (a *gazetteer*) loaded from GADM or
geoBoundaries. Every located report records the code of the district and state its point falls in.
A point outside the district or state the article names is flagged and gets low confidence.
Precision comes from the object that was found. A business is never accepted as a place. An event
Nominatim can't find is placed in its district when the gazetteer knows the district. Roads and
rivers are stored as lines and drawn on a second map layer. Stored reports can be located again.

## User stories

- As the **developer of spec 005**, I merge reports by district code, not by spelling.
- As an **analyst**, a dot that lies outside the district the article names is flagged before I trust it.
- As a **QGIS user**, I can filter and colour by official district and state code, and I see an
  affected road as a line.
- As a **user with an existing database**, I load the boundaries once and run one command to give
  my stored reports their codes and checks. Nothing is sent to the LLM.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Census of India 2011 and LGD district codes. Neither GADM nor geoBoundaries carries them: GADM's `CC_2` is `NA` for every Assam district, and geoBoundaries gives only its own `shapeID` (design §2) | parked: a crosswalk from GADM or geoBoundaries codes, or a boundary file that has them |
| Shipping boundary data in the repository. GADM forbids redistribution, and geoBoundaries' India districts are ODbL (share-alike) | not planned: the user downloads the file (README) |
| Levels below district (tehsil, block, village) | parked |
| Cutting a long road or river line to the stretch in the event's district | parked |
| A location score on the gold set (gold labels have names, not coordinates or codes) | parked; this spec measures on the real files in its verification |
| Merging reports into events | 005 |
| PostGIS geometry columns and spatial SQL | 007 |

## Supersedes

| Old AC | Replaced by | Why |
|---|---|---|
| S002-8.4 (the tables) | S004-9.2 | The gazetteer is a new table, `admin_areas` |
| S003-6.1 (confidence) | S004-3.4 | A point outside the named district or state also gives low confidence |

## Requirements and acceptance criteria

### R1: Load a gazetteer of official boundaries

- **S004-1.1** WHEN the user runs `dtrack gazetteer load FILE`, THE SYSTEM SHALL read a GeoJSON
  FeatureCollection of administrative areas, or a `.zip` that holds exactly one `.json` or `.geojson`.
  It SHALL tell the layout from the feature properties: GADM (`GID_0`, `GID_1`, `NAME_1`, …) or
  geoBoundaries (`shapeID`, `shapeName`, `shapeGroup`, `shapeType`). It SHALL accept levels 1 (state)
  and 2 (district). It SHALL need no API key and make no network request.
- **S004-1.2** THE SYSTEM SHALL store each area in `admin_areas` with: the source (`gadm` or
  `geoboundaries`), the level, the source's code (GADM `GID_n`, geoBoundaries `shapeID`), the name,
  the variant names (GADM `VARNAME_n`, split at `|` and `,`), the parent's code and name when the
  file gives them (GADM `GID_n-1`, `NAME_n-1`), another code when given (GADM `HASC_n`, geoBoundaries
  `shapeISO`), the country's two-letter
  ISO code, the geometry, its bounding box, a point inside the area, and its size in km². The
  value `NA` and the empty string SHALL be stored as missing.
- **S004-1.3** THE SYSTEM SHALL take each area's country from its ISO 3166-1 alpha-3 code (GADM
  `GID_0`, geoBoundaries `shapeGroup`). GADM gives some disputed areas codes of its own (`Z01`, `Z07`,
  …). IF a code is not an ISO country, THEN THE SYSTEM SHALL give the area the country named with
  `--country`, or else the one ISO country in the file. IF neither exists, THEN THE SYSTEM SHALL refuse the file.
- **S004-1.4** IF the file can't be used, THEN THE SYSTEM SHALL refuse the whole file, name the
  feature and the problem, and change nothing. The file can't be used when it is not a
  FeatureCollection or a zip with one, the layout is unknown, a feature has no code or no name, a
  code appears twice, the level is not 1 or 2 or differs between features, a geometry is not a
  Polygon or MultiPolygon, a coordinate is outside longitude −180…180 or latitude −90…90, or the
  file declares a coordinate system other than longitude/latitude WGS 84. A polygon that is not
  valid SHALL be repaired, and the number repaired reported.
- **S004-1.5** THE SYSTEM SHALL keep one source per country. Loading replaces, in one transaction,
  that source's areas of the same level and countries. IF another source already has areas in
  one of the file's countries, THEN THE SYSTEM SHALL refuse the file and say so, unless `--replace`
  is given, which removes the other source's areas in those countries.
- **S004-1.6** WHEN areas are loaded, THE SYSTEM SHALL give every level-2 area without a parent
  the level-1 area of the same source and country that contains its inside point.
- **S004-1.7** WHEN the user runs `dtrack gazetteer` (or `dtrack gazetteer list`), THE SYSTEM SHALL
  print, for each source, country and level, the number of areas, the file and when it was loaded.
  After a load it SHALL print what was loaded, the number of repaired polygons, and that `dtrack
  locate` gives stored reports their codes.

### R2: Official codes for every located report

- **S004-2.1** WHEN a report gets a point at precision `local`, `landmark` or `district`, THE SYSTEM
  SHALL record on the report and its event the gazetteer source, the code of the level-2 area that
  contains the point (`admin2_code`), and the code of the level-1 area (`admin1_code`): the level-1
  area that contains the point, or else the level-2 area's parent. At precision `region` it SHALL
  record only the level-1 code, because a state's centre says nothing about the district.
- **S004-2.2** IF no gazetteer area contains the point, THEN its codes SHALL be empty. IF the
  gazetteer has no areas in the event's country, THEN nothing SHALL be flagged either, and
  everything works as before this spec.
- **S004-2.3** WHEN the system looks up the district or state an article names, it SHALL compare
  names and variant names of areas in the event's country, ignoring case, accents, spaces and
  punctuation, reading `&` as `and`, and ignoring the words `district`, `zila`, `zilla` and `jila`.
  IF no name is equal, THEN the area whose name is most similar SHALL match, with a similarity of
  at least 0.85, and only if no other name is as similar. A district SHALL be looked for first
  among the districts of the named state, then in the whole country.

### R3: Location checks

- **S004-3.1** IF the article names a district that the gazetteer finds, and the report's point
  (precision `local`, `landmark` or `district`) is more than 2 km from every area of that name,
  THEN THE SYSTEM SHALL flag `outside_district`. The message SHALL give the distance, the named
  district with its code, and the district the point is in.
- **S004-3.2** IF the article names a state that the gazetteer finds, and the report's point is
  more than 2 km from it, THEN THE SYSTEM SHALL flag `outside_state`, with the same details.
- **S004-3.3** IF the article names a district or a state that the gazetteer of that country does
  not have, THEN THE SYSTEM SHALL flag `district_unknown` or `state_unknown`. These flags SHALL NOT
  lower confidence or send the report to review: a missing name may be a district newer than the
  boundary file.
- **S004-3.4** *(superseded by S005-3.5)* WHEN a report is saved, THE SYSTEM SHALL give it a confidence: `low` with a
  `not_in_text`, `future_date`, `bad_date`, `outside_district` or `outside_state` flag; otherwise
  `medium` with a `zero_figure` or `total_of_others` flag; otherwise `high`. Its event SHALL get
  the same confidence. Reports saved before spec 003 have no confidence ("not checked").
  *(Supersedes S003-6.1.)*
- **S004-3.5** A location check SHALL NOT move a point, change a name or remove a report (rule 4).

### R4: Choose and describe what was matched

- **S004-4.1** WHEN Nominatim's result gives a `place_rank`, THE SYSTEM SHALL set the precision from
  the object found, not from the query: `landmark` for a road, river, railway, bridge, man-made
  structure or airport that is a line or area (OSM class `highway`, `waterway`, `railway`, `bridge`,
  `man_made` or `aeroway`, and not a node), and for anything the landmark query found that is not an
  administrative area (rank 13 or more); otherwise `region` for rank 5 to 9, `district` for rank 10 to 12, `local` for 13
  or more. Without a `place_rank`, the precision SHALL come from the query, as before.
- **S004-4.2** THE SYSTEM SHALL NOT accept a country (rank 4 or less) as a match, for any query.
- **S004-4.3** THE SYSTEM SHALL NOT accept a business (OSM class `shop`, `office` or `craft`) as a
  match, for any query.
- **S004-4.4** THE SYSTEM SHALL store the `place_rank` and `addresstype` of the matched object on its location.

### R5: Place the event in its district when Nominatim can't

- **S004-5.1** IF Nominatim finds nothing (`not_found`) or only a state-level object (precision
  `region`), and the gazetteer finds the district the article names (one area, or parts that share
  one named parent), THEN THE SYSTEM SHALL place the report at the inside point of that district
  (the largest part), with status `matched` and precision `district`. Its `geocoded_from` SHALL read
  `NAME -> gazetteer/SOURCE`.
- **S004-5.2** IF Nominatim finds nothing and no district is found that way, but the gazetteer has
  exactly one level-1 area for the state the article names, THEN THE SYSTEM SHALL place the
  report at the inside point of that state, with precision `region`.
- **S004-5.3** IF geocoding failed with an error, THEN THE SYSTEM SHALL NOT place the report from
  the gazetteer, so `dtrack regeocode` can try Nominatim again. A gazetteer point SHALL be one
  location row per area, shared like an OSM object.

### R6: Roads and rivers as lines

- **S004-6.1** WHEN a report's match has precision `landmark` and is an OSM way or relation, THE
  SYSTEM SHALL fetch its line or area from Nominatim (`/lookup` with `polygon_geojson=1`), with the
  same rate limit, User-Agent and retries as a search, and store it on the location. It SHALL fetch
  each object at most once: a location that already has its geometry is not fetched again.
- **S004-6.2** IF fetching the geometry fails, THEN the report SHALL keep its point and be saved as
  usual, and `dtrack locate` SHALL try again.
- **S004-6.3** THE SYSTEM SHALL write a second GeoJSON layer, `disaster_landmarks.geojson` next to the
  point layer (or `DT_LANDMARKS_GEOJSON_PATH`), with one feature per mapped event whose location has
  a line or area, carrying the same properties as the point layer. It SHALL be written atomically,
  every time the point layer is.

### R7: Locate stored reports again

- **S004-7.1** WHEN the user runs `dtrack locate`, THE SYSTEM SHALL geocode every stored report
  again through the geocode cache (asking Nominatim only for answers it doesn't have or that have
  expired), apply R2 to R6, and save each report in its own transaction. The report's event SHALL
  get the same location, codes and confidence while it has only that one report. It SHALL NOT call
  the LLM or need an API key.
- **S004-7.2** WHEN `dtrack locate` saves a report, THE SYSTEM SHALL keep its figure and date flags,
  replace its location flags, and recompute its confidence. An `accepted` or `rejected` review status
  SHALL be kept. Otherwise the status SHALL be `pending` exactly when the report needs review. A
  report saved before spec 003, which was never checked (no flags at all), SHALL get its codes but no
  flags; `dtrack reextract` checks it.
- **S004-7.3** IF geocoding a report fails with an error during `dtrack locate`, THEN THE SYSTEM SHALL
  leave that report unchanged. At the end it SHALL print each report whose point, precision, codes or
  flags changed (old → new), how many changed, stayed the same and failed, export both layers, and
  exit with status 0 only if none failed.
- **S004-7.4** WHEN `dtrack reextract` saves new reports, or `dtrack regeocode` fixes one, THE SYSTEM
  SHALL locate them as ingest does (R2 to R6).

### R8: Codes on the map and in the output

- **S004-8.1** THE SYSTEM SHALL add to each point feature `admin_source`, `admin1_code`,
  `admin1_name`, `admin2_code` and `admin2_name` (names as the gazetteer spells them). The property
  names that earlier specs export SHALL be kept.
- **S004-8.2** WHEN `dtrack ingest` prints an event, THE SYSTEM SHALL show the district and state
  the point is in, with their codes, when the gazetteer gives them.

### R9: The database

- **S004-9.1** WHEN the system opens a spec 003 database, THE SYSTEM SHALL upgrade it in place and
  keep every row. Existing reports and events have no codes, and existing locations no rank, type or
  geometry, until `dtrack locate` runs.
- **S004-9.2** THE SYSTEM SHALL keep its data in four tables (`articles`, `reports`, `events`,
  `locations`) plus the `hazard_types` and `admin_areas` lookup tables. Next to them are only the
  `llm_calls` log, the `geocode_cache` and Alembic's `alembic_version`. *(Supersedes S002-8.4.)*
