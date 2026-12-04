"""Spec 002, R7 (and R4.3): many articles in one command."""

import json
from datetime import date
from pathlib import Path

from sqlalchemy import func, select

from conftest import ASSAM_EVENTS, ASSAM_HITS, ASSAM_TEXT, FakeExtractor, FakeSearch, Sleeps, make_event
from disaster_tracker.batch import BatchItem, read_items, run_batch
from disaster_tracker.cli import EXIT_FAILED, EXIT_INTERRUPTED, EXIT_OK, main
from disaster_tracker.extract import Extraction
from disaster_tracker.pipeline import ArticleMeta, IngestResult

GEOJSON = Path("data") / "disaster_events.geojson"


class PickyExtractor(FakeExtractor):
    """Raises for texts containing a marker word, answers the rest like FakeExtractor."""

    def __init__(self, events, failures: dict[str, BaseException], **kwargs):
        super().__init__(events, **kwargs)
        self.failures = failures

    def extract(self, text: str, published_on=None) -> Extraction:
        self.calls.append(text)
        for marker, error in self.failures.items():
            if marker in text:
                raise error
        return Extraction(events=list(self.events), model=self.model)


def run(argv, extractor=None, search=None):
    return main(argv, extractor=extractor or FakeExtractor(ASSAM_EVENTS), search=search or FakeSearch(ASSAM_HITS),
                sleep=Sleeps())


def write_jsonl(path: Path, *records) -> Path:
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def article_count() -> int:
    from disaster_tracker.config import load_settings
    from disaster_tracker.db import make_engine
    from disaster_tracker.models import Article

    engine = make_engine(load_settings().database_url)
    with engine.connect() as c:
        return c.scalar(select(func.count()).select_from(Article.__table__))


# ------------------------------------------------------------------------ reading ----

def test_articles_come_from_text_files_jsonl_lines_and_folders(tmp_path):
    """S002-7.1: a .jsonl line per article with its metadata; a folder's .txt and .jsonl files by name; any other
    file is one plain-text article."""
    folder = tmp_path / "news"
    (folder / "sub").mkdir(parents=True)
    (folder / "b_floods.txt").write_text("Floods in Dhemaji.", encoding="utf-8")
    write_jsonl(folder / "a_wire.jsonl",
                {"text": "Landslide near Haflong.", "url": "https://news.example/h", "title": "Haflong",
                 "outlet": "Example News", "published": "2025-07-03"},
                "",
                {"text": "Brahmaputra rises."})
    (folder / "notes.md").write_text("ignored in a folder", encoding="utf-8")
    (folder / "sub" / "c.txt").write_text("subfolders are not read", encoding="utf-8")
    loose = tmp_path / "loose.md"
    loose.write_text("A storm hit Puri.", encoding="utf-8")

    items = list(read_items([folder, loose]))
    assert [(Path(i.label).name, i.text) for i in items] == [
        ("a_wire.jsonl:1", "Landslide near Haflong."), ("a_wire.jsonl:3", "Brahmaputra rises."),
        ("b_floods.txt", "Floods in Dhemaji."), ("loose.md", "A storm hit Puri.")]
    assert items[0].meta == ArticleMeta(url="https://news.example/h", title="Haflong", outlet="Example News",
                                        published_on=date(2025, 7, 3))
    assert items[1].meta == ArticleMeta()
    assert all(i.problem is None for i in items)


def test_bad_lines_become_items_with_a_reason(tmp_path):
    """S002-7.2: bad JSON, an unknown field, a bad date or a missing text is reported with its file and line."""
    path = write_jsonl(tmp_path / "bad.jsonl",
                       "{not json",
                       {"text": "x", "pubished": "2025-07-03"},
                       {"text": "x", "published": "3 July 2025"},
                       {"url": "https://news.example/no-text"},
                       '["a list"]')
    problems = {Path(i.label).name: i.problem for i in read_items([path])}
    assert problems["bad.jsonl:1"].startswith("not valid JSON")
    assert problems["bad.jsonl:2"] == ("unknown field 'pubished' (allowed: text, url, title, outlet, published)")
    assert problems["bad.jsonl:3"] == "'published' must be YYYY-MM-DD, got '3 July 2025'"
    assert problems["bad.jsonl:4"] == "'text' is missing or is not a string"
    assert problems["bad.jsonl:5"] == "each line must be a JSON object"


