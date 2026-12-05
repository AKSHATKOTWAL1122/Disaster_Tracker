# Spec 011 tasks

**Requirements:** [requirements.md](requirements.md) · **Design:** [design.md](design.md)

Each task is done when its tests pass. The criteria a task satisfies are in brackets.

- [x] **T1 Link lines**: `links.py`, markers, `is_link_line`, `remove_link_lines`. [S011-1.1]
- [x] **T2 Removal in fetch**, and the detail. [S011-1.2, 1.3]
- [x] **T3 The check**: `names.py`, `link_line`. [S011-2.1, 2.2]
- [x] **T4 Scoring**: extra events current and unflagged, in the score file and the printout. [S011-3.2]
- [x] **T5 Gold article; score recorded on the new gold set.** [S011-3.1, 3.2]
- [x] **T6 Verify**: full suite, lint, mutations, the 8 real pages of spec 006, a small real `dtrack fetch`
  in a scratch database, live tests, README, roadmap, then commit.

## Verification (2026-12-05)

- **Tests**: 662 offline tests pass; `ruff check` clean. Every S011 criterion is named by a test
  (`tests/test_links.py`, and `test_recorded_scores`).
- **Mutations**: 21 faults put into the spec 011 code one at a time (no separator needed, no length cap,
  no bullets before a marker, no NFC, case-sensitive, no Bengali markers, a blank line too many, the line
  after a lone marker dropped, fetch removing nothing, no note, lines not cut, `link_line` medium, the check
  never run, possessives not handled, names found elsewhere ignored, the state compared, the landmark
  ignored, the unflagged count ignoring confidence or currency, extra checks not recorded or not printed).
  All 21 are caught. The first run caught 19: the length-cap test built its long line from the constant
  itself, and no test had a lone marker after a blank line with the article going on below it. Both tests
  were fixed.
- **Accuracy**: prompt 010.2 on the 22-article gold set, 3 runs: 100% field accuracy, no extra event
  current and unflagged, the Japan link event flagged `link_line` in every run (design §7).
- **Real pages**: the 8 stored pages of spec 006, and a real `dtrack fetch` of 29 new items into a scratch
  copy (design §7).
- **Live** (`pytest -m live`): 7 pass; GDELT skipped (429), as that test does.
