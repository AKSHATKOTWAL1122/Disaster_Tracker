"""`dtrack`: the command-line tool (spec 001, R1; spec 002, R6, R7; spec 003, R4, R6, R7; spec 004, R1, R7;
spec 005, R4–R6; spec 006, R1, R7, R8; spec 007, R4, R5; spec 008, R1, R2).

    dtrack ingest [FILE|-] [--url URL] [--title T] [--outlet NAME] [--published YYYY-MM-DD]
    dtrack batch PATH [PATH ...] [--stop-after N]
    dtrack regeocode
    dtrack export
    dtrack eval [--gold DIR] [--model NAME ...] [--runs N] [--out FILE] [--compare FILE]
    dtrack review [--accept ID ...] [--reject ID ...]
    dtrack reextract [--dry-run]
    dtrack gazetteer [list | load FILE [--country CC] [--replace]]
    dtrack locate
    dtrack merge
    dtrack events [list | show ID | split REPORT ... | join EVENT REPORT ...]
    dtrack fetch [--source NAME ...] [--max-articles N] [--stop-after N]
    dtrack sources
    dtrack schedule [--every MINUTES [--max-articles N]] [--install | --remove]
    dtrack summary {day | week} [DATE] [--out FILE]
    dtrack dashboard [--port N] [--host ADDRESS]

Exit codes: 0 success (a duplicate counts as success), 1 the LLM or database failed (for a
batch or reextract: any article not done; for a fetch: a source or an item failed), 2 bad input or
configuration, 130 interrupted.
"""

from __future__ import annotations

