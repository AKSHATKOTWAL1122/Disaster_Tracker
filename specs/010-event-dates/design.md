# Spec 010 design: event dates from the publication date

**Requirements:** [requirements.md](requirements.md) · **Tasks:** [tasks.md](tasks.md)

## 1. Layout

```
src/disaster_tracker/
  extract.py      (changed) DATE_LINE, request_text(); extract(text, published_on); prompt 010.2   R1.1, 1.2, 1.4, R2.1
  schema.py       (changed) the date and deaths fields' descriptions                          R2.1, R2.3
  llm_calls.py    (changed) the stored-answer key and the log include published_on              R1.3
  evaluate.py     (changed) gold `published` is sent; stored eval answers matched on it         R1.3
  pipeline.py     (changed) the article's publication date to the extractor                    R1.1
  reextract.py    (changed) the stored publication date to the extractor                       R5.1
  checks.py       (changed) old_date                                                           R3.1
  feeds.py        (changed) an entry's date at its own UTC offset                              R4.1
  models.py       (changed) LLMCall.published_on; migration 0007                                R5.2
evaluation/gold/  four synthetic articles without datelines                                    R2.2
```

No new dependency.

## 2. The request

`GeminiExtractor.extract(text, published_on=None)` sends `[("system", SYSTEM_PROMPT), ("human",
request_text(text, published_on))]`:

```
Published: Friday, 2026-12-04

<the article text, unchanged>
```

- **Why the human message, not the system prompt.** The system prompt is the same for every request
  and is what the prompt fingerprint describes. The date is data about this article, like its text.
- **The weekday is written out**, in English from a fixed list (not `strftime`, which follows the
  locale). "On Friday" then needs no calendar arithmetic from the model.
- **No date, no line** (S010-1.2). Sending the save date instead would date a pasted old article today.
- `DATE_LINE` is part of `prompt_fingerprint()`'s input (S010-1.4).

The `Extractor` protocol becomes `extract(self, text: str, published_on: date | None = None)`. Fakes in
the tests take the keyword and record it.

## 3. Stored answers (S010-1.3)

A stored answer was keyed by (text fingerprint, model asked for, prompt version). An answer to
"Published: Friday, 2026-12-04" is wrong for the same text published a year later, or with a corrected
`--published`, so the key gains the publication date: a new column `llm_calls.published_on` (Date,
nullable), migration `0007`. NULL matches only NULL (`IS NULL`, not `= NULL`; written per case so it is
plain SQL on both SQLite and PostgreSQL, rule 12).

`llm_calls.input_text` becomes the exact human message, date line included: the log records what was
sent (S002-2.1). `article_fingerprint` stays the fingerprint of the article text, so the article and its
calls still join.

Rows logged before this spec have `published_on` NULL and an older prompt version; they are never reused
by prompt 010.x anyway.

## 4. The prompt (S010-2.1)

Spec 003 and 006 found that `gemini-3.1-flash-lite` follows a rule best when it sits on the field it is
about. So the rule goes on `date`:

> Date the event happened as YYYY-MM-DD. Use YYYY-MM if only month is known. None if unknown.
> 'Today', 'yesterday', 'last night', weekdays and dates without a year count from the publication date
> given before the article. Never guess a year.

Measured on the whole gold set, 3 runs, against prompt 006.3 on the same set (S010-2.3). Drafts and
results are in §8.

