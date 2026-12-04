# Spec 006 design

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

New and changed modules. Everything not listed is unchanged.

```
src/disaster_tracker/
  sources.py      sources.toml: read and check; RssSource, GdeltSource, ReliefWebSource      R1.1, R1.2
  feeds.py        list a source's items: RSS/Atom, GDELT DOC API, ReliefWeb v2 -> FeedItem    R2.1, R2.3, R2.4
  web.py          PoliteFetcher: robots.txt with our user agent, a delay per site, retries,
                  size and type limits                                                     R3.2–3.4
  pages.py        main text, title, date and site name of a page; the article text         R4
  relevance.py    hazard words in five languages; hazard_word()                            R5.1–5.3
  language.py     detect(text) -> ISO 639-1 code                                           R6.1
  fetch.py        run_fetch(): list, record, process pending items; the summary            R2.2, 2.5, 2.6, R3.1, R5.4, R7
  schedule.py     RunLock; launchd agent and crontab line; install, remove, status         R8
  checks.py       (changed) numbers in Hindi, Bengali, Assamese and Hebrew                  R6.3
  review.py       (changed) the danda ends a sentence                                      R6.4
  pipeline.py     (changed) ArticleMeta.language; every new article's language detected    R6.1
  schema.py       (changed) the deaths field (prompt 006.3)                                 R6.6
  extract.py      (changed) names in Latin script, summary in English (prompt 006.3)       R6.2
  models.py       (changed) FeedItem, SourceRun; migration 0006                            R9
  config.py       (changed) DT_SOURCES, DT_FETCH_USER_AGENT, DT_RELIEFWEB_APPNAME, data_dir
  cli.py          (changed) fetch, sources, schedule
sources.example.toml   feeds and queries checked on 2026-12-05; copy to sources.toml
evaluation/gold/       four synthetic articles: Hindi, Bengali, Assamese, Hebrew              R6.5
```

New dependencies (constitution amendment C4):

| package | licence | for | why this one |
|---|---|---|---|
| `feedparser` 6 | BSD-2 | RSS 0.9x/1.0/2.0 and Atom | The standard parser. It copes with broken feeds and gives dates as UTC. |
| `trafilatura` 2.4 | Apache-2.0 | main text and metadata of a page | Leads the open-source text-extraction benchmarks. Gives title, date, site name and language too. It brings lxml, htmldate, justext, courlan, charset-normalizer and dateparser. |
| `py3langid` 0.4 | BSD-3 | language of a text | Covers 97 languages, Assamese and Odia among them. Deterministic, and runs offline. It brings numpy. `langdetect` has no Assamese or Odia and gives random answers unless seeded; `lingua` ships hundreds of MB of models. |

trafilatura and py3langid are imported inside the functions that use them, so `dtrack export` and
the commands that don't fetch don't pay for loading them.

## 2. What the sources allow (checked 2026-12-05)