import argparse
import os
import platform
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.batch import DEFAULT_STOP_AFTER, BatchItem, BatchSummary, ItemResult, read_items, run_batch
from disaster_tracker.config import ConfigError, Settings, check_model_is_pinned, load_settings
from disaster_tracker.copydb import CopyFailed, CopyRefused, copy_database, source_engine
from disaster_tracker.dashboard import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    Launcher,
    StreamlitLauncher,
    address,
    child_environment,
    is_local,
    streamlit_command,
)
from disaster_tracker.db import DatabaseError, init_db, make_engine, session_factory, shown
from disaster_tracker.evaluate import (
    DEFAULT_RUNS,
    DEFAULT_SCORES_DIR,
    compare,
    default_out_path,
    load_score_file,
    plan,
    report,
    run_eval,
    write_score_file,
)
from disaster_tracker.export import export_geojson, write_atomically
from disaster_tracker.extract import Extractor, GeminiExtractor
from disaster_tracker.feeds import GdeltClient, Listers, ReliefWebClient
from disaster_tracker.fetch import (
    DEFAULT_MAX_ARTICLES,
    Fetcher,
    FetchSummary,
    Lister,
    Listing,
    Processed,
    run_fetch,
    source_states,
)
from disaster_tracker.gazetteer import (
    BoundaryFileError,
    Gazetteer,
    GazetteerConflict,
    load,
    loaded,
    read_boundary_file,
)
from disaster_tracker.geocache import CachedSearch
from disaster_tracker.geocode import GeometryFn, NominatimClient, SearchFn
from disaster_tracker.gold import DEFAULT_GOLD_DIR, GoldError, load_gold
from disaster_tracker.hazards import hazard
from disaster_tracker.llm_calls import LoggedExtractor
from disaster_tracker.locate import Locator, locate_stored
from disaster_tracker.merge import (
    EventView,
    MergeResult,
    MergeRules,
    UnknownIds,
    event_view,
    join,
    merge_all,
    merged_events,
    split,
)
from disaster_tracker.near import NearError, event_target, events_near, landmark_target, parse_point, point_target
from disaster_tracker.pipeline import ArticleMeta, EmptyArticleError, IngestResult, ReportOutcome, ingest_article
from disaster_tracker.reextract import Planned, Reextracted, outdated, reextract_article, run_reextract
from disaster_tracker.regeocode import regeocode_failed
from disaster_tracker.retry import describe
from disaster_tracker.review import ACCEPTED, REJECTED, UnknownReports, decide, pending_reports
from disaster_tracker.schedule import LOG_FILE, Job, LaunchAgent, LockBusy, ScheduleError, run_lock
from disaster_tracker.sources import SourcesError, load_sources
from disaster_tracker.summary import DAY, WEEK, Period, build_summary, to_markdown
from disaster_tracker.web import PoliteFetcher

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

    evaluate = commands.add_parser(
        "eval", help="score the LLM against the gold set: accuracy and consistency per model")
    evaluate.add_argument("--gold", type=Path, default=DEFAULT_GOLD_DIR, metavar="DIR",
                          help=f"gold set folder (default {DEFAULT_GOLD_DIR})")
    evaluate.add_argument("--model", action="append", metavar="NAME",
                          help="model to score; repeat for several (default: the configured model)")
    evaluate.add_argument("--runs", type=int, default=DEFAULT_RUNS, metavar="N",
                          help=f"answers per article and model (default {DEFAULT_RUNS})")
    evaluate.add_argument("--out", type=Path, metavar="FILE",
                          help=f"score file to write (default {DEFAULT_SCORES_DIR}/DATE_prompt-VERSION.json)")
    evaluate.add_argument("--compare", type=Path, metavar="FILE", help="an earlier score file to compare with")

    review = commands.add_parser("review", help="list doubtful reports, or accept or reject them")
    review.add_argument("--accept", type=int, nargs="+", default=[], metavar="ID", help="keep on the map")
    review.add_argument("--reject", type=int, nargs="+", default=[], metavar="ID",
                        help="take off the map (kept in the database)")

    reextract = commands.add_parser(
        "reextract", help="re-extract stored articles whose answer came from another model or prompt version")
    reextract.add_argument("--dry-run", action="store_true", help="list what would be re-extracted; change nothing")

    gazetteer = commands.add_parser(
        "gazetteer", help="official boundaries (GADM or geoBoundaries): list what is loaded, or load a file")
    gazetteer_commands = gazetteer.add_subparsers(dest="gazetteer_command")
    gazetteer_commands.add_parser("list", help="what is loaded (the default)")
    load_file = gazetteer_commands.add_parser(
        "load", help="load a GADM or geoBoundaries GeoJSON file (or a .zip holding one), level 1 or 2")
    load_file.add_argument("file", type=Path, help="e.g. gadm41_IND_2.json.zip or geoBoundaries-IND-ADM2.geojson")
    load_file.add_argument("--country", metavar="CC",
                           help="two-letter ISO country for areas whose code isn't an ISO country (GADM's Z01...)")
    load_file.add_argument("--replace", action="store_true",
                           help="remove another source's areas in the same countries")

    commands.add_parser(
        "locate", help="geocode every stored report again (through the cache) and give it its area codes and checks")

    commands.add_parser("merge", help="merge every stored report into events again (after changing DT_MERGE_KM, "
                                      "DT_MERGE_DAYS or the boundaries)")
    events = commands.add_parser("events", help="list merged events, show one's timeline, or split and join by hand")
    event_commands = events.add_subparsers(dest="events_command")
    event_commands.add_parser("list", help="events with more than one report (the default)")
    show = event_commands.add_parser("show", help="an event's values and every report's figures, by date")
    show.add_argument("event", type=int, metavar="ID")
    split_cmd = event_commands.add_parser("split", help="take reports out of their events, each into its own")
    split_cmd.add_argument("reports", type=int, nargs="+", metavar="REPORT")
    join_cmd = event_commands.add_parser("join", help="put reports into an event")
    join_cmd.add_argument("event", type=int, metavar="EVENT")
    join_cmd.add_argument("reports", type=int, nargs="+", metavar="REPORT")
    near = event_commands.add_parser("near", help="events within N km of a point, an event, or a road, river or site")
    near.add_argument("--km", type=float, required=True, metavar="N", help="how far, in kilometres")
    target = near.add_mutually_exclusive_group(required=True)
    target.add_argument("--point", metavar="LAT,LON", help="a latitude and longitude, e.g. 26.14,91.74")
    target.add_argument("--event", type=int, metavar="ID", help="an event: its road, river or site, else its point")
    target.add_argument("--landmark", metavar="TEXT",
                        help="the roads, rivers and sites with a line whose name contains TEXT, e.g. Brahmaputra")

    copy_db = commands.add_parser(
        "copy-db", help="copy every row of another database (e.g. your SQLite file) into the configured, empty one")
    copy_db.add_argument("--from", dest="source", required=True, metavar="URL",
                         help="e.g. sqlite:///data/disaster_tracker.db")

    fetch = commands.add_parser(
        "fetch", help="list the sources in sources.toml, download new pages and ingest the disaster news")
    fetch.add_argument("--source", action="append", metavar="NAME", help="only this source; repeat for several")
    fetch.add_argument("--max-articles", type=int, default=DEFAULT_MAX_ARTICLES, metavar="N",
                       help=f"send at most N articles to the LLM; the rest wait for the next run "
                            f"(default {DEFAULT_MAX_ARTICLES})")
    fetch.add_argument("--stop-after", type=int, default=DEFAULT_STOP_AFTER, metavar="N",
                       help=f"stop after N LLM or database failures in a row (default {DEFAULT_STOP_AFTER})")

    commands.add_parser("sources", help="each source in sources.toml, its last listing and its items' statuses")

    schedule = commands.add_parser(
        "schedule", help="run `dtrack fetch` every N minutes: show the job, install or remove it, or its status")
    schedule.add_argument("--every", type=int, metavar="MINUTES", help="how often (at least 15)")
    schedule.add_argument("--max-articles", type=int, metavar="N", help="passed on to `dtrack fetch`")
    change = schedule.add_mutually_exclusive_group()
    change.add_argument("--install", action="store_true", help="install the job (macOS: a launchd agent)")
    change.add_argument("--remove", action="store_true", help="remove the installed job")

    summary = commands.add_parser("summary", help="a Markdown summary of one day's or seven days' events, each "
                                                  "figure with its article")
    summary.add_argument("period", choices=(DAY, WEEK), help="day: one day; week: the seven days ending on DATE")
    summary.add_argument("date", nargs="?", type=_iso_date, metavar="DATE",
                         help="the (last) day, YYYY-MM-DD (default: yesterday)")
    summary.add_argument("--out", type=Path, metavar="FILE",
                         help="write it here (default: summaries/day-DATE.md or week-DATE.md in the data folder)")

    dashboard = commands.add_parser("dashboard", help="the web dashboard: map, filters, timelines and summaries")
    dashboard.add_argument("--port", type=int, default=DEFAULT_PORT, metavar="N", help=f"default {DEFAULT_PORT}")
    dashboard.add_argument("--host", default=DEFAULT_HOST, metavar="ADDRESS",
                           help=f"where to listen (default {DEFAULT_HOST}: this computer only). There is no login: "
                                f"anyone who can reach the address reads everything")
    return parser


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a date: write it as YYYY-MM-DD") from None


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

    version = f" ({result.model_version})" if result.model_version else ""
    print(f"\nFound {len(result.outcomes)} event(s) in article #{result.article_id} "
          f"(model {result.model}{version}, prompt {result.prompt_version})")
    if result.cached:
        print("The LLM answer was a stored one from an earlier run: no request was made.")
    for outcome in result.outcomes:
        _print_outcome(outcome)
    if pending := sum(1 for o in result.outcomes if o.review_status == "pending"):
        print(f"\n{pending} event(s) need a look: run `dtrack review`.")


