# How we build: spec-driven development

Every feature starts as a written spec. No feature code is written without one.

- [constitution.md](constitution.md): the rules every spec must follow.
- [roadmap.md](roadmap.md): the specs in build order, with status.

## A spec is a folder: `specs/NNN-short-name/`

| File | Answers | Contains |
|---|---|---|
| `requirements.md` | What, and why? | Context, user stories, numbered acceptance criteria, out-of-scope list |
| `design.md` | How? | Modules, data model changes, interfaces, decisions and their reasons |
| `tasks.md` | In what order? | A checklist; each task names the criteria it satisfies |

## Acceptance criteria (ACs)

- Written as **WHEN / IF … THE SYSTEM SHALL …** so each one can be tested.
- IDs look like **`S001-2.3`**: spec 001, requirement 2, criterion 3. IDs are never reused
  or renumbered. A dropped criterion is marked *withdrawn*, not deleted.
- Every AC is checked by at least one test whose docstring contains its ID.
  `tests/test_spec_coverage.py` fails the build if any AC in any spec has no test.

## Lifecycle of a spec

```
Draft ──► Building ──► Done
```

1. **Draft**: write requirements, design and tasks.
2. **Building**: work through `tasks.md` in order and tick each task when its tests pass.
3. **Done**: the full test suite passes, every AC has a test, and the *Verification* section
   at the bottom of `tasks.md` records what was run and what it showed.
4. One git commit per spec (spec documents, code and tests together).

The build pauses after each spec for review before the next one starts.

## Changing behaviour a finished spec defined

Don't rewrite a Done spec to describe new behaviour. Write a new spec, and in its
requirements list the old AC IDs it **supersedes**. Mark those ACs in the old spec as
`(superseded by S00X-…)` and leave their text alone. Tests for superseded ACs move to
the new IDs.

## Correcting a finished spec

Some changes don't alter any acceptance criterion: a fact in the design turns out to be wrong,
or a default value changes. These go in an **Amendments** section at the end of the spec's
`design.md`, numbered A1, A2, and so on. Each one says what was wrong, gives the evidence, and
lists what changed. The wrong text stays visible, struck through, with a link to the amendment.
Changes to the constitution are logged the same way, in its own Amendments table.

## Running the checks

```bash
uv run pytest              # all offline tests, including the spec coverage check
uv run pytest -m live      # optional: real Gemini + Nominatim calls (needs GOOGLE_API_KEY)
uv run ruff check .        # lint
```