| Source | What was tried | Result | Decision |
|---|---|---|---|
| Google News RSS | `news.google.com/robots.txt`, parsed with `urllib.robotparser` | `User-agent: *` / `Disallow: /`, with `Allow` only for `/`, `/home`, `/topics/`, `/stories/` and a few more. `/rss/search` and `/rss/articles/…` are disallowed | **Not built** (rule 9) |
| | an item's `<link>` | `news.google.com/rss/articles/CBMi…`. Fetching it gives a 600 kB Google page after 1 redirect *within* news.google.com. The publisher's URL is only reachable through an undocumented internal call | |
| GDELT DOC 2.0 | `api.gdeltproject.org/api/v2/doc/doc?query=…&mode=artlist&format=json` | Works with no key. Gives `url`, `title`, `seendate` (`20261202T053000Z`), `domain`, `language` ("Hindi"), `sourcecountry` ("India"). Replies took 12–26 s. Four of seven requests, each more than 7 s after the last, got **429** with the plain-text body "Please limit requests to one every 5 seconds". `Cache-Control: max-age=900` | Built; one request per 5 s, retried with long waits, a failure is normal (R2.2, R2.3) |
| | a Hindi keyword (`बाढ़ sourcecountry:IN`) | 0 articles: GDELT searches its English machine translation. Filter by language with `sourcelang:hindi` and write the query in English | Documented in `sources.example.toml` |
| | `flood sourcecountry:IN` | The first article was a Navbharat Times story about mosquito fish | The keyword filter (R5) applies to GDELT items too |
| ReliefWeb | `api.reliefweb.int/v1/reports` | **410**, "API version 'v1' has been decommissioned" | v2 |
| | `api.reliefweb.int/v2/reports?appname=test` | **403**, "You are not using an approved appname". The docs: every request needs a pre-approved app name, requested with a form and approved by email. 1,000 entries per call and 10,000 calls a day at most. A report's `body` is its text in Markdown | Built behind `DT_RELIEFWEB_APPNAME`; offline tests follow the documented answer; not yet tried live (tasks.md) |
| Publishers' RSS | 26 feeds tried | Working, and robots.txt allows the feed and its articles: BBC Hindi, BBC Bengali, Amar Ujala, Dainik Bhaskar, Ynet (Hebrew), Sangbad Pratidin and Prothom Alo (Bengali), The Assam Tribune, EastMojo, Northeast Now, Odisha TV, The Hindu, Indian Express, Hindustan Times, NDTV (feedburner). Not working: Dainik Jagran and Navbharat Times (404), Anandabazar and Israel Hayom (403), Live Hindustan (503) | `sources.example.toml` lists working ones |
| robots.txt | `RobotFileParser.read()` | It sends `Python-urllib/3.14`. Several sites' firewalls answer that with 403, which robotparser reads as "everything forbidden": The Assam Tribune, Odisha TV, The Hindu and Indian Express all looked closed. Fetched with our own user agent, all four allow their articles | We fetch robots.txt ourselves (§6) |
| trafilatura | six article pages (BBC Hindi, BBC Bengali, Ynet, Amar Ujala, Assam Tribune, Odisha TV) | Main text of 2,100–11,400 characters in 0.03–0.4 s each, with title, date, site name and the right language. It also kept the headline as the first line of most pages | §7 |
| py3langid | one sentence each in Hindi, Bengali, Hebrew, Assamese, Odia, English | `hi`, `bn`, `he`, `as`, `or`, `en`: all right | §9 |

## 3. Data model (migration `0006`)

Two new tables. `articles.language` exists since spec 001 and was never filled; it is now (R6.1).

**`feed_items`**: one row per page a source listed, whatever became of it.

| column | type | meaning |
|---|---|---|
| `id` | int | |
| `url` | Text | as the source gave it |
| `url_normalized` | Text, **unique** | `normalize_url(url)`: the same page is recorded once (S006-2.5) |
| `source`, `source_kind` | Text, String(10) | the name of the source that listed it first; `rss`, `gdelt` or `reliefweb` |
| `title`, `outlet` | Text | from the source |
| `published_on` | Date | from the source |
| `listed_text` | Text | a ReliefWeb report's body, which arrives with the listing; NULL for others |
| `status` | String(12) | `pending`, `ingested`, `duplicate`, `known_url`, `irrelevant`, `no_text`, `not_article`, `blocked`, `failed`, `gave_up` |
| `detail` | Text | why, for a person: the error, the robots rule, the hazard word found |
| `language` | String(8) | detected from the page's text (R6.1), once downloaded |
| `attempts` | int | failed attempts (S006-7.3) |
| `first_seen_at`, `last_attempt_at` | DateTime | |
| `article_id` | FK articles, NULL | the article it became, duplicated, or already was |

Final statuses (never tried again): `ingested`, `duplicate`, `known_url`, `irrelevant`, `no_text`,
`not_article`, `blocked`, `gave_up`. Tried again in the next run: `pending` and `failed`.