def _print_outcome(outcome: ReportOutcome) -> None:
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
        if outcome.admin:
            print(f"  area: {outcome.admin.describe()}")
    elif geo.status == "error":
        print(f"  coords: GEOCODING ERROR, saved without a point ({geo.error})")
    else:
        print("  coords: NOT FOUND (saved without a point)")
    print(f"  {e.summary}")
    review = "  (needs review)" if outcome.review_status == "pending" else ""
    print(f"  confidence: {outcome.confidence}{review}")
    for flag in outcome.flags:
        print(f"    ! {flag.message}")
    if (placed := outcome.placement) is not None:                 # S005-6.3
        if placed.status == "merged":
            print(f"  event: joined #{placed.event_id} (now {placed.reports} reports): {placed.note}")
        else:
            print(f"  event: new #{placed.event_id}")


def _print_item(done: ItemResult) -> None:
    head = f"[{done.number}/{done.total}] {done.item.label}:"
    r = done.result
    if done.status == "saved" and r is not None:
        reused = " (stored LLM answer, no request)" if r.cached else ""
        pending = sum(1 for o in r.outcomes if o.review_status == "pending")
        review = f", {pending} to review" if pending else ""
        joined = sum(1 for o in r.outcomes if o.placement and o.placement.status == "merged")
        merged = f", {joined} joined existing events" if joined else ""                # S005-6.3
        print(f"{head} saved as article #{r.article_id}, {len(r.outcomes)} event(s), {done.mapped} mapped"
              f"{merged}{reused}{review}")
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


def _locator(sessions: sessionmaker[Session], search: SearchFn, geometry: GeometryFn | None) -> Locator:
    """Gazetteer lookups and landmark lines (spec 004). Lines come from Nominatim unless a test gives a fake."""
    if geometry is None and isinstance(search, NominatimClient):
        geometry = search.geometry
    return Locator(Gazetteer(sessions), geometry, sessions)


def _export(settings: Settings, sessions: sessionmaker[Session]) -> int:
    """Both map layers: points, and lines and areas (S004-6.3). Returns the number of points."""
    return export_geojson(sessions, settings.geojson_path, settings.landmarks_path)


def _rules(settings: Settings) -> MergeRules:
    return MergeRules(km=settings.merge_km, days=settings.merge_days)


def _cached_search(settings: Settings, sessions: sessionmaker[Session], search: SearchFn) -> CachedSearch:
    return CachedSearch(search, sessions, max_age=timedelta(days=settings.geocode_cache_days))


def main(argv: list[str] | None = None, *, extractor: Extractor | None = None,
         search: SearchFn | None = None, settings: Settings | None = None, sleep: Sleep | None = None,
         geometry: GeometryFn | None = None, lister: Lister | None = None, fetcher: Fetcher | None = None,
         system: str | None = None, agent: LaunchAgent | None = None, launcher: Launcher | None = None) -> int:
    """Entry point. `extractor`, `search`, `geometry`, `settings`, `sleep`, `lister`, `fetcher`, `system`, `agent`
    and `launcher` let tests run it offline, not waiting, without touching the real launchd or starting a server."""
    args = _build_parser().parse_args(argv)
    if args.command == "schedule":           # needs no database (S006-8.2)
        return _schedule(args, settings, system or platform.system(), agent)
    try:
        settings = settings or load_settings()
        engine = make_engine(settings.database_url)
        init_db(engine)
    except (ConfigError, DatabaseError) as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    sessions = session_factory(engine)

    if args.command == "copy-db":
        return _copy_db(args, settings, engine, sessions)

    if args.command == "export":
        count = _export(settings, sessions)
        print(f"{count} current mapped event(s) written to {settings.geojson_path}")
        return EXIT_OK
    if args.command == "regeocode":
        return _regeocode(settings, sessions, search, sleep, geometry)
    if args.command == "gazetteer":
        return _gazetteer(args, sessions)
    if args.command == "locate":
        return _locate(settings, sessions, search, sleep, geometry)
    if args.command == "merge":
        return _merge(settings, sessions)
    if args.command == "events":
        return _events(args, settings, sessions)
    if args.command == "batch":
        return _batch(args, settings, sessions, extractor, search, sleep, geometry)
    if args.command == "eval":
        return _eval(args, settings, sessions, extractor, sleep)
    if args.command == "review":
        return _review(args, settings, sessions)
    if args.command == "reextract":
        return _reextract(args, settings, sessions, extractor, search, sleep, geometry)
    if args.command == "fetch":
        return _fetch(args, settings, sessions, extractor, search, sleep, geometry, lister, fetcher)
    if args.command == "sources":
        return _sources(settings, sessions)
    if args.command == "summary":
        return _summary(args, settings, sessions)
    if args.command == "dashboard":
        return _dashboard(args, settings, launcher or StreamlitLauncher())
    return _ingest(args, settings, sessions, extractor, search, sleep, geometry)


def _ingest(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
            extractor: Extractor | None, search: SearchFn | None, sleep: Sleep | None,
            geometry: GeometryFn | None) -> int:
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
    locator = _locator(sessions, cached_search.inner, geometry)
    try:
        result = ingest_article(sessions, text, extractor=logged, search=cached_search, meta=meta, locator=locator,
                                rules=_rules(settings))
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
    count = _export(settings, sessions)
    if not result.duplicate:
        print(f"\nSaved to {shown(settings.database_url)}. {count} current mapped event(s) in {settings.geojson_path}")
        print("Always check the 'matched' line above: the map lookup can pick the wrong place with the same name.")
    return EXIT_OK


