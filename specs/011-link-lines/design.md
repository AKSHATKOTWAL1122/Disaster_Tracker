# Spec 011 design: links to other stories

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

```
src/disaster_tracker/
  links.py        (new)     LINK_MARKERS, is_link_line(), remove_link_lines()                R1.1
  names.py        (new)     name_key(), moved from scoring.py so checks.py can use it        R2.1
  fetch.py        (changed) link lines removed from the main text; the detail says so        R1.2, 1.3
  checks.py       (changed) link_line                                                         R2.1, 2.2
  scoring.py      (changed) extra events: runs current with high confidence                  R3.2
  evaluate.py     (changed) prints them                                                       R3.2
evaluation/gold/  one synthetic article with two link lines                                  R3.1
```

No new dependency, no table change, no prompt change.

## 2. Link lines (S011-1.1)

What the real pages showed (spec 006's 8 fetched pages, 2026-12-04):

| page | what trafilatura kept |
|---|---|
| Hindustan Times, Aero India | `Also Read: Rajnath takes stock of flood-hit areas in Lucknow, directs officials to expedite relief`, a paragraph of its own |
| Sangbad Pratidin (Bengali), two pages | `আরও পড়ুন:` alone; the linked headline was dropped, and the next line is the article's own text |
| ynet (Hebrew), four pages | none |

So a marker may stand alone, and the line after it must be kept.

The test, on a line with its spaces trimmed:

```
^[\W_]*  (marker, words separated by any spaces)  \s*  ( [:|\-–—] | end of line )
```

case-folded, and at most `MAX_LINK_LINE = 300` characters. The separator is what tells a link from a
sentence: "Related: …" is a link, "Related to this, the minister said …" is not. 300 characters is twice
a long headline; a paragraph that happens to start "Read more:" and runs on is kept.

The markers are built in, per language, for the five languages that have built-in hazard words (spec 006
R5). A language added only in `sources.toml` gets the English markers, which many Indian sites use in
every language.

## 3. Removal (S011-1.2, 1.3)

In `fetch._process`, right after the main text is known (a page's, or ReliefWeb's `listed_text`):

```
main, removed = remove_link_lines(main)
```

then the length floor, `article_text(title, main)`, the hazard-word filter and ingest, as before. Two
consequences:

- **A page whose only hazard word is in a link is `irrelevant`**, and costs no request. The Aero India
  page is one.
- **The saved article is the text sent** (spec 006 D14). The link lines are not in it. They were never
  part of the article: S006-4.1 asks for the main text without links to other stories, and this finishes
  what trafilatura started. Rule 1 keeps "the article's full original text"; the URL is kept too.

`remove_link_lines(text) -> (text, removed)` drops each link line. When it sat between two blank lines,
one of them goes with it, so the paragraphs stay separated by one blank line. Nothing else changes.

The detail: `hazard word: flood; removed 1 link line: "Also Read: Rajnath takes stock of …"`, each line
cut to 80 characters. On a page that becomes `irrelevant` or `no_text`, the same note follows that
status's detail.

## 4. The check (S011-2.1, 2.2)

For text nobody removed lines from: `ingest`, `batch`, stored articles fetched before this spec, and the
gold set.

```
link  = the text's link lines
other = its other non-blank lines
names = the event's landmark, place, district (name_key; empty ones dropped)
flag  = some name is in a link line  and  no name is in an other line
```

"In" is `name_key` containment as whole words, as the scorer and `dtrack review` compare names. Each line
is also read with possessives dropped: `name_key` removes apostrophes, so "Japan's" would be "japans" (§7). The state
and country are left out: "Uttarakhand" or "India" in the article says nothing about whether a village
in a link is the article's.

- Severity low: the event is likely not in the article at all.
- The flag's field is `place`. Message: `Kullu is named only in a link to another story ("Also Read:
  Flash flood sweeps away …"). Is this event in the article?`
- No name found anywhere (a Hindi article, Latin names): no flag. The check can't tell, and must not guess.

`name_key` moves from `scoring.py` to `names.py`: `scoring` imports `checks`, so `checks` can't import
`scoring`. `scoring.name_key` stays importable.

## 5. Scoring (S011-3.2)

`AnswerScore.extra` lists extra events by label. A new tuple, `extra_unflagged`, lists those of them that
are current (`is_current_event`) with high confidence after the checks: the ones a QGIS filter on
confidence would show (README, "Opening it in QGIS"). The summary's `extra` entries gain `unflagged: N`
runs, and `checks`: how many runs each check flagged it in. `dtrack eval` prints both:

```
extra event: delhi-heatwave-unrelated / Japan (3 of 3 runs; current and unflagged in 0; flagged link_line ×3, zero_figure ×3)
```

Older score files have neither; they are read and printed as before.

## 6. The gold article (S011-3.1)

`en-chamoli-also-read`, published Friday 2026-08-14, no dateline. A cloudburst at Ghat, Chamoli district,
"early on Thursday": 2 dead, 45 moved to a school. Between its paragraphs:

- `Also Read: Flash flood sweeps away bridge in Kullu, three tourists missing`: a current-looking
  disaster elsewhere. An extracted Kullu event must be flagged.
- `Also Read: Chamoli tourism board opens winter trek bookings`: names the real event's district, so the
  Ghat event (district Chamoli) is named outside link lines too and must not be flagged.

## 7. Measurement

**Gold set** (2026-12-05, `gemini-3.1-flash-lite` 3.1-flash-lite-05-2026, prompt 010.2 unchanged, 3 runs, 22
articles; 3 new requests, the rest reused): `2026-12-05_prompt-010.2_gold-22.json`. Field accuracy 100%,
no false zero, nothing lower than 010.2 on spec 010's 21 articles.

- The new article: Ghat right in every field and run, and no Kullu event: this model, with this prompt,
  ignores that link.
- The Delhi article's "ALSO READ: Earthquake … off Japan's coast" gives a Japan event in every run, and
  under 010.2 it is **current**, with deaths 0. Before this spec only its `zero_figure` (medium) kept it from
  being high confidence. The first version of the check missed it: `name_key` drops apostrophes, so
  "Japan's" became "japans", which doesn't contain "japan". The check now also reads each line with
  possessives dropped, and the Japan event is flagged `link_line` in all 3 runs. The Delhi article is now
  tagged `link-lines` as well.

| extra event | runs | current and unflagged | flagged |
|---|---|---|---|
| delhi-heatwave-unrelated / Japan | 3 of 3 | 0 | `link_line` ×3, `zero_figure` ×3 |

**Real pages.** On spec 006's 8 stored pages, `remove_link_lines` takes out exactly three lines: the
Lucknow link (Hindustan Times) and the two lone `আরও পড়ুন:` (Sangbad Pratidin). Nothing else changes. Without
the Lucknow line the Aero India page has no hazard word: it would be `irrelevant`, with no request. The
check, run on the stored reports, flags the Lucknow report `link_line` and nothing else.

A real `dtrack fetch --max-articles 5` into a copy of that database (2026-12-05): 29 items processed,
5 sent to the LLM. 19 Sangbad Pratidin pages lost a lone `আরও পড়ুন:`, each said in the detail. No link line
was left in the 5 articles sent (a BBC Hindi "पढ़ने का समय: 5 मिनट", reading time, is not one). GDELT
answered 429, so that run exits 1, as spec 006 does for any failed listing.

## 8. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Remove from fetched pages, flag in given text | A fetched page's main text is our extraction, and links to other stories are not the article (S006-4.1). Text a person gives is kept as given (rule 1); doubt is flagged (rule 4) |
| D2 | A marker needs a separator or the line's end | Without it, "Related to this, …" would go |
| D3 | Built-in markers | Like spec 006's number words. The check runs at `ingest` too, which doesn't read `sources.toml` |
| D4 | The check skips state and country | They are shared by an article and its links |
| D5 | No prompt change | The prompt alone flips (spec 010 §8); code doesn't |
