import io
import json
from pathlib import Path

from conftest import (
    ASSAM_EVENTS,
    ASSAM_HITS,
    ASSAM_TEXT,
    FIXTURES,
    FailingExtractor,
    FakeExtractor,
    FakeSearch,
)
from disaster_tracker.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, main

GEOJSON = Path("data") / "disaster_events.geojson"          # default location, relative to cwd (tmp)


def test_ingest_a_file_prints_each_event_and_exports_the_map(capsys):
    """S001-1.1: `dtrack ingest FILE` extracts, geocodes, stores, re-exports and prints one block per event."""
    code = main(["ingest", str(FIXTURES / "assam_sample.txt"), "--url", "https://news.example/a",
                 "--outlet", "Example News", "--published", "2025-07-04"],
                extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS))
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "Found 3 event(s) in article #1" in out
    assert "- flood [GLIDE FL, EM-DAT nat-hyd-flo-flo] | Dhemaji, Dhemaji, Assam, India | 2025-07-04" in out
    assert "deaths: None | displaced: 8500 | shelters damaged: None" in out           # Morigaon
    assert "coords: 25.17, 93.02  (matched: Haflong -> place/town, precision: local)" in out
    assert "A landslide near Haflong killed 3." in out
    assert "Always check the 'matched' line" in out
    assert len(json.loads(GEOJSON.read_text())["features"]) == 3


def test_ingest_from_stdin(monkeypatch, capsys):
    """S001-1.1: text piped into `dtrack ingest` is processed the same way."""
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    code = main(["ingest"], extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS))
    assert code == EXIT_OK
    assert "Found 3 event(s)" in capsys.readouterr().out


def test_ingesting_the_same_text_again_says_so(monkeypatch, capsys):
    """S001-3.3: the CLI reports which stored article a duplicate matches, and exits successfully."""
    extractor = FakeExtractor(ASSAM_EVENTS)
    for _ in range(2):
        monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
        assert main(["ingest"], extractor=extractor, search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    assert "Already processed: this text matches article #1" in capsys.readouterr().out
    assert len(extractor.calls) == 1


def test_export_needs_no_key_and_makes_no_calls(capsys):
    """S001-1.2: `dtrack export` rebuilds the GeoJSON with no API key, no LLM and no geocoder."""
    assert main(["ingest", str(FIXTURES / "assam_sample.txt")],
                extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    GEOJSON.unlink()
    capsys.readouterr()

    # No extractor or search injected, no GOOGLE_API_KEY set, and sockets are blocked (conftest).
    assert main(["export"]) == EXIT_OK
    assert "3 current mapped event(s)" in capsys.readouterr().out
    assert len(json.loads(GEOJSON.read_text())["features"]) == 3


def test_empty_input_is_refused_without_calling_anything(monkeypatch, capsys, tmp_path):
    """S001-1.3: empty or whitespace input exits non-zero with a message and calls no service."""
    extractor, search = FakeExtractor(ASSAM_EVENTS), FakeSearch(ASSAM_HITS)
    monkeypatch.setattr("sys.stdin", io.StringIO("  \n\n "))
    assert main(["ingest"], extractor=extractor, search=search) == EXIT_USAGE
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("")
    assert main(["ingest", str(empty_file)], extractor=extractor, search=search) == EXIT_USAGE
    assert "empty" in capsys.readouterr().err
    assert extractor.calls == [] and search.calls == []


def test_missing_api_key_gives_a_plain_message(monkeypatch, capsys):
    """S001-2.4: without GOOGLE_API_KEY, ingest exits non-zero naming the variable and .env, no traceback."""
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest"]) == EXIT_USAGE
    err = capsys.readouterr().err
    assert "GOOGLE_API_KEY" in err and ".env" in err
    assert "Traceback" not in err


def test_moving_model_alias_is_refused_at_start(monkeypatch, capsys):
    """S001-2.2: the CLI refuses to start with a moving model alias."""
    monkeypatch.setenv("DT_LLM_MODEL", "gemini-flash-latest")
    assert main(["export"]) == EXIT_USAGE
    assert "moving alias" in capsys.readouterr().err


def test_llm_failure_exits_1_and_saves_nothing(monkeypatch, capsys):
    """S001-4.6: when the LLM fails, the CLI says nothing was saved and the text can be sent again."""
    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest"], extractor=FailingExtractor(), search=FakeSearch()) == EXIT_FAILED
    assert "nothing was saved" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin", io.StringIO(ASSAM_TEXT))
    assert main(["ingest"], extractor=FakeExtractor(ASSAM_EVENTS), search=FakeSearch(ASSAM_HITS)) == EXIT_OK
    assert "Found 3 event(s) in article #1" in capsys.readouterr().out
