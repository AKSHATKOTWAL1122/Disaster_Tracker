# Spec 005 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

New and changed modules. Everything not listed is unchanged.

```
src/disaster_tracker/
  merge.py        the link rule; choosing an event; the event's values (refresh);
                  merge_all (`dtrack merge`); split and join; the timeline           R1–R5, R6.2
  pipeline.py     (changed) save_reports() puts each report in its event (merge.py)   R1
  reextract.py    (changed) keeps and recomputes events other articles still use     R4.6
  locate.py       (changed) apply_located() recomputes the event; locate_stored()
                  ends with merge_all                                                 R4.4
  regeocode.py    (changed) the same                                                  R4.4, R4.5
  review.py       (changed) decide() recomputes the events of the decided reports     R4.7
  export.py       (changed) new properties; precision from the event's point report   R6.4
  config.py       (changed) DT_MERGE_KM, DT_MERGE_DAYS                                R2.4
  models.py       (changed) new columns; migration 0005                               R7
  cli.py          (changed) merge, events [list | show | split | join];
                  the event line in ingest and batch output                           R4, R5, R6
```

No new dependency.

## 2. Data model (migration `0005`)

All new columns are nullable, so SQLite adds them without rebuilding a table.

| table | column | meaning |
|---|---|---|
| `reports` | `merge_status` String(10) | `new`, `merged` or `manual` (S005-1.3). NULL: saved before this spec, read as `new` |
| `reports` | `merge_note` Text | why the report is in its event, for a person |
| `events` | `end_date` String(10) | the latest date of its reports; `event_date` is the earliest (S005-3.4) |
| `events` | `deaths_max`, `displaced_max`, `shelters_damaged_max` Integer | the highest stated value (S005-3.2) |
| `events` | `last_reported_on` Date | the latest reported date of its reports |

The event's `deaths`, `displaced` and `shelters_damaged` keep their names and now hold the latest
stated value, so existing QGIS styles (graduated on `displaced`) keep working.

There is no table for the timeline. It is the event's reports, each with its figures and its article's
date, so it can't disagree with them (rule 1: every number keeps its source).

## 3. The link rule (R2)

`MergeItem` is what the rule needs from one report: report, article and event IDs, hazard family,
country, date, point, precision, area code, and whether it may be linked at all.

```
eligible(r)   not rejected
              no outside_district / outside_state flag, unless accepted
              full date (YYYY-MM-DD, a real date)
              a point at precision local / landmark / district
              a hazard with an EM-DAT type, a country code

linked(a, b)  eligible(a) and eligible(b)
              a.article != b.article
              family(a) == family(b)            EM-DAT disaster type (hazard_types.emdat_type)
              country(a) == country(b)
              |date(a) − date(b)| ≤ DT_MERGE_DAYS
              km(a, b) ≤ DT_MERGE_KM   or   (a.admin_source, a.admin2_code) == (b.…) and not NULL
```

**Hazard family** (D1). EM-DAT's disaster type is a standard (rule 5) and is already in `hazard_types`:

| EM-DAT type | our hazards |
|---|---|
| Flood | flood, flash_flood, cloudburst |
| Storm | cyclone, storm |
| Earthquake | earthquake, tsunami |
| Mass movement (wet) | landslide |
| others | one hazard each (drought, heatwave, wildfire, industrial_accident) |
| none | other: never linked |

A landslide is not merged with the flood that caused it, as in EM-DAT.

**Distance**: great-circle (haversine, Earth radius 6,371 km) between the two points. A landmark's
point is the centre of the stretch Nominatim matched (spec 004 §10).

**Same district**: needs a gazetteer (spec 004). Without one, only the distance counts, and a district's
centre and a village 25 km away in the same district stay apart. The README says to load boundaries.

## 4. Choosing an event (R1)

```
candidates = events with at least one report linked to the new report r,
             and no report of r's article                       (S005-1.4)
best       = min over candidates of (km to its nearest linked report, days, event ID)
r.event    = best, merge_status "merged", merge_note from that link
             else a new event, merge_status "new"
```

At save time (`save_reports`) the candidates come from one query: reports with the same country code,
a hazard of the same family, a point, and an `event_date` within the window as text (YYYY-MM-DD
compares correctly as text, in any SQL dialect, rule 12). The rule itself then runs in Python. The
reports of one article are saved one at a time, with a flush in between, so the second one sees the
first and stays out of its event.

