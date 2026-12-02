import pytest

from disaster_tracker.articles import fingerprint, normalize_url


def test_fingerprint_is_sha256_of_normalised_text():
    """S001-3.2: SHA-256 (hex) of the text after NFKC, case-folding and whitespace collapsing."""
    # sha256("hello world"), a known value
    assert fingerprint("Hello   World\n") == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
    assert len(fingerprint("anything")) == 64


@pytest.mark.parametrize("variant", [
    "6 people died in DHEMAJI district.",                  # case
    "  6 people died in Dhemaji\n\n district. \t",          # whitespace
    "６ people died in Dhemaji district.",                  # full-width digit (NFKC)
    "6 people died in Dhemaji district.",              # non-breaking space (NFKC)
])
def test_fingerprint_ignores_case_and_spacing_noise(variant):
    """S001-3.2: texts that differ only in case or spacing get the same fingerprint."""
    assert fingerprint(variant) == fingerprint("6 people died in Dhemaji district.")


def test_fingerprint_changes_when_the_words_change():
    """S001-3.2: a different text, e.g. an updated death toll, gets a different fingerprint."""
    assert fingerprint("6 people died in Dhemaji.") != fingerprint("11 people died in Dhemaji.")


def test_fingerprint_handles_indic_scripts():
    """S001-3.2: Hindi text is fingerprinted the same way, spacing ignored."""
    assert fingerprint("असम में बाढ़  से 6 लोगों की मौत") == fingerprint("असम में बाढ़ से 6 लोगों की मौत ")


@pytest.mark.parametrize(("raw", "expected"), [
    ("HTTPS://Example.ORG/News/Flood/", "https://example.org/News/Flood"),
    ("https://example.org/a?utm_source=x&id=7&utm_medium=y", "https://example.org/a?id=7"),
    ("https://example.org/a?fbclid=abc&gclid=def&mc_cid=1&mc_eid=2", "https://example.org/a"),
    ("https://example.org/a?b=2&a=1", "https://example.org/a?a=1&b=2"),
    ("https://example.org/a#comments", "https://example.org/a"),
    ("https://www.example.org/a", "https://www.example.org/a"),
    ("  https://example.org/a  ", "https://example.org/a"),
])
def test_url_normalisation(raw, expected):
    """S001-3.4: lower-case scheme and host, no fragment, no tracking params, sorted params, no trailing slash."""
    assert normalize_url(raw) == expected


def test_missing_url_normalises_to_none():
    """S001-3.4: an article without a URL has no normalised URL."""
    assert normalize_url(None) is None
    assert normalize_url("   ") is None