def _batch(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
           extractor: Extractor | None, search: SearchFn | None, sleep: Sleep | None,
           geometry: GeometryFn | None) -> int:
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

    locator = _locator(sessions, cached_search.inner, geometry)

    def ingest(item: BatchItem) -> IngestResult:
        return ingest_article(sessions, item.text or "", extractor=logged, search=cached_search, meta=item.meta,
                              locator=locator, rules=_rules(settings))

    summary = run_batch(items, ingest, stop_after=args.stop_after, on_item=_print_item, on_warning=_warn)
    count = _export(settings, sessions)
    _print_summary(summary, args.stop_after)
    print(f"{count} current mapped event(s) in {settings.geojson_path}")
    if summary.interrupted:
        return EXIT_INTERRUPTED
    return EXIT_OK if summary.all_done else EXIT_FAILED


def _regeocode(settings: Settings, sessions: sessionmaker[Session], search: SearchFn | None,
               sleep: Sleep | None, geometry: GeometryFn | None) -> int:
    if search is None:
        search = NominatimClient(settings.nominatim_url, settings.nominatim_user_agent, sleep=sleep)
    outcomes = regeocode_failed(sessions, _cached_search(settings, sessions, search),
                                _locator(sessions, search, geometry))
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
    if fixed:
        _print_merge(_merge_all(settings, sessions), heading="\nMerged again with the new points:")   # S005-4.4
    count = _export(settings, sessions)
    print(f"\n{len(outcomes)} report(s) with a geocoding error: {fixed} fixed, {not_found} not found, "
          f"{failing} still failing. {count} current mapped event(s) in {settings.geojson_path}")
    return EXIT_OK if failing == 0 else EXIT_FAILED


# ------------------------------------------------------------------------ spec 003 ----

def _eval(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
          extractor: Extractor | None, sleep: Sleep | None) -> int:
    """S003-4.1–4.7: score each model against the gold set and record the score."""
    models = args.model or [settings.llm_model]
    try:
        gold = load_gold(args.gold)
        for model in models:
            check_model_is_pinned(model)
        if args.runs < 1:
            raise ConfigError("--runs must be 1 or more")
        previous = load_score_file(args.compare) if args.compare else None
    except (GoldError, ConfigError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    missing = plan(sessions, gold, models, args.runs)
    wanted = len(gold.articles) * args.runs * len(models)
    print(f"{len(gold.articles)} articles × {args.runs} run(s) × {len(models)} model(s) = {wanted} answers: "
          f"{wanted - sum(missing.values())} stored, {sum(missing.values())} to request.")

    def make_extractor(model: str) -> LoggedExtractor:
        inner = extractor if extractor is not None else GeminiExtractor(model, settings.require_api_key())
        return LoggedExtractor(inner, sessions, requested_model=model, sleep=sleep)

    try:
        record = run_eval(sessions, gold, models, args.runs, make_extractor, missing)
    except ConfigError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as err:
        print(f"error: a request failed, so no score was written. The answers received are kept in the log, "
              f"so running the same command again doesn't pay for them. ({describe(err)})", file=sys.stderr)
        return EXIT_FAILED

    out = args.out or default_out_path(DEFAULT_SCORES_DIR, date.today())
    write_score_file(out, record)
    print("\n".join(report(record)))
    if previous is not None:
        print("\n" + "\n".join(compare(previous, record)))
    print(f"\nScore written to {out}")
    return EXIT_OK


def _review(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session]) -> int:
    """S003-6.3, 6.4: list the queue, or accept / reject reports."""
    if args.accept or args.reject:
        if both := sorted(set(args.accept) & set(args.reject)):
            print(f"error: report {', '.join(map(str, both))} can't be both accepted and rejected", file=sys.stderr)
            return EXIT_USAGE
        try:
            decide(sessions, {**dict.fromkeys(args.accept, ACCEPTED), **dict.fromkeys(args.reject, REJECTED)})
        except UnknownReports as err:
            print(f"error: {err}", file=sys.stderr)
            return EXIT_USAGE
        count = _export(settings, sessions)
        for ids, word in ((args.accept, "accepted"), (args.reject, "rejected (off the map, kept in the database)")):
            if ids:
                print(f"Report(s) {', '.join(map(str, ids))} {word}.")
        print(f"{count} current mapped event(s) in {settings.geojson_path}")
        return EXIT_OK

    queue = pending_reports(sessions)
    for item in queue:
        where = f" | {item.url}" if item.url else ""
        print(f"\nreport #{item.report_id} (article #{item.article_id}{where})")
        print(f"  {item.hazard} | {item.where} | {item.date}")
        print("  " + " | ".join(f"{k}: {v}" for k, v in item.figures.items()))
        print(f"  confidence: {item.confidence}")
        for message in item.messages:
            print(f"    ! {message}")
        for sentence in item.sentences:
            print(f"  > {sentence}")
    print(f"\n{len(queue)} report(s) to review." + (
        " Keep one on the map with `dtrack review --accept ID`, or take it off with `dtrack review --reject ID`."
        if queue else ""))
    return EXIT_OK


