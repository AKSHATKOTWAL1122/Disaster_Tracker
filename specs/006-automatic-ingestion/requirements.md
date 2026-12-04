# Spec 006: Automatic ingestion

**Status:** Done (2026-12-05) · **Depends on:** 002, 003, 005 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

Until now an article gets in only when a person pastes it (`dtrack ingest`) or hands over files
(`dtrack batch`). The roadmap's goal is a live record built from local news, including local-language,
district-level coverage of small events. Nobody can paste that by hand every hour.

Spec 005 made this possible: ten outlets covering one flood now become one event. Spec 002's stored
answers and spec 003's checks make thousands of unread extractions affordable and reviewable.

What the news sources allow was checked on 2026-12-05 (design §2). Google News's robots.txt forbids
its RSS paths and its links hide the publisher's URL, so it is not built. GDELT works without a key
but often answers "429, one request every 5 seconds". ReliefWeb's old API is shut down; the new one
needs an app name that ReliefWeb approves. Publishers' own RSS feeds work, in English, Hindi,
Bengali and Hebrew.

Local-language articles were tried on the current prompt with four synthetic articles. Gemini read
Hindi, Bengali, Assamese and Hebrew directly and gave English place names and summaries, so
geocoding and the gazetteer need no change. One defect showed up: "अब तक किसी के हताहत होने की खबर
नहीं है" ("no casualties have been reported so far") became deaths = 0. Spec 003 fixed that defect
for English only.

## Goal

`dtrack fetch` reads the sources a person lists in `sources.toml` (RSS feeds, GDELT queries, ReliefWeb
searches). It skips pages it has already seen before downloading them, and follows each site's
robots.txt. It takes the main text out of each page and records its language. Articles that mention
no hazard are not sent to the LLM. The rest are saved exactly as `dtrack ingest` saves one, in their own
language, without translation. `dtrack schedule` runs it every N minutes, one run at a time. Local-language
articles are measured with the gold set, and the Hindi false zero is fixed.

## User stories

- As a **district emergency officer**, I list the feeds of my state's papers once. The map then fills
  with the floods they report, in Hindi or Assamese, without anyone pasting articles.
- As the **person paying for Gemini**, I know a fetch never pays twice for a page, never sends
  articles that mention no disaster, and stops at a limit I set.
- As a **site owner**, the tool tells me who it is, obeys my robots.txt and doesn't hammer my server.
- As an **analyst**, I can see what each source delivered, why a page was skipped, and when a source
  last worked.
- As a **reviewer**, a Hindi article's figures are checked as well as an English one's, so the queue
  isn't filled with false "number not in the text" flags.

## Out of scope (and where it goes)

| Not in this spec | Goes to |
|---|---|
| Google News. robots.txt disallows `/rss/` for every agent, and an item's link reaches the publisher only through an undocumented Google call (design §2) | not planned (constitution rule 9) |
| Translating articles before extraction | not needed: measured (design §9) |
| PDF attachments of ReliefWeb reports; only the report's text is used | parked |
| Pages that need JavaScript, a login or a paywall. They get status `no_text` | not planned |
| Near-duplicate texts (one wire story in five papers, a few words apart). Each costs one request; spec 005 merges their reports into one event | parked: measure with real data first |
| Looking again at pages skipped as irrelevant after keywords change | parked |
| Social media (X, Facebook, Telegram channels) | not planned |
| Alerts when a new event appears | 009 |
| Windows Task Scheduler | not planned; macOS launchd and cron only |

## Supersedes

None. `dtrack ingest` and `dtrack batch` work as before, and also record the article's language (R6).

## Requirements and acceptance criteria

### R1: The sources file

- **S006-1.1** THE SYSTEM SHALL read the sources to watch from a TOML file: `DT_SOURCES`, else
  `sources.toml` in the current folder. It holds `[[rss]]` sources (`name`, `url`), `[[gdelt]]` sources
  (`name`, `query`, optional `timespan` and `max_records`), `[[reliefweb]]` sources (`name`, optional
  `query`, `countries` and `limit`), and an optional `[keywords]` table of extra hazard words per
  language code.
- **S006-1.2** IF the file is missing or is not valid TOML, or has an unknown table or key, a missing or
  empty required key, a value of the wrong type, two sources with the same name, a URL that is not http
  or https, a GDELT `max_records` outside 1–250, a ReliefWeb `limit` outside 1–1000, or a country that is
  not an ISO 3166 alpha-3 code, THEN `dtrack fetch` and `dtrack sources` SHALL exit with status 2 and a
  message that names the file, the source and the problem, and SHALL make no request.
- **S006-1.3** WHEN the user runs `dtrack sources`, THE SYSTEM SHALL print each source with its kind, what
  it watches, how many of its items have each status, when it last listed items successfully, and the
  error of its last listing if that failed. It SHALL make no network request and need no API key.

### R2: Listing new items

