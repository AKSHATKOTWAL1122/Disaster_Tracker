"""Link lines: another story's headline inside an article (spec 011, R1; design §2–3).

    is_link_line(line)        -> True for "Also Read: …", "यह भी पढ़ें:", "আরও পড়ুন:" and the like
    remove_link_lines(text)   -> (text without them, the lines removed)

`dtrack fetch` removes them from a page's main text; for text a person gives, `checks` flags an event
that only a link line names.
"""

from __future__ import annotations

import re
import unicodedata

# Per language, the five with built-in hazard words (spec 006 R5). Case is ignored (S011-1.1).
LINK_MARKERS: dict[str, tuple[str, ...]] = {
    "en": ("also read", "read also", "read more", "see also", "also watch", "also see", "must read", "related"),
    "hi": ("यह भी पढ़ें", "ये भी पढ़ें", "इसे भी पढ़ें", "यह भी देखें"),
    "bn": ("আরও পড়ুন", "আরো পড়ুন", "আরও দেখুন"),
    "as": ("লগতে পঢ়ক", "আৰু পঢ়ক"),
    "he": ("קראו עוד", "קראו גם", "עוד בנושא"),
}

# Twice a long headline: a paragraph that happens to start "Read more:" and runs on is kept (design §2).
MAX_LINK_LINE = 300

# NFC on both sides: "ढ़" and "ড়" are written as one code point or as a letter plus a nukta.
_MARKERS = sorted({unicodedata.normalize("NFC", m) for ms in LINK_MARKERS.values() for m in ms}, key=len, reverse=True)
# Bullets, symbols and spaces before the marker; then a separator, or nothing before the line ends. The
# separator tells a link ("Related: …") from a sentence ("Related to this, …"): design D2.
_LINK = re.compile(
    r"[\W_]*(?:" + "|".join(r"\s+".join(map(re.escape, m.split())) for m in _MARKERS) + r")\s*(?:[:|\-–—]|$)",
    re.IGNORECASE,
)


def is_link_line(line: str) -> bool:
    """A link to another story, on a line of its own (S011-1.1)."""
    line = unicodedata.normalize("NFC", line.strip())
    return bool(line) and len(line) <= MAX_LINK_LINE and _LINK.match(line) is not None


def remove_link_lines(text: str) -> tuple[str, tuple[str, ...]]:
    """The text without its link lines, and those lines (S011-1.2).

    Every other line is kept as it is, the one after a marker that stands alone included. A link line
    between two blank lines takes one of them with it, so paragraphs stay one blank line apart.
    """
    lines = text.split("\n")
    kept: list[str] = []
    removed: list[str] = []
    skip_blank = False
    for line in lines:
        if is_link_line(line):
            removed.append(line.strip())
            skip_blank = bool(kept) and not kept[-1].strip()
            continue
        if skip_blank and not line.strip():
            skip_blank = False
            continue
        skip_blank = False
        kept.append(line)
    if not removed:
        return text, ()
    return "\n".join(kept), tuple(removed)
