"""`dtrack`: the command-line tool (spec 001, R1; design §9).

    dtrack ingest [FILE|-] [--url URL] [--title T] [--outlet NAME] [--published YYYY-MM-DD]
    dtrack export

Exit codes: 0 success (a duplicate counts as success), 1 the LLM or database failed,
2 bad input or configuration.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from disaster_tracker.config import ConfigError, Settings, load_settings
from disaster_tracker.db import init_db, make_engine, session_factory
from disaster_tracker.export import export_geojson
from disaster_tracker.extract import Extractor, GeminiExtractor
from disaster_tracker.geocode import NominatimClient, SearchFn
from disaster_tracker.hazards import hazard
from disaster_tracker.pipeline import ArticleMeta, EmptyArticleError, IngestResult, ingest_article

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dtrack", description="Disaster news -> event database -> QGIS map")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="extract, geocode and store the disaster events in one article")
    ingest.add_argument("file", nargs="?", default="-", help="text file with the article (default: read stdin)")
    ingest.add_argument("--url", help="where the article was published")
    ingest.add_argument("--title", help="headline")
    ingest.add_argument("--outlet", help="newspaper or site name")
    ingest.add_argument("--published", type=date.fromisoformat, metavar="YYYY-MM-DD", help="publication date")

    commands.add_parser("export", help="rebuild the GeoJSON map layer from the database")
    return parser


def _read_article(file: str) -> str:
    if file != "-":
        return Path(file).read_text(encoding="utf-8")
    if sys.stdin.isatty():
        print("Paste a disaster news article, then press Enter and Control+D:", file=sys.stderr)
    return sys.stdin.read()


def _print_result(result: IngestResult) -> None:
    if result.duplicate:
        print(f"\nAlready processed: this text matches article #{result.article_id}. "
              "Nothing was sent to the LLM and nothing new was saved.")
        return

    print(f"\nFound {len(result.outcomes)} event(s) in article #{result.article_id} "
          f"(model {result.model}, prompt {result.prompt_version})")
    for outcome in result.outcomes:
        e, geo = outcome.event, outcome.geocode
        h = hazard(e.event_type)
        codes = f"GLIDE {h.glide_code}" + (f", EM-DAT {h.emdat_key}" if h.emdat_key else "")
        where = ", ".join(p for p in [e.landmark, e.place, e.district, e.state, e.country] if p)
        old = "" if e.is_current_event else "  [OLD EVENT - not mapped]"
        print(f"\n- {e.event_type} [{codes}] | {where} | {e.date}{old}")
        print(f"  deaths: {e.deaths} | displaced: {e.displaced} | shelters damaged: {e.shelters_damaged}")
        if geo.match:
            m = geo.match
            print(f"  coords: {m.lat}, {m.lon}  (matched: {m.geocoded_from}, precision: {m.precision})")
        elif geo.status == "error":
            print(f"  coords: GEOCODING ERROR, saved without a point ({geo.error})")
        else:
            print("  coords: NOT FOUND (saved without a point)")
        print(f"  {e.summary}")


def main(argv: list[str] | None = None, *, extractor: Extractor | None = None,
         search: SearchFn | None = None, settings: Settings | None = None) -> int:
    """Entry point. `extractor`, `search` and `settings` let tests run it offline."""
    args = _build_parser().parse_args(argv)
    try:
        settings = settings or load_settings()
    except ConfigError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    engine = make_engine(settings.database_url)
    init_db(engine)
    sessions = session_factory(engine)

    if args.command == "export":
        count = export_geojson(sessions, settings.geojson_path)
        print(f"{count} current mapped event(s) written to {settings.geojson_path}")
        return EXIT_OK

    text = _read_article(args.file)
    if not text.strip():
        print("error: the article text is empty. Nothing was sent or saved.", file=sys.stderr)
        return EXIT_USAGE

    try:
        if extractor is None:
            extractor = GeminiExtractor(settings.llm_model, settings.require_api_key())
    except ConfigError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    if search is None:
        search = NominatimClient(settings.nominatim_url, settings.nominatim_user_agent)

    meta = ArticleMeta(url=args.url, title=args.title, outlet=args.outlet, published_on=args.published)
    try:
        result = ingest_article(sessions, text, extractor=extractor, search=search, meta=meta)
    except EmptyArticleError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as err:  # report any failure plainly; the transaction already rolled back
        print(f"error: processing failed and nothing was saved, so you can run it again. "
              f"({type(err).__name__}: {err})", file=sys.stderr)
        return EXIT_FAILED

    _print_result(result)
    count = export_geojson(sessions, settings.geojson_path)
    if not result.duplicate:
        print(f"\nSaved to {settings.database_url}. {count} current mapped event(s) in {settings.geojson_path}")
        print("Always check the 'matched' line above: the map lookup can pick the wrong place with the same name.")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