**`source_runs`**: one row per listing of one source (S006-2.6).

| column | meaning |
|---|---|
| `source`, `source_kind` | which source |
| `listed_at` | when |
| `status` | `ok`, `failed` or `skipped` |
| `items`, `new_items` | how many it listed, how many were new |
| `error` | why it failed or was skipped |

Rows are never deleted. At one listing per source per hour this is about 9,000 rows a year per
source, which is small for SQLite.

## 4. The sources file (R1)

```toml
[[rss]]
name = "BBC Hindi"
url = "https://feeds.bbci.co.uk/hindi/rss.xml"

[[gdelt]]
name = "GDELT: floods and landslides, India"
query = "(flood OR landslide OR cloudburst) sourcecountry:IN"   # English: GDELT searches its translation
timespan = "1d"            # optional; GDELT's syntax: 15min … 3months
max_records = 75           # optional; 1–250

[[reliefweb]]
name = "ReliefWeb: India"
countries = ["IND"]        # optional; ISO 3166 alpha-3, the report's primary country
query = "flood OR cyclone OR landslide"   # optional; ReliefWeb's query syntax
limit = 20                 # optional; 1–1000

[keywords]                 # optional; added to the built-in hazard words (§8)
ta = ["வெள்ளம்", "நிலச்சரிவு"]
```

`sources.py` parses with the standard library's `tomllib` and checks everything before a single request
(S006-1.2): only the tables above; only the listed keys in each; `name` unique across all kinds; `url` http
or https; `query` and `timespan` non-empty strings; `max_records` and `limit` whole numbers in range;
countries checked against `pycountry`; keywords a table of lists of non-empty strings, by a 2–3 letter
language code. A misspelled key is refused, as in batch files (S002-7.2), so a typo can't quietly drop a
setting. `sources.toml` is git-ignored like `.env`; `sources.example.toml` is committed.

## 5. Listing (R2, `feeds.py`)

`list_items(source) -> list[FeedItem]`. `FeedItem(url, title, outlet, published_on, text)`.

- **RSS**: the feed is downloaded through the same `PoliteFetcher` as pages (robots.txt and the delay
  apply), then `feedparser.parse(bytes)`. Per entry: `link`; `title`; the date from `published_parsed`, else
  `updated_parsed` (UTC); outlet = the feed's title. A feed with no entries that feedparser flags as broken
  (`bozo`) is an error; an empty valid feed is 0 items.
- **GDELT**: `mode=artlist&format=json&sort=datedesc&maxrecords=N&timespan=T`. GDELT answers some bad
  queries with HTTP 200 and a plain-text message instead of JSON: that text becomes the error. `{}` is 0
  items. Date from `seendate`; outlet = `domain`. Its own `RateLimiter(5 s)` and
  `RetryPolicy(max_attempts=3, base_delay=10)`, so a 429 waits 10 s, then 20 s (S006-2.3). GDELT's API has
  no robots.txt (404).
- **ReliefWeb**: `POST /v2/reports?appname=…` with
  `{"limit": N, "sort": ["date.created:desc"], "fields": {"include": [title, url, body, date.original,
  date.created, source.shortname, source.name]}, "filter": primary_country.iso3 ∈ countries, "query":
  {"value": q}}`. URL = `url` (`reliefweb.int/node/ID`, stable when a title changes); outlet = the first
  source's short name, else its name; date = `date.original`, else `date.created`; text = `body`. Retries
  as Nominatim's. A 403 says the app name is not approved (yet).

Each source's listing is its own step: an exception becomes a `failed` source run, and the next source
goes on (S006-2.2). The items are inserted in one transaction per source, skipping URLs already in
`feed_items` (S006-2.5).

## 6. Fetching politely (R3, `web.py`)

`PoliteFetcher(user_agent, opener, clock, sleep).get(url, kind="page"|"feed") -> Page(url, final_url, body)`

