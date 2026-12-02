"""`dtrack`: the command-line tool (spec 001, R1; spec 002, R6, R7; design §9).

    dtrack ingest [FILE|-] [--url URL] [--title T] [--outlet NAME] [--published YYYY-MM-DD]
    dtrack batch PATH [PATH ...] [--stop-after N]
    dtrack regeocode
    dtrack export

Exit codes: 0 success (a duplicate counts as success), 1 the LLM or database failed (for a
batch: any article not saved), 2 bad input or configuration, 130 batch interrupted.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.batch import DEFAULT_STOP_AFTER, BatchItem, BatchSummary, ItemResult, read_items, run_batch
from disaster_tracker.config import ConfigError, Settings, load_settings
from disaster_tracker.db import DatabaseError, init_db, make_engine, session_factory
from disaster_tracker.export import export_geojson
from disaster_tracker.extract import Extractor, GeminiExtractor
from disaster_tracker.geocache import CachedSearch
from disaster_tracker.geocode import NominatimClient, SearchFn
from disaster_tracker.hazards import hazard
from disaster_tracker.llm_calls import LoggedExtractor
from disaster_tracker.pipeline import ArticleMeta, EmptyArticleError, IngestResult, ingest_article
from disaster_tracker.regeocode import regeocode_failed
from disaster_tracker.retry import describe

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130

Sleep = Callable[[float], None]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dtrack", description="Disaster news -> event database -> QGIS map")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="extract, geocode and store the disaster events in one article")
    ingest.add_argument("file", nargs="?", default="-", help="text file with the article (default: read stdin)")
    ingest.add_argument("--url", help="where the article was published")
    ingest.add_argument("--title", help="headline")
    ingest.add_argument("--outlet", help="newspaper or site name")
    ingest.add_argument("--published", type=date.fromisoformat, metavar="YYYY-MM-DD", help="publication date")

    batch = commands.add_parser(
        "batch", help="ingest many articles: .txt files (one article each), .jsonl files (one per line), folders")
    batch.add_argument("paths", nargs="+", metavar="PATH", help="files or folders")
    batch.add_argument("--stop-after", type=int, default=DEFAULT_STOP_AFTER, metavar="N",
                       help=f"stop after N LLM or database failures in a row (default {DEFAULT_STOP_AFTER})")

    commands.add_parser("regeocode", help="geocode again the reports whose geocoding failed with an error")
    commands.add_parser("export", help="rebuild the GeoJSON map layer from the database")
    return parser


def _read_article(file: str) -> str:
    if file != "-":
        return Path(file).read_text(encoding="utf-8")
    if sys.stdin.isatty():
        print("Paste a disaster news article, then press Enter and Control+D:", file=sys.stderr)
    return sys.stdin.read()


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def _print_result(result: IngestResult) -> None:
    if result.duplicate:
        print(f"\nAlready processed: this text matches article #{result.article_id}. "
              "Nothing was sent to the LLM and nothing new was saved.")
        return

    print(f"\nFound {len(result.outcomes)} event(s) in article #{result.article_id} "
          f"(model {result.model}, prompt {result.prompt_version})")
    if result.cached:
        print("The LLM answer was a stored one from an earlier run: no request was made.")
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


def _print_item(done: ItemResult) -> None:
    head = f"[{done.number}/{done.total}] {done.item.label}:"
    r = done.result
    if done.status == "saved" and r is not None:
        reused = " (stored LLM answer, no request)" if r.cached else ""
        print(f"{head} saved as article #{r.article_id}, {len(r.outcomes)} event(s), {done.mapped} mapped{reused}")
    elif done.status == "duplicate" and r is not None:
        print(f"{head} already processed (article #{r.article_id})")
    elif done.status == "bad_input":
        print(f"{head} skipped, bad input: {done.error}")
    else:
        print(f"{head} FAILED: {done.error}")


def _print_summary(summary: BatchSummary, stop_after: int) -> None:
    print(f"\n{summary.total} article(s): {summary.saved} saved ({summary.events} event(s), {summary.mapped} mapped), "
          f"{summary.duplicates} already processed, {summary.failed} failed, {summary.not_attempted} not attempted.")
    if summary.stopped:
        print(f"Stopped after {stop_after} failures in a row: the LLM or the database looks unavailable "
              "(a spent daily quota, say). Fix that and run the same command again: finished articles "
              "are skipped at no cost.", file=sys.stderr)
    if summary.interrupted:
        print("Interrupted. Articles already saved are kept. Run the same command again to finish: finished "
              "articles are skipped, and an LLM answer already received is reused.", file=sys.stderr)


def _services(settings: Settings, sessions: sessionmaker[Session], extractor: Extractor | None,
              search: SearchFn | None, sleep: Sleep | None) -> tuple[LoggedExtractor, CachedSearch]:
    """The extractor and search every command uses: stored answers, retries, logging, geocode cache."""
    if extractor is None:
        extractor = GeminiExtractor(settings.llm_model, settings.require_api_key())
    if search is None:
        search = NominatimClient(settings.nominatim_url, settings.nominatim_user_agent, sleep=sleep)
    logged = LoggedExtractor(extractor, sessions, requested_model=settings.llm_model, sleep=sleep)
    return logged, _cached_search(settings, sessions, search)


def _cached_search(settings: Settings, sessions: sessionmaker[Session], search: SearchFn) -> CachedSearch:
    return CachedSearch(search, sessions, max_age=timedelta(days=settings.geocode_cache_days))


def main(argv: list[str] | None = None, *, extractor: Extractor | None = None,
         search: SearchFn | None = None, settings: Settings | None = None, sleep: Sleep | None = None) -> int:
    """Entry point. `extractor`, `search`, `settings` and `sleep` let tests run it offline and without waiting."""
    args = _build_parser().parse_args(argv)
    try:
        settings = settings or load_settings()
        engine = make_engine(settings.database_url)
        init_db(engine)
    except (ConfigError, DatabaseError) as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    sessions = session_factory(engine)

    if args.command == "export":
        count = export_geojson(sessions, settings.geojson_path)
        print(f"{count} current mapped event(s) written to {settings.geojson_path}")
        return EXIT_OK
    if args.command == "regeocode":
        return _regeocode(settings, sessions, search, sleep)
    if args.command == "batch":
        return _batch(args, settings, sessions, extractor, search, sleep)
    return _ingest(args, settings, sessions, extractor, search, sleep)


def _ingest(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
            extractor: Extractor | None, search: SearchFn | None, sleep: Sleep | None) -> int:
    text = _read_article(args.file)
    if not text.strip():
        print("error: the article text is empty. Nothing was sent or saved.", file=sys.stderr)
        return EXIT_USAGE

    try:
        logged, cached_search = _services(settings, sessions, extractor, search, sleep)
    except ConfigError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    meta = ArticleMeta(url=args.url, title=args.title, outlet=args.outlet, published_on=args.published)
    try:
        result = ingest_article(sessions, text, extractor=logged, search=cached_search, meta=meta)
    except EmptyArticleError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as err:  # report any failure plainly; the transaction already rolled back
        print(f"error: processing failed and nothing was saved, so you can run it again. ({describe(err)})",
              file=sys.stderr)
        return EXIT_FAILED

    for warning in result.warnings:
        _warn(warning)
    _print_result(result)
    count = export_geojson(sessions, settings.geojson_path)
    if not result.duplicate:
        print(f"\nSaved to {settings.database_url}. {count} current mapped event(s) in {settings.geojson_path}")
        print("Always check the 'matched' line above: the map lookup can pick the wrong place with the same name.")
    return EXIT_OK


def _batch(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
           extractor: Extractor | None, search: SearchFn | None, sleep: Sleep | None) -> int:
    paths = [Path(p) for p in args.paths]
    if missing := [str(p) for p in paths if not p.exists()]:
        print(f"error: no such file or folder: {', '.join(missing)}", file=sys.stderr)
        return EXIT_USAGE
    if args.stop_after < 1:
        print("error: --stop-after must be 1 or more", file=sys.stderr)
        return EXIT_USAGE
    items = list(read_items(paths))
    if not items:
        print("error: no articles found (a folder is searched for .txt and .jsonl files)", file=sys.stderr)
        return EXIT_USAGE
    try:
        logged, cached_search = _services(settings, sessions, extractor, search, sleep)
    except ConfigError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    def ingest(item: BatchItem) -> IngestResult:
        return ingest_article(sessions, item.text or "", extractor=logged, search=cached_search, meta=item.meta)

    summary = run_batch(items, ingest, stop_after=args.stop_after, on_item=_print_item, on_warning=_warn)
    count = export_geojson(sessions, settings.geojson_path)
    _print_summary(summary, args.stop_after)
    print(f"{count} current mapped event(s) in {settings.geojson_path}")
    if summary.interrupted:
        return EXIT_INTERRUPTED
    return EXIT_OK if summary.all_done else EXIT_FAILED


def _regeocode(settings: Settings, sessions: sessionmaker[Session], search: SearchFn | None,
               sleep: Sleep | None) -> int:
    if search is None:
        search = NominatimClient(settings.nominatim_url, settings.nominatim_user_agent, sleep=sleep)
    outcomes = regeocode_failed(sessions, _cached_search(settings, sessions, search))
    for o in outcomes:
        if o.outcome.match:
            m = o.outcome.match
            print(f"report #{o.report_id} ({o.where}): matched {m.geocoded_from} at {m.lat}, {m.lon}")
        elif o.outcome.status == "not_found":
            print(f"report #{o.report_id} ({o.where}): not found")
        else:
            print(f"report #{o.report_id} ({o.where}): still failing: {o.outcome.error}")
    fixed = sum(1 for o in outcomes if o.outcome.status == "matched")
    not_found = sum(1 for o in outcomes if o.outcome.status == "not_found")
    failing = len(outcomes) - fixed - not_found
    count = export_geojson(sessions, settings.geojson_path)
    print(f"\n{len(outcomes)} report(s) with a geocoding error: {fixed} fixed, {not_found} not found, "
          f"{failing} still failing. {count} current mapped event(s) in {settings.geojson_path}")
    return EXIT_OK if failing == 0 else EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