- **S006-2.1** WHEN the user runs `dtrack fetch`, THE SYSTEM SHALL ask every source (or only those named
  with `--source NAME`) for its items. RSS: the feed. GDELT: the DOC 2.0 API in article-list mode, newest
  first, over `timespan` (default 1 day). ReliefWeb: the v2 reports API, newest first, with each report's
  text. Each item has a URL, and where the source gives them, a title, outlet and publication date.
- **S006-2.2** IF one source can't be listed (network error, HTTP error after retries, or an answer that
  can't be parsed), THEN THE SYSTEM SHALL print and record the error and go on with the other sources.
- **S006-2.3** THE SYSTEM SHALL leave at least 5 seconds between GDELT requests, and retry a GDELT 429 or
  5xx answer up to 3 attempts in all, waiting 10 s and then 20 s.
- **S006-2.4** IF `DT_RELIEFWEB_APPNAME` is not set, THEN THE SYSTEM SHALL skip the ReliefWeb sources with a
  message saying how to request an app name, and make no ReliefWeb request.
- **S006-2.5** THE SYSTEM SHALL record each item once, by its normalised URL (S001-3.4), with the source
  that listed it first, the time and status `pending`. An item listed again, by any source, SHALL NOT be
  recorded or processed again.
- **S006-2.6** THE SYSTEM SHALL record every listing (source, time, status `ok`, `failed` or `skipped`,
  items listed, new items, error), so `dtrack sources` can report on it.

### R3: Fetching pages politely

- **S006-3.1** Before downloading a page, THE SYSTEM SHALL check its normalised URL against the stored
  articles. IF it matches one, THEN the item SHALL get status `known_url` and a link to that article, with
  no download and no LLM request.
- **S006-3.2** THE SYSTEM SHALL download a page or a feed only if the site's robots.txt allows the user
  agent. robots.txt SHALL be fetched with the tool's own user agent, at most once per site per run. A 404
  or 410 answer means everything is allowed; 401 or 403 means nothing is. Any other failure means the
  site's items are left `pending` for the next run. An item the rules forbid SHALL get status `blocked`.
- **S006-3.3** THE SYSTEM SHALL send `DT_FETCH_USER_AGENT` with every request, defaulting to the
  Nominatim user agent (S002), and SHALL leave at least 2 seconds, or the site's `Crawl-delay` if longer,
  between requests to the same site. Timeouts, 429 and 5xx answers and connection errors SHALL be retried
  as Nominatim's are (S002-1.3). A 401 or 403 answer to a page SHALL give status `blocked`.
- **S006-3.4** IF a page is not HTML, is larger than 5 MB, or answers 404 or 410, THEN the item SHALL get
  status `not_article` and nothing more is done with it.

### R4: The article's text

- **S006-4.1** THE SYSTEM SHALL take the main text of a page (without menus, comments, links to other
  stories or advertisements), and its title, date and site name, from the page's HTML. A ReliefWeb item's
  text is the report's body, and no page is downloaded.
- **S006-4.2** IF the main text is shorter than 400 characters (a paywall, a video, a cookie page), THEN
  the item SHALL get status `no_text`, and nothing SHALL be sent to the LLM.
- **S006-4.3** The article text SHALL be the title, then a blank line, then the main text, unless the main
  text already begins with the title. That text SHALL be both what is saved and what the LLM gets (S001-3.1).
- **S006-4.4** The article SHALL get the item's URL. Its title SHALL be the item's, else the page's. Its
  outlet SHALL be the source's (the feed's title, GDELT's domain, ReliefWeb's source), else the page's site
  name. Its publication date SHALL be the item's, else the page's. A date more than one day after the
  day of the fetch (UTC) SHALL NOT be used: east of Greenwich a local date runs up to a day ahead.

### R5: Only articles about hazards go to the LLM

- **S006-5.1** Before an article is sent to the LLM, THE SYSTEM SHALL look for a hazard word in its title
  and text. IF there is none, THEN the item SHALL get status `irrelevant`, its title and language are kept,
  its text is not saved, and no LLM request is made.
- **S006-5.2** THE SYSTEM SHALL have built-in hazard words in English, Hindi, Bengali, Assamese and Hebrew,
  and add the words of the sources file's `[keywords]` table. Every list is used for every article. A
  Latin-script word matches at the start of a word ("flood" matches "flooding", not "Bloodflood"); a word in
  another script matches anywhere, because Hebrew attaches prefixes and Indian languages attach suffixes.
  Text and words are compared after Unicode NFKC, case-folding and, for Devanagari, without the nukta.
- **S006-5.3** Every gold-set article that has a disaster event SHALL contain a built-in hazard word.
- **S006-5.4** WHEN a run ends, THE SYSTEM SHALL say how many irrelevant articles were in languages that have
  no hazard words, per language, so a person can add words for them.

### R6: Languages

- **S006-6.1** WHEN an article is saved (`ingest`, `batch`, `fetch`), THE SYSTEM SHALL detect the language of
  its text and store its ISO 639-1 code in `articles.language`. A text with no letters gets none.