Saving never joins two existing events (S005-1.2), even when the new report is linked to both. Joining
them would make a report's arrival rewrite events a person may already have looked at, and one report
"near" two events is weak evidence that they are the same. `dtrack merge` applies the same rule, so
the two never disagree (§6).

The note reads, for example: `3.2 km from report #7 (article #2), 1 day apart` or
`same district Dhemaji (IND.4.7_1) as report #7 (article #2), 24.0 km apart, 0 days apart`.

## 5. The event's values (R3)

`refresh(event)` recomputes every value from the event's reports, each time they change. "Counted"
reports are the ones not rejected (all of them, if every one is rejected).

| value | from |
|---|---|
| `deaths`, `displaced`, `shelters_damaged` | the latest stated value: latest reported date, then highest report ID (saved last) |
| `*_max` | the highest stated value |
| point, landmark, place, district, state, country, country code, area codes | the *point report*: has a point, no unaccepted `outside_*` flag, best precision (local > landmark > district > region), lowest ID |
| `event_date`, `end_date` | earliest and latest full date; months if no report has a full date; else the first report's date as given |
| `last_reported_on` | the latest reported date |
| hazard | the most common among counted reports; the lowest report ID on a tie |
| `is_current` | any counted report is current |
| summary | the latest reported report's |
| confidence | the lowest among counted reports that have one; NULL if none has |

**Reported date** = `articles.published_on`; else the report's own full date (`event_date`); else the
date of `articles.ingested_at` (UTC). The save date alone made an old article loaded today look like the
newest report (verification, tasks.md): news is written within days of the event, so the event's date
is the better guess. `dtrack ingest --published` and the `published` field of a batch avoid the guess;
spec 006 will always know the publication date.

**Latest and highest** (D5). Tolls usually rise, so the latest is usually also the highest. When they
differ, either a later report corrected the toll down, or it counts only part of the event (one village
of the district). The event keeps both; `dtrack events show` shows which report said what.

**Point report** (D6). The most precise point is the most useful dot; a district's centre can be 30 km
from where the flood is. A point with a location flag is a doubtful one (spec 004), so it is used only
when no other report has a point. The place names come from the same report, so the dot and its names
agree.

**Confidence** (S005-3.5). The event's values come from all its counted reports, so a doubtful one
lowers the event: the lowest wins. A person who accepts a report doesn't change its confidence (spec
003), so the export's `review_status` carries that decision (§9). One report: its confidence, as before.

With one report every rule above gives that report's own values, so single-report events are exactly
what spec 001 to 004 saved (S005-3.6). The existing tests of S001-4.2, 4.5 and S004-7.1 still pass
unchanged.

## 6. `dtrack merge` (R4.1–4.3)

```
items   = every report, by ID, with its point, date, family, flags, article
groups  = one group per event that holds a manual report: its manual reports (seeded first)
for r in items (by ID), skipping manual ones:
    candidates = groups with a member linked to r and no member of r's article
    join the best (§4) or start a new group
IDs     = each old event goes to the group holding most of its reports (ties: the group whose
          first report is oldest, then the lower event ID); manual groups keep theirs
then    move reports, delete empty events, refresh every event, in ONE transaction
```

Processing in ID order is processing in the order the reports were saved, so `dtrack merge` gives the
events that saving them one by one would have given (S005-4.1), with today's settings, points and
review decisions. That makes `dtrack merge` the way to apply a change of `DT_MERGE_KM`, a new gazetteer
(after `dtrack locate`), or a rejection.

Lookup is by (country, family) and then by date, so each report is compared only with reports within
the date window: for N reports this is about N × (reports per week in one country and hazard), not N².

**Event IDs** (S005-4.2). A QGIS user follows dots by `id`. Giving each old event to the group that
holds most of its reports keeps the ID with "the same event" when a group splits. Example: event #4 had
reports 4, 7 and 9, and report 4 was rejected. Report 4 is now linked to nothing, so the groups are
{4} and {7, 9}. Event #4 goes to {7, 9}, which holds two of its three reports, and report 4 gets a new
event (off the map).

`dtrack locate` and `dtrack regeocode` end with the same merge (S005-4.4). They change points, codes
and flags, which is what links depend on. Both already save each report in its own transaction; the
merge is one more transaction at the end, so a failed geocode still leaves the others saved.

## 7. Where else events change (R4.5–4.7)

- **`apply_located`** (locate, regeocode) now calls `refresh(event)` instead of copying the report's
  location ("follow") or filling an empty one ("fill"). With one report that is the same as "follow";
  with several, the point report rule decides (S005-4.5).