def _reextract(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
               extractor: Extractor | None, search: SearchFn | None, sleep: Sleep | None,
               geometry: GeometryFn | None) -> int:
    """S003-7.1–7.5: bring stored articles up to the configured model and prompt."""
    from disaster_tracker.extract import PROMPT_VERSION

    planned, up_to_date = outdated(sessions, settings.llm_model)
    target = f"{settings.llm_model}, prompt {PROMPT_VERSION}"
    if args.dry_run or not planned:
        for p in planned:
            stored = "stored answer" if p.stored else "needs a request"
            print(f"article #{p.article_id}: was {p.was} ({stored})")
        requests = sum(1 for p in planned if not p.stored)
        print(f"\n{len(planned)} article(s) to re-extract with {target} ({requests} need a new request); "
              f"{up_to_date} already up to date.")
        return EXIT_OK

    try:
        logged, cached_search = _services(settings, sessions, extractor, search, sleep)
    except ConfigError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    locator = _locator(sessions, cached_search.inner, geometry)

    def one(article_id: int) -> Reextracted:
        return reextract_article(sessions, article_id, extractor=logged, search=cached_search, locator=locator,
                                 rules=_rules(settings))

    def done(number: int, r: Reextracted) -> None:
        reused = " (stored answer, no request)" if r.cached else ""
        print(f"[{number}/{len(planned)}] article #{r.article_id}: {len(r.outcomes)} event(s){reused}")
        for line in r.changes or ["no figure changed"]:
            print(f"    {line}")

    def failed(number: int, p: Planned, error: str) -> None:
        print(f"[{number}/{len(planned)}] article #{p.article_id}: FAILED, left as it was: {error}")

    summary = run_reextract(planned, one, on_done=done, on_failed=failed, on_warning=_warn)
    count = _export(settings, sessions)
    print(f"\n{summary.done} re-extracted with {target}, {up_to_date} already up to date, {summary.failed} failed, "
          f"{summary.not_attempted} not attempted. {count} current mapped event(s) in {settings.geojson_path}")
    if summary.stopped:
        print("Stopped after 3 failures in a row: the LLM or the database looks unavailable. Run it again later: "
              "finished articles are skipped.", file=sys.stderr)
    if summary.interrupted:
        print("Interrupted. Finished articles are kept; run it again to do the rest.", file=sys.stderr)
        return EXIT_INTERRUPTED
    return EXIT_OK if summary.failed == 0 and summary.not_attempted == 0 else EXIT_FAILED


# ------------------------------------------------------------------------ spec 004 ----

LEVEL_NAMES = {1: "state", 2: "district"}


def _gazetteer(args: argparse.Namespace, sessions: sessionmaker[Session]) -> int:
    """S004-1.1–1.7: load a boundary file, or list what is loaded. No key, no network."""
    if args.gazetteer_command == "load":
        try:
            result = load(sessions, read_boundary_file(args.file, country=args.country), replace=args.replace)
        except (BoundaryFileError, GazetteerConflict) as err:
            print(f"error: {err}", file=sys.stderr)
            return EXIT_USAGE
        kind = LEVEL_NAMES[result.level]
        print(f"Loaded {result.count} {kind} area(s) (level {result.level}) for "
              f"{', '.join(c.upper() for c in result.countries)} from {args.file.name} as source {result.source}.")
        if result.repaired:
            print(f"{result.repaired} invalid polygon(s) were repaired.")
        if result.removed_other_sources:
            print(f"{result.removed_other_sources} area(s) of another source were removed (--replace).")
        if result.parents_filled:
            print(f"{result.parents_filled} district(s) were given the state that contains them.")
        print("Run `dtrack locate` to give stored reports their area codes and location checks.")
        return EXIT_OK

    rows = loaded(sessions)
    for row in rows:
        print(f"{row.source:14} {row.country_code.upper():3} level {row.level} ({LEVEL_NAMES[row.level]}): "
              f"{row.count:5} area(s) from {row.source_file}, loaded {row.loaded_at:%Y-%m-%d %H:%M} UTC")
    if not rows:
        print("No boundaries loaded. Download GADM or geoBoundaries files and run "
              "`dtrack gazetteer load FILE` (see the README).")
    return EXIT_OK


def _locate(settings: Settings, sessions: sessionmaker[Session], search: SearchFn | None, sleep: Sleep | None,
            geometry: GeometryFn | None) -> int:
    """S004-7.1–7.3: every stored report geocoded again through the cache, given codes and checks."""
    if search is None:
        search = NominatimClient(settings.nominatim_url, settings.nominatim_user_agent, sleep=sleep)
    cached = _cached_search(settings, sessions, search)
    results = locate_stored(sessions, cached, _locator(sessions, search, geometry))
    for r in results:
        if r.status == "changed":
            print(f"report #{r.report_id} ({r.where}):")
            for line in r.changes:
                print(f"    {line}")
        elif r.status == "failed":
            print(f"report #{r.report_id} ({r.where}): geocoding failed, left as it was: {r.error}")
    changed = sum(r.status == "changed" for r in results)
    failed = sum(r.status == "failed" for r in results)
    _print_merge(_merge_all(settings, sessions), heading="\nMerged again with the new points:")       # S005-4.4
    count = _export(settings, sessions)
    unchanged = len(results) - changed - failed
    print(f"\n{len(results)} report(s): {changed} changed, {unchanged} unchanged, {failed} failed "
          f"({cached.misses} Nominatim request(s), {cached.hits} answered from the cache). "
          f"{count} current mapped event(s) in {settings.geojson_path}")
    return EXIT_OK if failed == 0 else EXIT_FAILED


# ------------------------------------------------------------------------ spec 005 ----

def _merge_all(settings: Settings, sessions: sessionmaker[Session]) -> MergeResult:
    with sessions.begin() as session:
        return merge_all(session, _rules(settings))