# ------------------------------------------------------------------------ running ----

def test_one_bad_article_does_not_stop_the_others(tmp_path, capsys):
    """S002-7.2: bad input, empty text and an LLM failure are each reported with file and line; the rest are saved."""
    path = write_jsonl(tmp_path / "mixed.jsonl",
                       {"text": "Article one about floods."},
                       {"text": "x", "pubished": "2025-07-03"},
                       {"text": "   "},
                       {"text": "Article four BROKEN."},
                       {"text": "Article five about floods."})
    extractor = PickyExtractor(ASSAM_EVENTS, {"BROKEN": ValueError("Gemini returned nonsense")})
    assert run(["batch", str(path)], extractor=extractor) == EXIT_FAILED
    out = capsys.readouterr().out
    assert f"[2/5] {path}:2: skipped, bad input: unknown field 'pubished'" in out
    assert f"[3/5] {path}:3: skipped, bad input: the article text is empty" in out
    assert f"[4/5] {path}:4: FAILED: ValueError: Gemini returned nonsense (gave up after 1 attempt)" in out
    assert f"[5/5] {path}:5: saved as article #2, 3 event(s), 3 mapped" in out
    assert article_count() == 2


def test_three_failures_in_a_row_stop_the_batch():
    """S002-7.3: after 3 LLM or database failures in a row the rest are not attempted; bad input doesn't count,
    and a success resets the count."""
    def ingest(item: BatchItem) -> IngestResult:
        if item.text == "ok":
            return IngestResult(article_id=1, duplicate=False)
        raise TimeoutError("quota spent")

    texts = ["fail", "fail", "ok", "fail", "bad", "fail", "fail", "never", "never"]
    items = [BatchItem(f"item{n}", text=t, problem="bad" if t == "bad" else None) for n, t in enumerate(texts, 1)]
    seen = []
    summary = run_batch(items, ingest, stop_after=3, on_item=lambda r: seen.append(r.item.label))
    assert seen == ["item1", "item2", "item3", "item4", "item5", "item6", "item7"]
    assert summary.stopped and summary.not_attempted == 2
    assert (summary.saved, summary.failed) == (1, 6)


def test_the_cli_says_why_it_stopped(tmp_path, capsys):
    """S002-7.3: `--stop-after 2` stops after two failures in a row and tells the user how to resume."""
    path = write_jsonl(tmp_path / "a.jsonl", *({"text": f"Article {n} QUOTA"} for n in range(5)))
    extractor = PickyExtractor(ASSAM_EVENTS, {"QUOTA": ValueError("429 RESOURCE_EXHAUSTED")})
    assert run(["batch", str(path), "--stop-after", "2"], extractor=extractor) == EXIT_FAILED
    captured = capsys.readouterr()
    assert "5 article(s): 0 saved (0 event(s), 0 mapped), 0 already processed, 2 failed, 3 not attempted." in (
        captured.out)
    assert "Stopped after 2 failures in a row" in captured.err
    assert len(extractor.calls) == 2