```
site      = scheme://host of url
robots    = per site, once per run: GET site/robots.txt with OUR user agent (rate-limited like any request)
              200       -> parse; can_fetch(user agent, url); Crawl-delay
              404, 410  -> allow everything
              401, 403  -> forbid everything                      (stricter than RFC 9309, see D3)
              other     -> RobotsUnavailable: the site's items stay pending this run
forbidden -> Blocked("robots.txt disallows …")
delay     -> one RateLimiter per site, max(2 s, Crawl-delay)
GET       -> User-Agent, Accept: text/html (pages) or XML (feeds); retried as Nominatim (S002-1.3)
              401, 403  -> Blocked("the site refused the request (HTTP 403)")
              404, 410  -> NotArticle("HTTP 404")
size      -> Content-Length over 5 MB, or more than 5 MB read -> NotArticle
type      -> a page must be text/html or application/xhtml+xml (a PDF is NotArticle)
```

robotparser matches groups by the product token of the user agent, the part before `/`:
`disaster-tracker/0.1 (…)` is matched by `User-agent: disaster-tracker` and by `*`.

**User agent** (S006-3.3): `DT_FETCH_USER_AGENT`, else `DT_NOMINATIM_USER_AGENT`, else the default
`disaster-tracker/0.1 (spec-driven learning project)`. A person who has put contact details in `.env` once
gets them on both. The tool never pretends to be a browser (D4).

## 7. Text (R4, `pages.py`)

`page_text(html, url) -> PageText(text, title, date, site_name)` calls
`trafilatura.bare_extraction(html, url=url, with_metadata=True, include_comments=False,
include_tables=True, favor_precision=True)`. Tables are kept because district-wise figures are often in
one. Precision is favoured because the known "ALSO READ: Earthquake … off Japan's coast" problem (roadmap)
comes from links to other stories.

`article_text(title, main)`: the title, a blank line, then the main text, unless the main text's first
line already is the title (compared by `normalize_text`, S001-3.2). trafilatura keeps the headline as the
first line on most pages (§2); the gold articles have no headline. The headline often holds the toll
("6 killed as Jiadhal floods Dhemaji"), so the LLM should see it.

Too short (S006-4.2): fewer than 400 characters of main text. The shortest real article in §2 had 2,129;
a cookie or subscription page has a few dozen words.

Dates (S006-4.4): the item's date (the publisher's feed, GDELT's `seendate`, ReliefWeb's original date),
else trafilatura's (the page's metadata). A date more than one day after the fetch day (UTC) is dropped,
so the `future_date` check (S003-5.4) is not fooled by a wrong clock. One day, because a page's date is
local: at 20:00 UTC it is already tomorrow in India (+5:30).

## 8. Relevance (R5, `relevance.py`)