def _print_merge(result: MergeResult, heading: str | None = None) -> None:
    """S005-4.3: each event whose reports changed, each event removed, and the counts."""
    if result.changes and heading:
        print(heading)
    for change in result.changes:
        before = ", ".join(map(str, change.before)) or "none"
        if change.after:
            print(f"event #{change.event_id}: reports {before} → {', '.join(map(str, change.after))}")
        else:
            print(f"event #{change.event_id}: removed (its reports {before} are in other events now)")
    print(f"{result.reports} report(s) in {result.events} event(s); {result.merged_events} event(s) merge more "
          f"than one report.")


def _merge(settings: Settings, sessions: sessionmaker[Session]) -> int:
    """S005-4.1–4.3: every stored report merged again, in saved order. No key, no network."""
    _print_merge(_merge_all(settings, sessions))
    count = _export(settings, sessions)
    print(f"{count} current mapped event(s) in {settings.geojson_path}")
    return EXIT_OK


def _figure(latest: int | None, highest: int | None) -> str:
    if latest is None:
        return "not reported"
    return f"{latest:,}" + (f" (highest {highest:,})" if highest is not None and highest != latest else "")


def _dates(view: EventView) -> str:
    if view.first_date and view.last_date and view.first_date != view.last_date:
        return f"{view.first_date} → {view.last_date}"
    return view.first_date or "no date"


def _print_event_line(view: EventView) -> None:
    figures = " | ".join(f"{name.replace('_', ' ')} {_figure(*values)}" for name, values in view.figures.items()
                         if values[0] is not None)
    print(f"#{view.event_id} {view.hazard} | {view.where} | {_dates(view)} | {len(view.timeline)} reports"
          + (f" | {figures}" if figures else ""))


def _print_event(view: EventView) -> None:
    """S005-6.2: the values, then one line per report in reported-date order."""
    current = "" if view.is_current else "  [OLD EVENT - not mapped]"
    print(f"event #{view.event_id}: {view.hazard} | {view.where} | {_dates(view)}{current}")
    for name, values in view.figures.items():
        print(f"  {name.replace('_', ' ')}: {_figure(*values)}")
    last = view.last_reported_on.isoformat() if view.last_reported_on else "unknown"
    print(f"  confidence: {view.confidence} | {len(view.timeline)} report(s), last reported {last}")
    print("\nTimeline (reported date: the article's publication date; * = it has none, so the event's date, "
          "else the day it was saved):")
    for t in view.timeline:
        figures = ", ".join(f"{k.replace('_', ' ')} {v:,}" for k, v in t.figures.items() if v is not None)
        how = t.merge_status or "new"
        note = f": {t.merge_note}" if t.merge_note else ""
        review = f"  [{t.review_status}]" if t.review_status else ""
        print(f"  {t.reported_on.isoformat()}{'*' if t.estimated else ' '} report #{t.report_id} "
              f"(article #{t.article_id}{', ' + t.source if t.source else ''}) | {figures or 'no figures'} | "
              f"{how}{note}{review}")


def _near(args: argparse.Namespace, sessions: sessionmaker[Session]) -> int:
    """S007-5.1–5.3: events within N km of a point, an event, or a road, river or site."""
    try:
        if args.point is not None:
            target = point_target(*parse_point(args.point))
        elif args.event is not None:
            target = event_target(sessions, args.event)
        else:
            target = landmark_target(sessions, args.landmark)
        found = events_near(sessions, target, args.km)
    except NearError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    if target.matched:
        print(f"{len(target.matched)} road(s), river(s) or site(s) match {target.description}:")
        for line in target.matched:
            print(f"  {line}")
    print(f"Events within {args.km:g} km of {target.description}, nearest first:")
    for n in found:
        past = "" if n.is_current else "  (past)"
        print(f"  {n.km:7.1f} km  #{n.event_id} {n.hazard} | {n.where} | {n.date or 'no date'}{past}")
    print(f"{len(found)} event(s).")
    return EXIT_OK


def _events(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session]) -> int:
    """S005-5, 6.1, 6.2: list merged events, show one, or split and join by hand. S007-5: events near a place."""
    if args.events_command == "near":
        return _near(args, sessions)
    if args.events_command == "show":
        view = event_view(sessions, args.event)
        if view is None:
            print(f"error: no event with ID {args.event}", file=sys.stderr)
            return EXIT_USAGE
        _print_event(view)
        return EXIT_OK
    if args.events_command in ("split", "join"):
        try:
            if args.events_command == "split":
                placed = split(sessions, args.reports)
                for report_id, event_id in placed.items():
                    print(f"report #{report_id} is now alone in event #{event_id}.")
            else:
                join(sessions, args.event, args.reports)
                print(f"Report(s) {', '.join(map(str, args.reports))} are now in event #{args.event}.")
        except UnknownIds as err:
            print(f"error: {err}", file=sys.stderr)
            return EXIT_USAGE
        print("Automatic merging will leave the reports of these events where they are.")
        count = _export(settings, sessions)
        print(f"{count} current mapped event(s) in {settings.geojson_path}")
        return EXIT_OK

    views, total = merged_events(sessions)
    for view in views:
        _print_event_line(view)
    print(f"\n{total} event(s); {len(views)} merge more than one report." + (
        " See one with `dtrack events show ID`." if views else ""))
    return EXIT_OK



# ------------------------------------------------------------------------ spec 007 ----

def _copy_db(args: argparse.Namespace, settings: Settings, engine, sessions: sessionmaker[Session]) -> int:
    """S007-4.1–4.5: every row of another database into the configured one, checked, then the map rebuilt."""
    print(f"Copying {shown(args.source)} into {shown(settings.database_url)} …")
    try:
        result = copy_database(source_engine(args.source), engine)
    except (CopyRefused, DatabaseError) as err:
        print(f"error: nothing was copied: {err}", file=sys.stderr)
        return EXIT_USAGE
    except CopyFailed as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_FAILED
    for table, count in result.counts.items():
        print(f"  {table}: {count} row(s)")
    print(f"Every row was read back and matched the source. {sum(result.counts.values())} row(s) copied.")
    count = _export(settings, sessions)
    print(f"{count} current mapped event(s) in the map tables and {settings.geojson_path}")
    return EXIT_OK


