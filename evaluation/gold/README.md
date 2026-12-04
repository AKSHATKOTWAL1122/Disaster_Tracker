# Gold set

Articles with hand-written expected answers. `dtrack eval` scores the LLM against them
(spec 003, [design §7](../../specs/003-accuracy-harness/design.md#7-gold-set-r2)).

**These articles are synthetic.** They were written for this project, and each one tests one or
two extraction rules (its `covers` tags and `note` say which). They name real places but describe
no real event. Real news text belongs to its publisher and this repository is public, so real
articles go in a private gold set under `data/` (git-ignored): `dtrack eval --gold data/gold`.

## Format

Each article is two files with the same name:

- `NAME.txt`: the article, exactly as the LLM gets it after the date line.
- `NAME.json`: the labels.

```json
{
  "source": "synthetic",
  "note": "What this article tests.",
  "published": "2025-07-04",
  "covers": ["multi-event", "null-not-zero"],
  "events": [
    {"label": "Morigaon", "event_type": "flood", "place": ["Morigaon", null], "district": "Morigaon",
     "state": "Assam", "country_code": "in", "date": ["2025-07-04", "2025-07"],
     "deaths": null, "displaced": 8500, "shelters_damaged": null, "is_current_event": true}
  ]
}
```

- Scored fields: `event_type`, `landmark`, `place`, `district`, `state`, `country_code`, `date`,
  `deaths`, `displaced`, `shelters_damaged`, `is_current_event`. A field left out is not scored.
- A list means "any of these is right". `null` means "not reported" and only matches `null`.
- Place names are compared ignoring case, punctuation and spacing. An answer that contains the
  gold name as whole words is right: `Dhemaji district` for `Dhemaji`.
- `published` is sent to the LLM on a line before the text (spec 010), as `dtrack fetch` sends a page's
  date, and the date checks use it. Articles tagged `relative-date` have no dateline and need it.
- Unknown keys are refused, so a typo can't quietly stop a field being scored.

Changing any text or label changes the gold set's fingerprint. The test suite then asks for a new
recorded score (`uv run dtrack eval`). Answers already in the log are reused, so this costs nothing
if the prompt and model are unchanged.