- **S006-6.2** The article SHALL be sent to the LLM in its own language, unchanged. Nothing is translated. The
  prompt SHALL ask for every name in Latin script and the summary in English, whatever the article's language.
- **S006-6.3** The `not_in_text` check (S003-5.1) SHALL also find figures written in Devanagari or Bengali
  digits, and in Hindi, Bengali, Assamese and Hebrew number words and multipliers: `25 हजार` → 25000,
  `1.5 लाख` → 150000, `चार` → 4, `দুজনের` → 2, `আট হাজার` → 8000, `তিনিজন` → 3, `שני` → 2,
  `ושלושה` → 3.
- **S006-6.4** WHEN `dtrack review` shows the sentences that name a report's place (S003-6.3), THE SYSTEM SHALL
  also end a sentence at the danda (`।`) used in Hindi, Bengali and Assamese. IF no sentence names the place
  (the LLM gives names in Latin script, so a Hindi or Hebrew article never contains them), THEN THE SYSTEM
  SHALL show the sentences that state one of the report's figures.
- **S006-6.5** The gold set SHALL include synthetic articles in Hindi, Bengali, Assamese and Hebrew. Each
  SHALL have a case where the article says no deaths were reported, labelled null.
- **S006-6.6** **Known defect to fix and measure:** with prompt 003.1, `gemini-3.1-flash-lite` gives deaths 0
  for "अब तक किसी के हताहत होने की खबर नहीं है". With the prompt this spec ships, the recorded score (S003-8.1)
  SHALL have no false zero for deaths, and no field's accuracy SHALL be lower than prompt 003.1's, both
  recorded on the same gold set (the 17 articles of this spec).

### R7: Saving the articles

- **S006-7.1** THE SYSTEM SHALL save each relevant article exactly as `dtrack ingest` saves one (fingerprint
  check, stored LLM answers, geocoding through the cache, location, checks, merge), with its URL, title,
  outlet, publication date and language. The item SHALL then get status `ingested`, or `duplicate` when its
  text matched an article already stored, and a link to that article.
- **S006-7.2** THE SYSTEM SHALL process pending items newest first (publication date, then the time they were
  listed), and send at most `--max-articles N` articles (default 30) to the LLM in one run. Items not reached
  SHALL stay `pending` for the next run.
- **S006-7.3** IF downloading or saving one item fails, THEN THE SYSTEM SHALL record the error on it, count the
  attempt and go on. An item SHALL be tried again in later runs until it has failed 3 times, and then get
  status `gave_up`. IF 3 items in a row fail with an LLM or database error (`--stop-after N`), THEN the run
  SHALL stop and leave the rest `pending`.
- **S006-7.4** WHEN a run ends, THE SYSTEM SHALL print one line per source (listed, new, or its error), one line
  per item processed (its status and why), and a summary (items by status, LLM requests made, events saved
  and merged), and SHALL export both map layers.
- **S006-7.5** `dtrack fetch` SHALL exit with status 0 when every source was listed or skipped and no item failed,
  1 when a source or an item failed or the run stopped, 2 for a problem in the settings or the sources file, and
  130 when interrupted with Control+C. Articles saved before an interruption SHALL be kept, and an item being
  processed SHALL stay `pending`.

### R8: Running on a schedule

- **S006-8.1** WHILE a `dtrack fetch` is running, another `dtrack fetch` on the same data folder SHALL change
  nothing, print that a run is already in progress and exit with status 0. A run that ended or crashed SHALL NOT
  block the next one.
- **S006-8.2** WHEN the user runs `dtrack schedule --every MINUTES`, THE SYSTEM SHALL print the job that runs
  `dtrack fetch` every MINUTES minutes in the current folder, appending its output to `fetch.log` in the data
  folder: a launchd agent on macOS, a crontab line elsewhere. MINUTES SHALL be at least 15, or THE SYSTEM SHALL
  exit with status 2. `--max-articles` given to `dtrack schedule` SHALL be passed on to `dtrack fetch`.
- **S006-8.3** WHEN the user runs `dtrack schedule --every MINUTES --install` on macOS, THE SYSTEM SHALL write the
  agent to `~/Library/LaunchAgents` and load it, without running a fetch at once. `dtrack schedule --remove`
  SHALL unload and delete it. `dtrack schedule` alone SHALL say whether it is installed and how often it runs.
  On other systems `--install` and `--remove` SHALL exit with status 2 and print the crontab line to add or delete.
- **S006-8.4** A scheduled run SHALL need no terminal: it reads `.env` and the sources file from the folder the
  job was made in, never waits for input, and gives the full path of the Python that made the job.

### R9: The database

- **S006-9.1** WHEN the system opens a spec 005 database, THE SYSTEM SHALL upgrade it in place and keep every row.
  It adds two tables, `feed_items` (one row per page a source listed) and `source_runs` (one row per listing).
  Existing articles keep an empty language.