# ------------------------------------------------------------------------ spec 008 ----

def _summary(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session]) -> int:
    """S008-1.1, 1.7, 1.8: a day's or a week's summary, printed and written. Reads only."""
    today = date.today()
    last = args.date or today - timedelta(days=1)
    if last > today:
        print(f"error: {last.isoformat()} is after today: a summary is of days that have begun", file=sys.stderr)
        return EXIT_USAGE
    period = Period.of(args.period, last)
    text = to_markdown(build_summary(sessions, period))
    path = args.out or settings.data_dir / "summaries" / period.file_name
    write_atomically(path, text)
    print(text, end="")
    print(f"Written to {path}", file=sys.stderr)     # stderr: `dtrack summary day > file.md` stays clean
    return EXIT_OK


def _dashboard(args: argparse.Namespace, settings: Settings, launcher: Launcher) -> int:
    """S008-2.1–2.3: start the page on this computer (or --host), with Streamlit's statistics off."""
    if not 1 <= args.port <= 65535:
        print(f"error: --port {args.port}: a port is a number from 1 to 65535", file=sys.stderr)
        return EXIT_USAGE
    host = args.host.strip()
    if not launcher.port_free(host, args.port):
        print(f"error: can't listen on {host} port {args.port}: another program is using it, or {host} is not an "
              f"address of this computer. Choose another with --port.", file=sys.stderr)
        return EXIT_USAGE
    if not is_local(host):
        _warn(f"the dashboard listens on {host}: anyone who can reach this computer on port {args.port} can read "
              f"every article and report. There is no login.")
    where = address(host, args.port)
    if host in ("0.0.0.0", "::"):
        where = f"port {args.port} of every address of this computer ({address('localhost', args.port)} on it)"
    print(f"Dashboard of {shown(settings.database_url)} at {where}. It only reads the database. Control+C stops it.",
          flush=True)
    launcher.run(streamlit_command(host, args.port), child_environment(settings))
    return EXIT_OK


# ------------------------------------------------------------------------ spec 006 ----

def _status(status: str) -> str:
    return status.replace("_", " ")


def _print_listing(listing: Listing) -> None:
    head = f"  {listing.source.name} ({listing.source.kind}):"
    if listing.status == "ok":
        print(f"{head} {listing.items} listed, {listing.new_items} new")
    elif listing.status == "skipped":
        print(f"{head} skipped: {listing.error}")
    else:
        print(f"{head} FAILED: {listing.error}")


def _print_processed(done: Processed) -> None:
    """S006-7.4: one line per item: its status and why, its language, its title (or URL)."""
    head = f"  [{done.number}/{done.total}]"
    language = f" [{done.language}]" if done.language else ""
    label = f" | {done.title or done.url}"
    r = done.result
    if done.status == "ingested" and r is not None:
        joined = f", {done.joined} joined existing events" if done.joined else ""
        pending = sum(1 for o in r.outcomes if o.review_status == "pending")
        review = f", {pending} to review" if pending else ""
        reused = " (stored LLM answer, no request)" if r.cached else ""
        print(f"{head} ingested as article #{r.article_id}, {len(r.outcomes)} event(s){joined}{review}{reused}"
              f"{language}{label}")
    elif done.status == "pending":
        print(f"{head} left for the next run: {done.detail}{label}")
    else:
        failed = done.status in ("failed", "gave_up")
        status = _status(done.status).upper() if failed else _status(done.status)
        print(f"{head} {status}: {done.detail}{language}{label}")


def _print_fetch_summary(summary: FetchSummary, stop_after: int, sources_path: Path) -> None:
    statuses = summary.statuses
    parts = ", ".join(f"{n} {_status(s)}" for s, n in sorted(statuses.items(), key=lambda kv: (-kv[1], kv[0])))
    left = f" {summary.not_reached} item(s) left pending for the next run." if summary.not_reached else ""
    joined = f", {summary.joined} joined existing events" if summary.joined else ""
    print(f"\n{len(summary.processed)} item(s) processed{': ' + parts if parts else ''}.{left} "
          f"{summary.sent_to_llm} article(s) sent to the LLM; {summary.events} event(s) saved{joined}.")
    for language, count in sorted(summary.unknown_languages.items()):                    # S006-5.4
        print(f"{count} irrelevant article(s) in '{language}', a language with no hazard words: add some under "
              f"[keywords] in {sources_path} if they might be disaster news.")
    if summary.stopped:
        print(f"Stopped after {stop_after} failures in a row: the LLM or the database looks unavailable "
              "(a spent daily quota, say). The items not reached wait for the next run.", file=sys.stderr)
    if summary.interrupted:
        print("Interrupted. Articles already saved are kept; the rest wait for the next run.", file=sys.stderr)