def test_the_summary_the_map_and_the_exit_status(tmp_path, capsys):
    """S002-7.4: GeoJSON once at the end, a summary of saved/duplicate/failed/not attempted; exit 0 only when every
    article was saved or already processed."""
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "1.txt").write_text(ASSAM_TEXT, encoding="utf-8")
    (folder / "2.txt").write_text("Another flood story, same events.", encoding="utf-8")

    assert run(["batch", str(folder)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "2 article(s): 2 saved (6 event(s), 6 mapped), 0 already processed, 0 failed, 0 not attempted." in out
    # Spec 005: the second article reports the same three events, so its reports join the first's events.
    assert len(json.loads(GEOJSON.read_text())["features"]) == 3

    extractor = FakeExtractor(ASSAM_EVENTS)
    assert run(["batch", str(folder)], extractor=extractor) == EXIT_OK          # all duplicates: still success
    out = capsys.readouterr().out
    assert "already processed (article #1)" in out
    assert "2 article(s): 0 saved (0 event(s), 0 mapped), 2 already processed, 0 failed" in out
    assert extractor.calls == []


def test_control_c_keeps_what_was_saved_and_a_rerun_finishes_for_free(tmp_path, capsys):
    """S002-7.5: Control+C during the 2nd article: the 1st stays saved, the map is exported, the summary printed,
    exit 130. Running again skips the 1st and reuses the 2nd's LLM answer."""
    path = write_jsonl(tmp_path / "a.jsonl", {"text": "First article, Dhemaji."}, {"text": "Second article, Haflong."},
                       {"text": "Third article, Dhemaji again."})

    class PlaceFromText(FakeExtractor):
        def extract(self, text, published_on=None):
            self.calls.append(text)
            place = "Haflong" if "Haflong" in text else "Dhemaji"
            return Extraction(events=[make_event(place=place, district=None, state=None)], model=self.model)

    class InterruptAtHaflong(FakeSearch):
        def __call__(self, query, country_code):
            if query == "Haflong":
                raise KeyboardInterrupt            # the user presses Control+C while article 2 is geocoded
            return super().__call__(query, country_code)

    extractor = PlaceFromText([])
    assert run(["batch", str(path)], extractor=extractor, search=InterruptAtHaflong(ASSAM_HITS)) == EXIT_INTERRUPTED
    captured = capsys.readouterr()
    assert "3 article(s): 1 saved (1 event(s), 1 mapped), 0 already processed, 0 failed, 2 not attempted." in (
        captured.out)
    assert "Interrupted. Articles already saved are kept." in captured.err
    assert len(json.loads(GEOJSON.read_text())["features"]) == 1
    assert article_count() == 1 and len(extractor.calls) == 2

    assert run(["batch", str(path)], extractor=extractor, search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    out = capsys.readouterr().out
    assert "[1/3]" in out and "already processed (article #1)" in out
    assert "saved as article #2, 1 event(s), 1 mapped (stored LLM answer, no request)" in out
    assert len(extractor.calls) == 3                   # the second run asked only about article 3


# ------------------------------------------------------------------- R4.3 warnings ----

def test_each_distinct_warning_is_printed_once_and_nothing_stops(tmp_path, capsys):
    """S002-4.3: warnings go to standard error, once per batch; every article is still processed."""
    path = write_jsonl(tmp_path / "a.jsonl", *({"text": f"Flood article {n}."} for n in range(3)))
    extractor = FakeExtractor(ASSAM_EVENTS, model="gemini-3.5-flash-lite")     # not the configured model
    assert run(["batch", str(path)], extractor=extractor) == EXIT_OK
    captured = capsys.readouterr()
    warning = ("warning: asked for gemini-3.1-flash-lite, but gemini-3.5-flash-lite answered. "
               "Reports record gemini-3.5-flash-lite.")
    assert captured.err.count(warning) == 1
    assert "warning:" not in captured.out
    assert "3 saved" in captured.out


def test_single_ingest_prints_the_warning_to_stderr(monkeypatch, capsys):
    """S002-4.3: `dtrack ingest` prints model warnings to standard error and still saves the article."""
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert run(["ingest"], extractor=FakeExtractor(ASSAM_EVENTS, model="gemini-3.6-flash")) == EXIT_OK
    captured = capsys.readouterr()
    assert "warning: asked for gemini-3.1-flash-lite, but gemini-3.6-flash answered." in captured.err
    assert "Found 3 event(s) in article #1" in captured.out
