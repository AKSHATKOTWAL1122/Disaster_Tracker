"""Many articles in one command (spec 002, R7; design §6).

    read_items(paths)   .txt / .jsonl / folders  ->  BatchItems (bad lines become items with a problem)
    run_batch(items)    ingest each one; carry on after a failure; stop after N failures in a row

The CLI (`dtrack batch`) prints each item as it finishes and the summary at the end.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

from disaster_tracker.pipeline import ArticleMeta, EmptyArticleError, IngestResult
from disaster_tracker.retry import describe

JSONL_FIELDS = ("text", "url", "title", "outlet", "published")
FOLDER_SUFFIXES = (".txt", ".jsonl")
DEFAULT_STOP_AFTER = 3


@dataclass(frozen=True)
class BatchItem:
    label: str                            # "file.txt" or "file.jsonl:3"
    text: str | None = None
    meta: ArticleMeta = ArticleMeta()
    problem: str | None = None            # set when the input itself is unusable


class BadInput(ValueError):
    """The article can't be processed because of its input, not because a service failed."""


# ------------------------------------------------------------------------- reading ----

def read_items(paths: list[Path]) -> Iterator[BatchItem]:
    """Every article in `paths`, in order. A folder gives its .txt and .jsonl files by name (S002-7.1)."""
    for path in paths:
        if path.is_dir():
            for child in sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in FOLDER_SUFFIXES):
                yield from _read_file(child)
        else:
            yield from _read_file(path)


def _read_file(path: Path) -> Iterator[BatchItem]:
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        yield BatchItem(str(path), problem=f"can't read the file ({err})")
        return
    if path.suffix.lower() != ".jsonl":
        yield BatchItem(str(path), text=content)
        return
    for number, line in enumerate(content.splitlines(), start=1):
        if line.strip():
            yield _parse_line(f"{path}:{number}", line)


def _parse_line(label: str, line: str) -> BatchItem:
    """One JSON Lines record. Unknown fields are refused, so a typo can't silently drop a value."""
    try:
        record = json.loads(line)
    except json.JSONDecodeError as err:
        return BatchItem(label, problem=f"not valid JSON ({err.msg}, column {err.colno})")
    if not isinstance(record, dict):
        return BatchItem(label, problem="each line must be a JSON object")
    if unknown := sorted(set(record) - set(JSONL_FIELDS)):
        return BatchItem(label, problem=f"unknown field {', '.join(map(repr, unknown))} "
                                        f"(allowed: {', '.join(JSONL_FIELDS)})")
    if not isinstance(record.get("text"), str):
        return BatchItem(label, problem="'text' is missing or is not a string")
    for name in ("url", "title", "outlet", "published"):
        if record.get(name) is not None and not isinstance(record[name], str):
            return BatchItem(label, problem=f"'{name}' must be a string")
    published = None
    if record.get("published"):
        try:
            published = date.fromisoformat(record["published"])
        except ValueError:
            return BatchItem(label, problem=f"'published' must be YYYY-MM-DD, got {record['published']!r}")
    meta = ArticleMeta(url=record.get("url"), title=record.get("title"), outlet=record.get("outlet"),
                       published_on=published)
    return BatchItem(label, text=record["text"], meta=meta)


# ------------------------------------------------------------------------- running ----

Status = Literal["saved", "duplicate", "bad_input", "failed"]


@dataclass(frozen=True)
class ItemResult:
    number: int                           # 1-based position in the batch
    total: int
    item: BatchItem
    status: Status
    result: IngestResult | None = None
    error: str | None = None

    @property
    def mapped(self) -> int:
        """Events that will show on the map: current and geocoded."""
        if self.result is None:
            return 0
        return sum(1 for o in self.result.outcomes if o.geocode.match and o.event.is_current_event)


@dataclass
class BatchSummary:
    total: int = 0
    saved: int = 0
    events: int = 0
    mapped: int = 0
    duplicates: int = 0
    failed: int = 0
    not_attempted: int = 0
    stopped: bool = False                 # too many failures in a row (S002-7.3)
    interrupted: bool = False             # Control+C (S002-7.5)
    warnings: list[str] = field(default_factory=list)    # each distinct one once (S002-4.3)

    @property
    def all_done(self) -> bool:
        """True when every article was saved or already processed (exit status 0, S002-7.4)."""
        return self.failed == 0 and self.not_attempted == 0


def run_batch(
    items: list[BatchItem],
    ingest: Callable[[BatchItem], IngestResult],
    *,
    stop_after: int = DEFAULT_STOP_AFTER,
    on_item: Callable[[ItemResult], None] = lambda _result: None,
    on_warning: Callable[[str], None] = lambda _warning: None,
) -> BatchSummary:
    """Ingest each item in turn. One failure doesn't stop the rest (S002-7.2); `stop_after` failures in a row do."""
    summary = BatchSummary(total=len(items))
    in_a_row = 0
    for number, item in enumerate(items, start=1):
        if in_a_row >= stop_after:
            summary.stopped = True
            summary.not_attempted = len(items) - number + 1
            break
        try:
            if item.problem is not None:
                raise BadInput(item.problem)
            result = ingest(item)
        except KeyboardInterrupt:
            # This article's transaction rolled back; its LLM answer, if any, is already logged.
            summary.interrupted = True
            summary.not_attempted = len(items) - number + 1
            break
        except (BadInput, EmptyArticleError) as err:
            summary.failed += 1               # bad input doesn't count towards stopping (S002-7.3)
            on_item(ItemResult(number, len(items), item, "bad_input", error=str(err)))
            continue
        except Exception as err:
            summary.failed += 1
            in_a_row += 1
            on_item(ItemResult(number, len(items), item, "failed", error=describe(err)))
            continue

        in_a_row = 0
        for warning in result.warnings:
            if warning not in summary.warnings:
                summary.warnings.append(warning)
                on_warning(warning)
        if result.duplicate:
            summary.duplicates += 1
            done = ItemResult(number, len(items), item, "duplicate", result)
        else:
            done = ItemResult(number, len(items), item, "saved", result)
            summary.saved += 1
            summary.events += len(result.outcomes)
            summary.mapped += done.mapped
        on_item(done)
    return summary