The filter saves money, not accuracy: a missed article costs data, a wrong pass costs one request. So the
lists are generous, and only the LLM decides what is an event. `no-disaster.txt` in the gold set ("a flood
of foreign investment", "the storm of selling") passes the filter, and the LLM finds no event in it.

Built-in words, by hazard (short words are left out where they are parts of common words: Hindi `लू`
(heatwave) is inside `लूट` (robbery); Hebrew `סערה` (storm) is mostly a political "uproar"):

| language | words |
|---|---|
| en | flood, inundat, waterlog, deluge, cloudburst, cloud burst, landslide, landslip, mudslide, avalanche, cyclone, hurricane, typhoon, storm, tornado, lightning, earthquake, quake, tremor, tsunami, drought, heatwave, heat wave, heatstroke, cold wave, wildfire, forest fire, blaze, explosion, blast, gas leak, building collapse, evacuat, relief camp, NDRF, SDRF |
| hi | बाढ़, जलभराव, जलजमाव, सैलाब, भूस्खलन, बादल फट, चक्रवात, तूफान, आंधी, भूकंप, भूकम्प, सुनामी, सूखा, सूखे, शीतलहर, आकाशीय बिजली, वज्रपात, जंगल में आग, जंगल की आग, विस्फोट, धमाका, गैस रिसाव, राहत शिविर |
| bn | বন্যা, বানভাসি, জলমগ্ন, জলাবদ্ধ, ভূমিধস, ধস, ঘূর্ণিঝড়, ঝড়, টর্নেডো, বজ্রপাত, ভূমিকম্প, সুনামি, খরা, তাপপ্রবাহ, দাবদাহ, দাবানল, অগ্নিকাণ্ড, বিস্ফোরণ, ত্রাণশিবির, ত্রাণ শিবির |
| as | বানপানী, বানত, বানৰ, গৰাখহনীয়া, ভূমিস্খলন, ধুমুহা, ঘূৰ্ণীবতাহ, ভূমিকম্প, খৰাং, সাহায্য শিবিৰ |
| he | שיטפון, שטפון, שיטפונות, הצפה, הצפות, הוצף, רעידת אדמה, מפולת, סופה, סופת, ציקלון, הוריקן, טייפון, צונאמי, בצורת, גל חום, שריפה, שרפה, שריפת, פיצוץ, דליפת גז, קריסת מבנה, נסחף |

**Matching** (S006-5.2). Both sides: NFKC, case-folded, whitespace collapsed, and the Devanagari nukta
(U+093C) removed, so `बाढ़` written with a precomposed `ढ़` or as `ढ` + nukta, or with no nukta at all,
matches. A word made only of Latin letters must start a word of the text (`(?<!\w)flood`); others match
anywhere (`בשיטפון` contains `שיטפון`, `বানপানীত` contains `বানপানী`). The first word found is recorded in
`detail` ("hazard word: बाढ़"), so a person can see why an article went to the LLM.

Every list is used for every article (D5), so the filter doesn't depend on the language detector. R5.4's
note is per detected language: languages with no words of their own (not en, hi, bn, as, he, and not in
`[keywords]`).

## 9. Languages (R6)

**Detection**: `py3langid.classify(text)[0]` on the article text; NULL for a text with no letter. It runs
in `ingest_article`, so `ingest` and `batch` record it too (S006-6.1). Articles saved before this spec keep
NULL; nothing reads the column yet.

**No translation** (S006-6.2, D6). The probe (2026-12-05, `gemini-3.1-flash-lite`, prompt 003.1, one run
each) on the four new gold articles:

| article | place names | summary | figures |
|---|---|---|---|
| Hindi, Bihar floods | Kusheshwar Asthan, Darbhanga, Sitamarhi, Bihar | English | Darbhanga right (4 deaths from `चार`, 150,000 from `1.5 लाख`). **Sitamarhi deaths 0** for "अब तक किसी के हताहत होने की खबर नहीं है" |
| Bengali, cyclone | Sagar Island, South 24 Parganas; Digha, Purba Medinipur | English | all right, Digha deaths null |
| Assamese, Dhemaji floods | Dhemaji, Jiadhal River; Lakhimpur | English | all right, Lakhimpur deaths null |
| Hebrew, Negev flash flood | Nahal Tzin, Sde Boker; Route 40, Mitzpe Ramon; Wadi al-Na'am | English | all right; "35 families evacuated" not counted as people |

Place names came back in Latin script, as on OpenStreetMap, and the gazetteer matches them as before.
That turned out to be luck: see the drafts below. Prompt 006.3 asks for it.

**The Hindi false zero** (S006-6.6). Spec 003 found that the null rule works only on the field description
(spec 003 §12), and that `gemini-3.1-flash-lite` reacts to wording far from the field. The fix goes on the
`deaths` description and says the rule holds in any language. Its example sentence must not be the gold
article's sentence, or the score would measure a copy, so it gives none: it names the kind of statement.

Measured on all 17 gold articles, 3 runs each (2026-12-05). Prompt 003.1 was measured again on the new
gold set first, so every draft is compared on the same articles:

| prompt | change | false zeros | field accuracy | what else moved |
|---|---|---|---|---|
| 003.1 | (baseline) | 6: Hindi Sitamarhi ×3, and Hebrew Wadi al-Na'am ×3 ("על נפגעים בכפר לא דווח", added to the gold article after the probe) | 99.3% | |
| 006.1 draft | deaths: "This holds in every language: wherever the article says that no deaths or casualties have been reported or are known so far, the value is None" | 0 | 98.3% | Assamese place, district and river names came back in Assamese script (ধেমাজি), 3 of 3 runs |
| 006.2 draft | deaths: the same without naming languages ("…and neither is any other statement that no deaths or casualties are reported or known yet"); 4 local articles only | 6 | 92.3% | the Assamese names in Assamese script again |
| **006.3** | 006.1's deaths rule, and a system-prompt rule: "Whatever the language of the article, write every name (landmark, place, district, state, country) in Latin script, spelled as on OpenStreetMap or in English, and the summary in English." | **0** | **100%** | nothing: every field at or above 003.1, every run identical |

So the Latin-script names under 003.1 were not a property of the model but of that exact wording: two
unrelated changes to the `deaths` description both lost them. A name in Assamese script would not be found
by the gazetteer, which matches Latin spellings. Prompt 006.3 is shipped; the drafts' answers stay in
`llm_calls`, and their score files were not committed.

**Numbers in other languages** (S006-6.3). `numbers_in` keeps its parser, and words of other languages are
mapped to its English vocabulary first: `हजार` → `thousand`, `দুই` → `two`, `שלושה` → `three`. So
`दो लाख पचास हजार` parses as "two lakh fifty thousand" = 250,000, by the code that already handles English.

- Tokens: digits (any script's: Python's `\d` and `float()` read `१२` and `১২`), or a letter followed by
  letters and combining marks. The old tokens were ASCII only, so a Devanagari vowel sign split a word.
- Unicode digits: `१,५००` → 1500 and `১,২০০টি` → 1200, then `টি`.
- Affixes: Bengali and Assamese counting words (`জন`, `জনের`, `জনকে`, `জনৰ`, `টি`, `টা`, …) are
  removed from the end, and the Hindi `ों` too (`दोनों`). Hebrew's one-letter prefixes (ו ה ב ל מ ש כ) are
  removed from the start, two at most. Only when what remains is a number word.
- Some number words are also common words: Bengali `নয়` (nine, and "is not"), Bengali `তিনি` ("he") and
  Assamese `তিনি` (three), Hebrew `שני` (two, and "second"). This makes the check more lenient for those
  values: a wrong 9 or 3 may go unflagged. It never adds a false flag.

Unchanged for English: the English tests of S003-5.1 still pass.

## 10. Running (R7, `fetch.py`)

```
run_fetch(sessions, sources, lister, fetcher, ingest, keywords, max_articles, stop_after, now, on_*)
  for source in sources:                 list -> record new items (pending) -> record the source run
  queue = pending and failed items of these sources, newest first (published_on, then first_seen_at)
  for item in queue:
      cap reached?               -> stop; the rest stay pending                  S006-7.2
      URL of a stored article?   -> known_url                                    S006-3.1
      site's robots unavailable  -> leave pending                                S006-3.2
      text: ReliefWeb body, or download (Blocked / NotArticle) + page_text       S006-3.2–4.2
      language = detect(text)                                                    S006-6.1
      no hazard word             -> irrelevant                                   S006-5.1
      ingest_article(text, meta) -> ingested / duplicate                         S006-7.1
      error                      -> failed, attempts + 1; gave_up at 3           S006-7.3
      3 LLM or database errors in a row -> stop
```

`ingest` is the same function `dtrack batch` uses, built from the same services (stored answers, retries,
geocode cache, gazetteer, merge rules), so an article saved by `fetch` is saved exactly as one saved by
`ingest` (S006-7.1). Each feed item's status is saved in its own short transaction after the article's;
if the process dies in between, the next run finds the article by its URL and marks the item `known_url`.

**What counts towards the cap**: articles that reached the LLM step and were not answered from the
stored answers. A duplicate text is caught by its fingerprint before the LLM and doesn't count.

**Which errors count as "in a row"**: as in `dtrack batch` (S002-7.3), only failures while saving
(the LLM, the database). A download error is the site's problem, not a sign that Gemini's quota is spent.

## 11. Running on a schedule (R8, `schedule.py`)

**Lock** (S006-8.1). `fcntl.flock(LOCK_EX | LOCK_NB)` on `fetch.lock` in the data folder. The operating
system releases it when the process ends, however it ends, so a crash never leaves a stale lock (D10).

**Job** (S006-8.2–8.4). `python -m disaster_tracker fetch [--max-articles N]`, with `sys.executable` as
the Python (the project's `.venv`), the current folder as the working folder (where `.env` and
`sources.toml` are found), and output appended to `<data folder>/fetch.log`.

- macOS: a launchd agent, written with `plistlib`. Label `local.disaster-tracker.fetch`, `StartInterval`
  = minutes × 60, `RunAtLoad` false (installing doesn't start a fetch), `ProcessType` Background.
  `--install`: write `~/Library/LaunchAgents/local.disaster-tracker.fetch.plist`, then
  `launchctl bootout gui/UID/LABEL` (ignoring "not loaded") and `launchctl bootstrap gui/UID PLIST`.
  `--remove`: bootout, delete. Status: the file's interval and folder, and whether `launchctl print`
  finds the job. launchd runs a missed interval when the Mac wakes; cron doesn't.
- Elsewhere: a crontab line. Below 60 minutes, `*/N * * * *`; from 60, whole hours only (`0 */H * * *`),
  as cron can't say "every 90 minutes".

At least 15 minutes (S006-8.2): GDELT updates every 15 minutes, and news sites don't need more.

The commands that change the system (`launchctl`) go through an injected runner; tests use a fake and a
temporary home folder.

## 12. Output (R7.4, R1.3)

`dtrack fetch`:

```
Listing 3 source(s):
  BBC Hindi (rss): 35 listed, 35 new
  GDELT: floods and landslides, India (gdelt): FAILED: HTTPError: HTTP Error 429 (gave up after 3 attempts)
  ReliefWeb: India (reliefweb): skipped: DT_RELIEFWEB_APPNAME is not set. Request an app name at https://apidoc.reliefweb.int/#appname
Processing 35 pending item(s), newest first, at most 30 to the LLM:
  [1/35] ingested as article #52, 2 event(s), 1 joined existing events [hi] | असम में बाढ़ का कहर जारी (DD News)
  [2/35] irrelevant: no hazard word [hi] | अरुणाचल के सीमावर्ती ग्रामीणों का दावा…
  [3/35] blocked: robots.txt disallows it | …
35 item(s): 3 ingested, 1 duplicate, 29 irrelevant, 1 no text, 1 blocked. 4 article(s) sent to the LLM; 6 event(s) saved, 2 joined existing events.
```

`dtrack sources`:

```
BBC Hindi (rss) https://feeds.bbci.co.uk/hindi/rss.xml
  last listed 2026-12-05 10:02 UTC: 35 items, 2 new | items: 3 ingested, 30 irrelevant, 2 pending
GDELT: floods and landslides, India (gdelt) "(flood OR landslide OR cloudburst) sourcecountry:IN", 1d
  last listed 2026-12-05 09:02 UTC | last attempt 2026-12-05 10:02 UTC FAILED: HTTPError: HTTP Error 429 …
```

## 13. Settings

| variable | default | meaning |
|---|---|---|
| `DT_SOURCES` | `sources.toml` | the sources file |
| `DT_FETCH_USER_AGENT` | `DT_NOMINATIM_USER_AGENT`, else the default | who the tool says it is to news sites |
| `DT_RELIEFWEB_APPNAME` | none | the app name ReliefWeb approved; without it ReliefWeb sources are skipped |

`Settings.data_dir` (from `DT_DATA_DIR`, as before) now stays on the settings, for `fetch.lock` and
`fetch.log`.

## 14. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | No Google News | Its robots.txt disallows `/rss/` for every agent, and links reach publishers only through an undocumented call (§2). GDELT covers discovery across outlets and languages, with the publishers' own URLs |
| D2 | The person lists the sources; nothing is built in | What to watch depends on the region. `sources.example.toml` holds feeds checked on 2026-12-05 |
| D3 | robots.txt fetched with our user agent; 401 and 403 forbid everything | robotparser's own fetch is blocked by firewalls and then forbids everything wrongly (§2). RFC 9309 lets a crawler treat 401/403 as "no robots.txt"; a site that refuses us its robots.txt is more likely refusing us altogether |
| D4 | Never pretend to be a browser | Rule 9. A site that refuses an honest user agent gets status `blocked`, and the person can see it |
| D5 | Hazard words before the LLM, every language's list on every article | Most of a general news feed is not about disasters. Cost control, not accuracy: generous lists; the filter must not depend on language detection being right |
| D6 | No translation; the prompt asks for Latin-script names and an English summary | Measured: Gemini reads Hindi, Bengali, Assamese and Hebrew (§9). Translation would cost a request and lose the original wording that the checks compare figures with. Without the rule, Assamese names came back in Assamese script after unrelated prompt changes (§9) |
| D7 | Fix the Hindi (and Hebrew) false zero in the prompt, measured | The same defect spec 003 fixed in English (rule 8) |
| D8 | py3langid | Assamese and Odia, deterministic, small (§1) |
| D9 | trafilatura parses; our own fetcher downloads | Rule 10 (fetchers behind interfaces) and rule 9 (robots.txt, delays, user agent in one place) |
| D10 | A lock file, not a database row | The operating system releases it when a run crashes; a row would need a timeout guess |
| D11 | launchd on macOS, a cron line elsewhere | launchd runs a missed job after sleep; the user's machine is a Mac |
| D12 | Newest first, 30 articles to the LLM per run by default | Fresh news matters most on a live map; the cap bounds what an unexpected burst can cost |
| D13 | Every listed URL recorded, with its outcome | Rule 7 extended to downloads: a page is fetched once. A person can see why each page was skipped |
| D14 | The headline goes into the article text | It often holds the toll; the text saved is the text sent (rule 1) |

## 15. Amendments

Factual corrections made after this spec was Done. No acceptance criterion changed. See
[specs/README.md](../README.md#correcting-a-finished-spec).

### A1 (2026-12-05): feed dates are the publisher's, not UTC

**What was wrong.** §5 took an RSS or Atom entry's date from feedparser's `published_parsed`, and §1 notes
that feedparser gives dates as UTC. A page's date is local, as §7 says for the one-day margin. An Indian
article published at 01:30 IST on 5 December is 20:00 UTC on 4 December, so its `published_on` was the
4th. Nothing read the date closely enough to notice until spec 010 sent it to the LLM: "today" in that
article would have been dated the 4th.

**Evidence.** `feedparser` 6 converts `Fri, 05 Dec 2026 01:30:00 +0530` to `time.struct_time(2026, 12, 4,
20, 0, ...)`. The offset is lost.

**Correction (spec 010, S010-4.1; spec 010 design §6).** `feeds.entry_date` reads the raw `published` (else
`updated`) string: RFC 822 with `email.utils.parsedate_to_datetime`, ISO 8601 with
`datetime.fromisoformat`, and keeps the date at its own offset. A date with `-0000` or `GMT` is taken as
written. Any other format falls back to `published_parsed`, as before. GDELT's `seendate` stays UTC: it
is when GDELT saw the page, not the publisher's date (spec 010, out of scope).