The new gold articles found one more false zero, not about dates: the Hebrew "על נפגעים לא דווח" ("no
casualties were reported") became deaths 0 under prompt 006.3 too, in an article where the other event's
hikers were rescued. Prompt 006.3 handles the same sentence in the Negev article. S010-2.3 asks for no
false zero, so prompt 010.2 adds one sentence to `deaths`, written as the kind of statement and not the
gold sentence:

> A sentence that no casualties or injuries were reported is about the reports, not a count: None, even
> when everyone named in the article is safe.

## 5. The old-date check (S010-3.1)

`is_current_event` is described to the model as "happening now or in the last few weeks". An event marked
current but dated more than `MAX_CURRENT_AGE = 30` days before the reference date (publication date, else
the save date, as for `future_date`) contradicts itself: most likely a guessed year.

- Severity low, like `future_date`: a wrong date moves the event in time and breaks merging.
- A month-only date `YYYY-MM` counts from the month's last day, so "landslides in August" in an article
  of 8 September is not flagged.
- Past events (`is_current_event` false) are never flagged: an anniversary is old on purpose.
- `Checkable` gains `is_current_event`. A stored report's event (`report_as_event`) already carries it.

30 days: "the last few weeks" generously. A wrong year is hundreds of days off; a month-long flood
reported at its end still passes.

## 6. Feed dates (S010-4.1)

feedparser's `published_parsed` is converted to UTC. An Indian article published at 01:30 IST on 5 December
is 20:00 UTC on 4 December, so "today" would be dated the 4th. The raw `published` (or `updated`) string
is read instead:

1. RFC 822 (RSS): `email.utils.parsedate_to_datetime`. With an offset, the date at that offset; with
   `-0000` (offset unknown), the date as written.
2. ISO 8601 (Atom): `datetime.fromisoformat`, the date as written (which is the date at its offset).
3. Anything else: feedparser's parsed date (UTC), as before.

This corrects spec 006's design §5 ("dates as UTC"): see its amendment A1.

## 7. The gold articles (S010-2.2)

No dateline, no year for the events, `published` set. Synthetic, real places:

| article | language | published | what it tests |
|---|---|---|---|
| `wayanad-weekdays` | English | Fri 2026-07-31 | "on Wednesday night", "on Thursday", "today" |
| `cuddalore-new-year` | English | Sat 2027-01-02 | "on 29 December" (the previous year), "on New Year's Day" |
| `he-galilee-last-night` | Hebrew | Fri 2026-11-20 | "אמש" (last night), "היום" (today) |
| `hi-gonda-weekday` | Hindi | Thu 2026-09-10 | "मंगलवार देर रात" (late on Tuesday), "आज" (today) |

"Last night" accepts the day before and the day itself: an article published after midnight means the
same night. Every other date has one right answer.

## 8. Measurement

`gemini-3.1-flash-lite` (3.1-flash-lite-05-2026), 2026-12-05, 3 runs per article.

**The gold set was corrected before the baseline.** The first baseline run (prompt 006.3, 21 articles)
showed three mistakes in the new gold articles, none about dates: the Nahal Amud event had no place or
landmark label, so it could never match; a sentence about the Gadilam river still above the danger mark
was a second Cuddalore event the labels didn't have; "a relief camp at the government school in Meppadi"
was read as a second Meppadi event. The labels were added and the two sentences shortened, and 006.3 was
measured again on the final texts (6 new requests; the other answers were reused). Nothing about the
prompt changed in between.

| prompt | change | relative dates right | false zeros | field accuracy | what else moved |
|---|---|---|---|---|---|
| 006.3 | baseline, no date sent (`2026-12-05_prompt-006.3_gold-21.json`) | 0 of 9, every run: years 2024 and 2025 (e.g. Cuddalore 2024-12-29 for 2026-12-29) | 3: Hebrew Safed ×3 | 97.3% (date 76.3%) | |
| 010.1 draft | the date line; the `date` description of §4. The 4 relative-date articles only (12 requests) | 9 of 9, every run | 3: Hebrew Safed ×3, still | 98.8% on those 4 | |
| 010.2 draft | 010.1 plus the `deaths` sentence of §4. Hebrew article only (3 requests) | 2 of 2 | 0 | 100% | |
| **010.2** | the same, all 21 articles (`2026-12-05_prompt-010.2.json`) | **9 of 9, every run** | **0** | **100%** | nothing went from right to wrong; every run identical. The one extra event is still the Japan heat in the Delhi article (also under 006.3) |

"Last night" (Nahal Amud) came back as the night before, 2026-11-19, and "late on Tuesday" (Karnailganj)
as Tuesday, 2026-09-08: both accepted (§7). The 17 dated articles were unchanged: their datelines win.

Prompt 010.2 is shipped. The two drafts' answers stay in `llm_calls`; their score files were not
committed.

**Real pages** (S010-5.1). `dtrack reextract` on spec 006's scratch database of 8 fetched pages (all
published 2026-12-04), prompt 010.2:

| article | event dates before (006.3, no date sent) | after |
|---|---|---|
| Hebrew, Sarov nuclear site incident | 2024-08-15 | 2026-12-03 |
| Hebrew, the same incident, another article | 2025-05-22 | 2026-12-03 |
| Hebrew, heavy snow on Hermon, rain in the north | 2024-12-06 (10 events) | 2026-12-04 |
| Hebrew, first snow on Hermon | 2026-12-04 | 2026-12-04 |
| Bengali, Tiruparankundram and Tiruvannamalai | 2023-11-28, 2023-12-01 | 2026-11-28, 2026-12-04 |
| Bengali, Guruvayur explosion | 2024-11-22 | 2026-12-04 |

The two Sarov articles now merge into one event (spec 005). The two Hermon stories still don't: one calls
the rain `flood`, the other `storm`, and spec 005 merges only within a hazard family. That is the second
cause spec 006 recorded; it stays parked in the roadmap. No `old_date` flag after re-extraction: no date
is far from its article any more.

One change went the wrong way. The Aero India article's link line "Also Read: Rajnath takes stock of
flood-hit areas in Lucknow…" (another story's headline, the roadmap's parked "Also Read" defect) gave a
`flood, Lucknow` report, undated, that 006.3 had marked not current; 010.2 marks it current, so it is
mapped at high confidence. No check sees it: it has no date to be old. The gold set has the same kind of
line (the Japan headline in the Delhi article) and it did not move, so the score can't show this. It
stays with the parked item, which now notes that it flips with unrelated prompt wording.

## 9. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | The date in the human message, with its weekday | Data, not instructions; the fingerprint keeps describing the instructions (§2) |
| D2 | No date when the publication date is unknown | The save date would date a pasted old article today |
| D3 | The publication date in the stored-answer key | An answer depends on it (§3). Rule 7 still holds: the same request is never paid twice |
| D4 | `old_date` at 30 days, low confidence, current events only | §5. Flag, don't drop (rule 4) |
| D5 | Feed dates at the publisher's offset | "Today" means the publisher's today (§6) |
| D6 | Spec number 010 | 007–009 are named in Done specs; renumbering them would rewrite those specs |
| D7 | Fix the Hebrew false zero here, not in a later spec | S010-2.3 measures on the new gold set, and rule 2 holds for every article in it. One sentence on `deaths`, measured (§4, §8) |
