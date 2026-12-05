# Spec 011: Links to other stories

**Status:** Done · **Depends on:** 003, 006, 010 · **Design:** [design.md](design.md) · **Tasks:** [tasks.md](tasks.md)

## Context

News pages put links to their other stories inside an article: "Also Read: Rajnath takes stock of
flood-hit areas in Lucknow", "यह भी पढ़ें:", "আরও পড়ুন:". trafilatura removes most links, but a link
written as its own paragraph stays in the main text. Gemini then reads another story's headline as part
of the article.

Spec 006's first real fetch made a `flood, Lucknow` report, high confidence and mapped, out of that
line inside an Aero India story. Spec 010 re-extracted it with prompt 010.2, and it went from not current
(006.3) back to current: whether it lands on the map depends on prompt wording nobody aimed at it
(spec 010 design §8). No check sees it: it has no figure and no date. The gold set has one such line
(an earthquake off Japan in the Delhi heatwave article), and the model happens to mark it a past event.

So this is fixed in code, not in the prompt.

## Goal

A link line never reaches the LLM from a fetched page. In text a person gives (`ingest`, `batch`), it
stays, and an event that only a link line names is flagged for review.

## User stories

- As a person reading the map, I want no event that comes from another story's headline, so that a
  flood dot means a flood the article reports.
- As a person ingesting text by hand, I want my text kept as I gave it, and an event that only a link
  names flagged, so that I decide.

## Out of scope

| Item | Where |
|---|---|
| Removing link lines from text a person gives | Not planned: that text is kept as given (rule 1); it is flagged instead (R2) |
| Link markers in more languages, or set in `sources.toml` | Later, with the languages: like the number words of spec 006, they are built in |
| Names in another script than the article's (Latin names of a Hindi article) | Not checked: the names can't be found in the text, so no flag (S011-2.2). Fetched pages lose the line anyway |
| A link inside a paragraph, not on a line of its own | Not planned: rare on the pages seen; the check reads whole lines |
| Running the checks again on stored reports without a new answer | Later: `dtrack reextract` re-checks only what it re-extracts |

**Supersedes:** none. S006-4.1 ("the main text, without … links to other stories") is what R1 completes.

## Acceptance criteria

### R1: Link lines removed from fetched pages

- **S011-1.1** A *link line* is a line of at most 300 characters that starts, after any spaces, bullets or
  symbols, with a link marker followed by a colon, a dash, a vertical bar or nothing. The markers, in any
  case: English `Also Read`, `Read Also`, `Read More`, `See Also`, `Also Watch`, `Also See`, `Must Read`,
  `Related`; Hindi `यह भी पढ़ें`, `ये भी पढ़ें`, `इसे भी पढ़ें`, `यह भी देखें`; Bengali `আরও পড়ুন`,
  `আরো পড়ুন`, `আরও দেখুন`; Assamese `লগতে পঢ়ক`, `আৰু পঢ়ক`; Hebrew `קראו עוד`, `קראו גם`, `עוד בנושא`.
- **S011-1.2** WHEN `dtrack fetch` takes an article's main text (a page's, or a ReliefWeb report's body),
  THE SYSTEM SHALL remove every link line before the length floor (S006-4.2), the hazard-word filter
  (S006-5.1) and the LLM. Every other line SHALL be kept unchanged, including the line after a marker
  that stands alone. The article saved SHALL be the text sent (S006-4.3).
- **S011-1.3** WHEN link lines were removed, the item's `detail` (`dtrack sources`, `feed_items`) SHALL say
  how many and quote them, so a person can see what was not sent.

### R2: Link lines in given text flagged

- **S011-2.1** IF an event's landmark, place or district appears in its article's text on a link line and
  none of them appears on any other line, THEN THE SYSTEM SHALL flag it `link_line`, with low confidence,
  so it goes to the review queue (S003-6.2). Names are compared as whole words, ignoring case and
  punctuation. This runs wherever the checks run: `ingest`, `batch`, `fetch`, `reextract`, `eval`.
- **S011-2.2** An event none of whose names appear in the text at all, and an event also named outside
  link lines, SHALL NOT get this flag.

### R3: Measured

- **S011-3.1** The gold set SHALL include a synthetic article with a real event and two link lines: one
  naming a current-looking disaster elsewhere, one naming the real event's district.
- **S011-3.2** A score file (S003-4.4) SHALL record, for each extra event, in how many runs it was current
  with high confidence: on the map with no flag. With the shipped prompt, the recorded score (S003-8.1)
  SHALL have none, and no field's accuracy lower than prompt 010.2's on spec 010's 21 articles. No gold
  event SHALL be flagged `link_line`.
