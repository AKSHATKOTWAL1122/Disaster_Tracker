"""Article fingerprints and URL normalisation (spec 001, R3; design §4)."""

from __future__ import annotations

import hashlib
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid"})


def normalize_text(text: str) -> str:
    """NFKC + case-fold + collapse whitespace. Copy-paste noise doesn't change the result."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def fingerprint(text: str) -> str:
    """SHA-256 (hex) of the normalised text. Equal fingerprints = same article (S001-3.2)."""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k.startswith("utm_") or k in TRACKING_PARAMS


def normalize_url(url: str | None) -> str | None:
    """Canonical form of a URL, used to recognise the same page (S001-3.4).

    Lower-cases scheme and host, drops the fragment and tracking parameters, sorts the
    remaining parameters, and removes a trailing slash from the path. `www.` is kept.
    """
    if url is None or not url.strip():
        return None
    parts = urlsplit(url.strip())
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                             if not _is_tracking(k)))
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))
