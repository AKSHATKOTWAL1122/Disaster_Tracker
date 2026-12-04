"""The language an article is written in (spec 006, R6.1; design §9).

py3langid: 97 languages, Assamese and Odia among them, deterministic, offline (design D8).
"""

from __future__ import annotations


def detect(text: str) -> str | None:
    """ISO 639-1 code of the text's language, e.g. 'hi', 'bn', 'as', 'he', 'en'. None for a text with no letters."""
    if not any(c.isalpha() for c in text):
        return None
    import py3langid  # loads its model on first use: commands that never detect don't pay for it

    return py3langid.classify(text)[0]