- **`reextract`** deletes the article's reports, deletes events left empty, refreshes the rest, and
  saves the new reports through `save_reports`, so they are merged as at ingest (S005-4.6).
- **`review.decide`** refreshes the events of the decided reports in its transaction (S005-4.7). It does
  not move a rejected report out of its event: that is `dtrack merge`'s job (§6), and moving it would
  change event IDs on a review.

## 8. A person's corrections (R5)

```
dtrack events split REPORT…        each report → a new event of its own
dtrack events join EVENT REPORT…   the reports → EVENT
```

Both check every ID first (nothing changes if one is unknown), then, in one transaction: move the
reports, mark every report of every touched event (the events they left and the event they went to)
`manual` with a note such as `split from event #4 by a person on 2026-12-05`, delete events left empty,
refresh the others, and export.

**Why freeze the whole touched events** (D8). After a split of report 9 from event #4, report 7 (still
in #4) would be linked to report 9 again at the next `dtrack merge`, if only report 9 were frozen, and
report 7 would follow it into its new event. Freezing both sides keeps what the person saw. New reports
can still join a frozen event: freezing is about the reports a person looked at, not the event.

## 9. Output (R6)

**Ingest** (S005-6.3), under each event block:

```
  event: joined #4 (now 3 reports): 3.2 km from report #7 (article #2), 1 day apart
  event: new #12
```

**Batch**: `saved as article #9, 3 event(s), 3 mapped, 2 joined existing events`.

**`dtrack events`** (S005-6.1): one line per event with more than one report:

```
#4 flood | Dhemaji, Assam | 2025-07-04 → 2025-07-06 | 3 reports | deaths 8 (highest 8) | displaced 12,000 (highest 15,000)
```

**`dtrack events show 4`** (S005-6.2): the values, then the timeline:

```
2025-07-04  report #4   article #1  The Daily       deaths 6, displaced 12,000           new
2025-07-05  report #7   article #2  Assam Tribune   deaths 7, displaced 15,000           merged: 3.2 km from report #4 …
2025-07-06  report #9   article #5  example.org     deaths 8                             merged: …  [rejected]
```

**GeoJSON** (S005-6.4): new properties `end_date`, `deaths_max`, `displaced_max`, `shelters_damaged_max`,
`last_reported` (YYYY-MM-DD), `article_ids` (text, "1,2,5": QGIS handles a text field better than a
JSON list). `precision` and `geocoded_from` come from the point report. `source_url` and `article_id`
stay the first report's: the article that first reported the event. `review_status`: `pending` if any
counted report is pending, else `accepted` if any is accepted, else null; so the README's filter
`"confidence" = 'high' OR "review_status" = 'accepted'` still means "checked by the rules or by a person".

## 10. Settings (R2.4)

| variable | default | meaning |
|---|---|---|
| `DT_MERGE_KM` | 10 | the most two points can be apart and still be linked, in km |
| `DT_MERGE_DAYS` | 3 | the most two dates can be apart, in days |

Both go on `Settings` and into `MergeRules(km, days)`, which every command that saves reports passes on.
After changing them, `dtrack merge` applies them to stored reports.

## 11. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Hazard family = EM-DAT disaster type | A standard (rule 5) already in `hazard_types`; flash flood and cloudburst reports of one storm are one flood |
| D2 | Reports of one article are never merged automatically | The prompt asks for one event per location; the Negev article's three road closures are three events |
| D3 | 10 km or same district, 3 days | The roadmap's rule. District sizes differ (India's average about 4,000 km², Israel's Southern District 14,000 km²), so both are settings |
| D4 | Month-only and undated reports are not merged | A wrong merge hides an event and mixes its figures; a missed merge shows a second dot that a person can join. "Landslides near Joshimath in August" would join every landslide there that month |
| D5 | Latest and highest figure, both kept | Latest follows corrections; highest guards against a later report that counts only part of the event |
| D6 | Point from the most precise unflagged report | A dot where the event is; names and codes from the same report so they agree |
| D7 | Saving never joins two existing events; `dtrack merge` re-applies the rule from scratch | Order-independent unions would let one report silently merge events; re-applying the rule in saved order gives the same answer as saving did |
| D8 | A person's split or join freezes every report of the events it touches | Otherwise the next merge re-links the reports the person separated |
| D9 | Rejected and location-flagged reports link to nothing | A wrong point must not pull other reports in; the reviewer decides |
| D10 | No timeline table | The reports are the timeline; a copy could disagree with them |
| D11 | One event per country | EM-DAT's rule; a report's country code comes from the article |