def _fetch(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session],
           extractor: Extractor | None, search: SearchFn | None, sleep: Sleep | None,
           geometry: GeometryFn | None, lister: Lister | None, fetcher: Fetcher | None) -> int:
    """S006-2, 3, 4, 5, 7, 8.1: list the sources, process pending items, export, one run at a time."""
    try:
        if args.max_articles < 1 or args.stop_after < 1:
            raise ConfigError("--max-articles and --stop-after must be 1 or more")
        loaded = load_sources(settings.sources_path)
        sources = loaded.named(args.source) if args.source else loaded.sources
        logged, cached_search = _services(settings, sessions, extractor, search, sleep)
    except (ConfigError, SourcesError) as err:                                         # S006-1.2
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    if fetcher is None:
        fetcher = PoliteFetcher(settings.fetch_user_agent, sleep=sleep)
    if lister is None:
        assert isinstance(fetcher, PoliteFetcher)
        lister = Listers(fetcher, GdeltClient(settings.fetch_user_agent, sleep=sleep),
                         ReliefWebClient(settings.reliefweb_appname, settings.fetch_user_agent, sleep=sleep))
    locator = _locator(sessions, cached_search.inner, geometry)

    def ingest(text: str, meta: ArticleMeta) -> IngestResult:
        return ingest_article(sessions, text, extractor=logged, search=cached_search, meta=meta, locator=locator,
                              rules=_rules(settings))

    try:
        with run_lock(settings.data_dir):                                                 # S006-8.1
            print(f"Listing {len(sources)} source(s):")
            summary = run_fetch(
                sessions, sources, lister=lister, fetcher=fetcher, ingest=ingest, keywords=loaded.keywords,
                max_articles=args.max_articles, stop_after=args.stop_after, on_listing=_print_listing,
                on_queue=lambda n: print(f"Processing {n} pending item(s), newest first, at most "
                                         f"{args.max_articles} to the LLM:"),
                on_item=_print_processed, on_warning=_warn)
            count = _export(settings, sessions)
    except LockBusy as err:
        print(f"{err}. This run changed nothing.")
        return EXIT_OK
    _print_fetch_summary(summary, args.stop_after, settings.sources_path)
    print(f"{count} current mapped event(s) in {settings.geojson_path}")
    if summary.interrupted:
        return EXIT_INTERRUPTED
    return EXIT_OK if summary.ok else EXIT_FAILED


def _sources(settings: Settings, sessions: sessionmaker[Session]) -> int:
    """S006-1.3: each source, its items by status and its last listing. No request, no key."""
    try:
        loaded = load_sources(settings.sources_path)
    except SourcesError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    for state in source_states(sessions, loaded.sources):
        s = state.source
        print(f"{s.name} ({s.kind}) {s.describe()}")
        if state.last_ok is None:
            line = "never listed"
        else:
            line = (f"last listed {state.last_ok.listed_at:%Y-%m-%d %H:%M} UTC: {state.last_ok.items} items, "
                    f"{state.last_ok.new_items} new")
        if state.last is not None and state.last.status != "ok":
            line += f" | last attempt {state.last.listed_at:%Y-%m-%d %H:%M} UTC {state.last.status.upper()}: " \
                    f"{state.last.error}"
        items = ", ".join(f"{n} {_status(st)}" for st, n in sorted(state.statuses.items(),
                                                                    key=lambda kv: (-kv[1], kv[0])))
        print(f"  {line} | items: {items or 'none'}")
    if loaded.keywords:
        extra = "; ".join(f"{lang}: {', '.join(words)}" for lang, words in sorted(loaded.keywords.items()))
        print(f"Extra hazard words: {extra}")
    return EXIT_OK


def _schedule(args: argparse.Namespace, settings: Settings | None, system: str, agent: LaunchAgent | None) -> int:
    """S006-8.2–8.4: print the job, install or remove it (macOS), or say whether it is installed."""
    try:
        settings = settings or load_settings()
        if args.install and args.every is None:
            raise ScheduleError("--install needs --every MINUTES")
        if args.max_articles is not None and args.max_articles < 1:
            raise ScheduleError("--max-articles must be 1 or more")
        job = None if args.every is None else Job(
            args.every, Path.cwd(), sys.executable, (settings.data_dir / LOG_FILE).absolute(), args.max_articles)
        macos = system == "Darwin"
        if not macos and job is not None:
            line = job.crontab_line()
    except (ConfigError, ScheduleError) as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE

    if not macos:                                                                          # S006-8.3
        if args.install or args.remove:
            what = (f"add this line with `crontab -e`:\n{line}" if args.install else
                    "delete the line that runs `-m disaster_tracker fetch` with `crontab -e`.")
            print(f"error: dtrack installs a schedule only on macOS. On {system or 'this system'}, {what}",
                  file=sys.stderr)
            return EXIT_USAGE
        if job is None:
            print("dtrack can't see cron jobs: `crontab -l` lists them. `dtrack schedule --every MINUTES` prints "
                  "the line to add.")
        else:
            print(f"Add this line with `crontab -e`:\n{line}")
        return EXIT_OK

    agent = agent or LaunchAgent(Path.home(), os.getuid())
    try:
        if args.remove:
            print(f"Removed {agent.path}." if agent.remove() else "No schedule was installed.")
            return EXIT_OK
        if args.install:
            assert job is not None
            path = agent.install(job)
            print(f"Installed {path}: `dtrack fetch` runs every {job.minutes} minutes in {job.folder}, the first "
                  f"time in {job.minutes} minutes. Output: {job.log}. Remove it with `dtrack schedule --remove`.")
            return EXIT_OK
    except (OSError, ScheduleError) as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    if job is not None:
        print(f"The launchd agent for {agent.path}:\n")
        print(job.plist().decode("utf-8"))
        print("Install it with `dtrack schedule --every MINUTES --install`.")
        return EXIT_OK
    status = agent.status()
    if not status.installed:
        print("No schedule is installed. `dtrack schedule --every MINUTES --install` makes one.")
    else:
        loaded = "loaded" if status.loaded else "NOT loaded (log out and in, or install it again)"
        print(f"Installed: {agent.path}, {loaded}. `dtrack fetch` runs every {status.minutes} minutes in "
              f"{status.folder}: {' '.join(status.arguments)}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
