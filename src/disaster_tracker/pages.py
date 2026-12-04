"""The article inside a web page (spec 006, R4; design §7).

    page_text(html, url) -> PageText(text, title, date, site_name)     trafilatura: main text, no menus
    article_text(title, main) -> str                                    what is saved and sent to the LLM

trafilatura only parses here. Downloading is web.PoliteFetcher's job (design D9).
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass
from datetime import date

from disaster_tracker.articles import normalize_text

MIN_TEXT = 400        # characters of main text; fewer is a paywall, video or cookie page (S006-4.2)

# trafilatura and its helpers log a WARNING for pages they can't parse. With no handler, Python prints
# those to stderr; the item's status already says what happened.
for _name in ("trafilatura", "htmldate", "courlan", "justext"):
    logging.getLogger(_name).addHandler(logging.NullHandler())


@dataclass(frozen=True)
class PageText:
    text: str | None
    title: str | None = None
    date: date | None = None
    site_name: str | None = None


def page_text(html: bytes | str, url: str | None = None) -> PageText:
    """The main text (no menus, comments, links to other stories, adverts), title, date and site name (S006-4.1)."""
    with warnings.catch_warnings():
        # trafilatura imports urllib3's SOCKS support for its own downloader, which we don't use.
        warnings.filterwarnings("ignore", message="SOCKS support")
        import trafilatura

    doc = trafilatura.bare_extraction(html, url=url, with_metadata=True, include_comments=False,
                                      include_tables=True, favor_precision=True)
    if doc is None:
        return PageText(None)
    text = (doc.text or "").strip() or None
    return PageText(text, _clean(doc.title), _date(doc.date), _clean(doc.sitename))


def _clean(value: str | None) -> str | None:
    text = " ".join((value or "").split())
    return text or None


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def article_text(title: str | None, main: str) -> str:
    """The headline, a blank line, the main text; only the main text if it starts with the headline (S006-4.3)."""
    main = main.strip()
    if not title:
        return main
    first_line = main.split("\n", 1)[0]
    if normalize_text(first_line).startswith(normalize_text(title)):
        return main
    return f"{title.strip()}\n\n{main}"
