"""Spec 006, R1: the sources file."""

from pathlib import Path

import pytest

from disaster_tracker.config import load_settings
from disaster_tracker.sources import GdeltSource, ReliefWebSource, RssSource, SourcesError, load_sources

ROOT = Path(__file__).resolve().parents[1]

FULL = """
[[rss]]
name = "BBC Hindi"
url = "https://feeds.bbci.co.uk/hindi/rss.xml"

[[gdelt]]
name = "GDELT India"
query = "(flood OR landslide) sourcecountry:IN"
timespan = "24h"
max_records = 100

[[gdelt]]
name = "GDELT defaults"
query = "flood"

[[reliefweb]]
name = "ReliefWeb India"
countries = ["ind", "BGD"]
query = "flood"
limit = 50

[keywords]
ta = ["வெள்ளம்", " நிலச்சரிவு "]
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sources.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_every_kind_of_source_and_keywords_are_read(tmp_path):
    """S006-1.1: [[rss]], [[gdelt]] and [[reliefweb]] sources with their options, and [keywords]."""
    loaded = load_sources(write(tmp_path, FULL))
    assert loaded.sources == (
        RssSource("BBC Hindi", "https://feeds.bbci.co.uk/hindi/rss.xml"),
        GdeltSource("GDELT India", "(flood OR landslide) sourcecountry:IN", "24h", 100),
        GdeltSource("GDELT defaults", "flood", "1d", 75),
        ReliefWebSource("ReliefWeb India", "flood", ("IND", "BGD"), 50),
    )
    assert loaded.keywords == {"ta": ("வெள்ளம்", "நிலச்சரிவு")}
    assert [s.kind for s in loaded.sources] == ["rss", "gdelt", "gdelt", "reliefweb"]


def test_the_file_comes_from_dt_sources_or_the_current_folder(tmp_path):
    """S006-1.1: DT_SOURCES names the file; without it, sources.toml in the current folder."""
    assert load_settings(env={}).sources_path == Path("sources.toml")
    assert load_settings(env={"DT_SOURCES": "/x/mine.toml"}).sources_path == Path("/x/mine.toml")


def test_the_example_file_is_valid(tmp_path):
    """S006-1.1: the committed sources.example.toml loads, so copying it gives a working file."""
    loaded = load_sources(ROOT / "sources.example.toml")
    kinds = {s.kind for s in loaded.sources}
    assert kinds == {"rss", "gdelt", "reliefweb"}


@pytest.mark.parametrize(("text", "message"), [
    ("[[rss]]\nname = 'a'\nurl = 'https://x.org/feed'\n[[telegram]]\nname = 'b'", "unknown table 'telegram'"),
    ("[[rss]]\nname = 'a'\nurl = 'https://x.org/feed'\nlanguage = 'hi'", "unknown key 'language'"),
    ("[[rss]]\nname = 'a'", "'url' is missing"),
    ("[[gdelt]]\nname = 'a'\nquery = ''", "'query' must be a non-empty string"),
    ("[[rss]]\nname = 'a'\nurl = 'ftp://x.org/feed'", "http or https"),
    ("[[rss]]\nname = 'a'\nurl = 'x.org/feed'", "http or https"),
    ("[[rss]]\nname = 'a'\nurl = 'https://x.org/1'\n[[gdelt]]\nname = 'a'\nquery = 'flood'",
     "two sources are named 'a'"),
    ("[[gdelt]]\nname = 'a'\nquery = 'flood'\nmax_records = 251", "'max_records' must be a whole number from 1 to 250"),
    ("[[gdelt]]\nname = 'a'\nquery = 'flood'\nmax_records = '75'", "'max_records' must be a whole number"),
    ("[[gdelt]]\nname = 'a'\nquery = 'flood'\ntimespan = 'yesterday'", "'timespan' must be like"),
    ("[[reliefweb]]\nname = 'a'\nlimit = 0", "'limit' must be a whole number from 1 to 1000"),
    ("[[reliefweb]]\nname = 'a'\ncountries = ['IN']", "'IN' is not an ISO 3166 alpha-3"),
    ("[[reliefweb]]\nname = 'a'\ncountries = ['XYZ']", "'XYZ' is not an ISO 3166 alpha-3"),
    ("[[rss]]\nname = 'a'\nurl = 'https://x.org/1'\n[keywords]\nta = []", "[keywords] ta must be a list"),
    ("[[rss]]\nname = 'a'\nurl = 'https://x.org/1'\n[keywords]\nTamil = ['x']", "not a language code"),
    ("[rss]\nname = 'a'", "must be written as [[rss]]"),
    ("rss = [", "not valid TOML"),
    ("# nothing yet\n", "no sources"),
])
def test_a_bad_file_is_refused_with_a_message_naming_the_problem(tmp_path, text, message):
    """S006-1.2: unknown tables or keys, missing or empty keys, wrong types, duplicates, URLs, ranges, countries."""
    path = write(tmp_path, text)
    with pytest.raises(SourcesError) as raised:
        load_sources(path)
    assert message in str(raised.value)
    assert str(path) in str(raised.value)


def test_the_message_names_the_source(tmp_path):
    """S006-1.2: the message says which source is wrong, by kind, number and name."""
    path = write(tmp_path, "[[rss]]\nname = 'ok'\nurl = 'https://x.org/1'\n[[rss]]\nname = 'Bad one'\nurl = 'nope'")
    with pytest.raises(SourcesError, match=r"\[\[rss\]\] number 2 \('Bad one'\)"):
        load_sources(path)


def test_a_missing_file_says_how_to_make_one(tmp_path):
    """S006-1.2: no file -> a message pointing at sources.example.toml."""
    with pytest.raises(SourcesError, match="sources.example.toml"):
        load_sources(tmp_path / "sources.toml")


def test_sources_can_be_picked_by_name(tmp_path):
    """S006-2.1: --source NAME runs only the named sources; an unknown name is refused."""
    loaded = load_sources(write(tmp_path, FULL))
    assert [s.name for s in loaded.named(["ReliefWeb India", "BBC Hindi"])] == ["BBC Hindi", "ReliefWeb India"]
    with pytest.raises(SourcesError, match="no source named 'BBC'"):
        loaded.named(["BBC"])
