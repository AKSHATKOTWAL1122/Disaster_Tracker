"""Spec 003, R2: the gold set format, its checks, the shipped set and its fingerprint."""

import json
import shutil
from pathlib import Path

import pytest

from disaster_tracker.gold import DEFAULT_GOLD_DIR, GoldError, load_gold

SHIPPED = Path(__file__).resolve().parents[1] / DEFAULT_GOLD_DIR
REQUIRED_TAGS = {"multi-event", "null-not-zero", "explicit-zero", "people-not-shelters", "people-not-families",
                 "landmark", "not-current", "no-event", "unrelated-items", "no-adding", "number-words", "month-date"}


def write(folder: Path, name: str, labels: dict | str, text: str = "Floods in Dhemaji killed 6.") -> None:
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.txt").write_text(text, encoding="utf-8")
    (folder / f"{name}.json").write_text(labels if isinstance(labels, str) else json.dumps(labels), encoding="utf-8")


GOOD = {"source": "synthetic", "published": "2025-07-04", "covers": ["multi-event"],
        "events": [{"event_type": "flood", "place": ["Dhemaji", None], "deaths": 6, "displaced": None,
                    "is_current_event": True}]}


def test_a_gold_article_is_a_text_and_its_labels(tmp_path):
    """S003-2.1: NAME.txt + NAME.json; lists are accepted values; left-out fields aren't scored; null is kept."""
    write(tmp_path / "g", "dhemaji", GOOD)
    (article,) = load_gold(tmp_path / "g").articles
    assert article.name == "dhemaji" and article.text == "Floods in Dhemaji killed 6."
    assert str(article.published) == "2025-07-04" and article.covers == ("multi-event",)
    (event,) = article.events
    assert event.label == "Dhemaji"                                  # default label: the place
    assert event.expected == {"event_type": ("flood",), "place": ("Dhemaji", None), "deaths": (6,),
                              "displaced": (None,), "is_current_event": (True,)}


@pytest.mark.parametrize(("labels", "problem"), [
    ('{"events": [', "not valid JSON"),
    ({**GOOD, "pubished": "2025-07-04"}, "unknown key 'pubished'"),
    ({"events": [{"place": "A", "event_type": "flod"}]}, "'flod' is not a hazard type"),
    ({"events": [{"place": "A", "deaths": -1}]}, "-1 is not a whole number"),
    ({"events": [{"place": "A", "deaths": 2.5}]}, "2.5 is not a whole number"),
    ({"events": [{"place": "A", "deaths": True}]}, "True is not a whole number"),
    ({"events": [{"place": "A", "date": "July 2025"}]}, "'July 2025' is not YYYY-MM-DD"),
    ({"events": [{"place": "A", "is_current_event": "yes"}]}, "'yes' is not true or false"),
    ({"events": [{"deaths": 3}]}, "can never be paired"),
    ({"published": "4 July 2025", "events": []}, "published must be YYYY-MM-DD"),
    ({"events": [{"place": "A", "plcae": "Dhemaji"}]}, "unknown key 'plcae'"),
    ({"events": [{"place": "A"}, {"place": "A"}]}, "two events share the label 'A'"),
])
def test_an_unusable_gold_file_refuses_the_whole_set(tmp_path, labels, problem):
    """S003-2.2: any bad file refuses the set, naming the file and the problem."""
    write(tmp_path / "g", "good", GOOD)
    write(tmp_path / "g", "broken", labels)
    with pytest.raises(GoldError) as caught:
        load_gold(tmp_path / "g")
    assert "broken.json" in str(caught.value) and problem in str(caught.value)


def test_a_text_without_labels_or_labels_without_a_text_refuse_the_set(tmp_path):
    """S003-2.2: every article needs both files."""
    write(tmp_path / "g", "good", GOOD)
    (tmp_path / "g" / "lonely.txt").write_text("text", encoding="utf-8")
    (tmp_path / "g" / "orphan.json").write_text(json.dumps(GOOD), encoding="utf-8")
    with pytest.raises(GoldError) as caught:
        load_gold(tmp_path / "g")
    assert "lonely.txt: no lonely.json" in str(caught.value) and "orphan.json: no orphan.txt" in str(caught.value)


def test_a_bad_gold_set_sends_no_request(tmp_path, capsys):
    """S003-2.2: `dtrack eval` with a broken gold set stops before asking the LLM, with exit status 2."""
    from conftest import FakeExtractor
    from disaster_tracker.cli import EXIT_USAGE, main

    write(tmp_path / "g", "broken", {"events": [{"place": "Dhemaji", "deaths": "six"}]})
    extractor = FakeExtractor([])
    assert main(["eval", "--gold", str(tmp_path / "g")], extractor=extractor) == EXIT_USAGE
    assert extractor.calls == [] and "broken.json" in capsys.readouterr().err


def test_the_shipped_gold_set_covers_every_rule():
    """S003-2.3: ≥ 12 synthetic articles in evaluation/gold covering every prompt rule and rule 2."""
    gold = load_gold(SHIPPED)
    assert len(gold.articles) >= 12
    assert {a.source for a in gold.articles} == {"synthetic"}
    missing = REQUIRED_TAGS - {tag for a in gold.articles for tag in a.covers}
    assert not missing, f"no gold article covers {sorted(missing)}"
    assert any(not a.events for a in gold.articles), "an article with no disaster"
    assert any(0 in e.expected.get("deaths", ()) and None not in e.expected["deaths"]
               for a in gold.articles for e in a.events), "an explicit zero"


def test_the_fingerprint_changes_with_texts_and_labels_only(tmp_path):
    """S003-2.4: editing a text or a label changes the fingerprint; copying or reformatting does not."""
    folder = tmp_path / "g"
    shutil.copytree(SHIPPED, folder)
    original = load_gold(folder).fingerprint
    assert load_gold(SHIPPED).fingerprint == original                 # another folder, same content

    labels = folder / "assam-floods.json"
    labels.write_text(json.dumps(json.loads(labels.read_text()), indent=4), encoding="utf-8")
    assert load_gold(folder).fingerprint == original                 # whitespace in the JSON doesn't matter

    data = json.loads(labels.read_text())
    data["events"][1]["deaths"] = 0
    labels.write_text(json.dumps(data), encoding="utf-8")
    assert load_gold(folder).fingerprint != original

    shutil.copy(SHIPPED / "assam-floods.json", labels)
    text = folder / "assam-floods.txt"
    text.write_text(text.read_text().replace("Haflong", "Halflong"), encoding="utf-8")
    assert load_gold(folder).fingerprint != original


def test_the_gold_set_has_local_language_articles_each_with_a_null_deaths_case():
    """S006-6.5: synthetic Hindi, Bengali, Assamese and Hebrew articles; each has an event whose deaths are null."""
    from disaster_tracker.language import detect

    gold = load_gold(Path(__file__).resolve().parents[1] / "evaluation" / "gold")
    local = [a for a in gold.articles if "local-language" in a.covers]
    assert {detect(a.text) for a in local} == {"hi", "bn", "as", "he"}
    for language in ("hi", "bn", "as", "he"):
        assert any(a.source == "synthetic" and "null-not-zero" in a.covers and detect(a.text) == language
                   and any(e.expected.get("deaths") == (None,) for e in a.events) for a in local), language
