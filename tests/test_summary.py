"""Spec 008, R1 and R5.1: summaries of a day or a week."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, update

from conftest import SPEC008_HITS, hit, ingest_report, load_assam_gazetteer, make_event
from disaster_tracker.cli import EXIT_OK, EXIT_USAGE, main
from disaster_tracker.merge import refresh_events
from disaster_tracker.models import Article, Base, SourceRun
from disaster_tracker.review import REJECTED, decide
from disaster_tracker.summary import (
    DAY,
    WEEK,
    Period,
    build_summary,
    figure_totals,
    md,
    safe_url,
    to_markdown,
    total_text,
)

MADE_AT = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
# Text an article or the LLM could give: Markdown, HTML, math, Streamlit's colours, autolinks, a template literal,
# and line breaks that would start a heading and a list item.
NASTY = ("**bold** _it_ [x](javascript:alert(1)) ![i](https://evil.example/t.png) <img src=x onerror=alert(1)> "
         "$x^2$ :red[hi] ~~s~~ www.evil.example mail@evil.example a|b `c` \\ &amp; ${alert(1)}\n# Heading\n- item")


def dec(day: int) -> date:
    return date(2026, 12, day)


def flood(place: str, day: str, **fields):
    return make_event(place=place, district=place, date=day, **fields)


def summary(sessions, kind: str, last: date):
    return build_summary(sessions, Period.of(kind, last), made_at=MADE_AT)


def ids(s) -> list[int]:
    return [e.event_id for e in s.events]


def snapshot(sessions) -> dict[str, list]:
    """Every row of every table, to show a command changed nothing."""
    with sessions() as session:
        return {t.name: [tuple(row) for row in session.execute(select(t).order_by(*t.primary_key.columns))]
                for t in Base.metadata.sorted_tables}


def unescape(text: str) -> str:
    """What CommonMark shows: a backslash before ASCII punctuation is dropped."""
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)


def bare_specials(text: str) -> list[str]:
    """Characters Markdown reads inline that are not escaped by a backslash."""
    found, i = [], 0
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] in "`*_[]<>!|$~:@&":
            found.append(text[i])
        i += 1
    return found


# ----------------------------------------------------------------------------- R1 ----

def test_a_day_or_a_week_of_reports_by_their_reported_date(sessions, cli_settings, capsys, tmp_path):
    """S008-1.1: a day's summary has the reports dated that day, a week's the seven days ending on DATE. The date is
    the publication date, else the report's own full date, else the day it was saved. DATE defaults to yesterday."""
    a = ingest_report(sessions, flood("Dhemaji", "2026-11-30"), published=date(2026, 11, 30)).outcomes[0].event_id
    b = ingest_report(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                           date="2026-12-03"), published=dec(3)).outcomes[0].event_id
    c = ingest_report(sessions, flood("Morigaon", "2026-12-02"), published=None).outcomes[0].event_id
    late = ingest_report(sessions, flood("Barpeta", "2026-12"), published=None)       # a month only
    d = late.outcomes[0].event_id
    with sessions.begin() as s:                                                         # saved on 1 December
        s.execute(update(Article).where(Article.id == late.article_id)
                  .values(ingested_at=datetime(2026, 12, 1, 10, tzinfo=UTC)))
    with sessions.begin() as s:
        refresh_events(s, [d])

    assert ids(summary(sessions, DAY, dec(3))) == [b]
    assert ids(summary(sessions, DAY, dec(2))) == [c]
    assert ids(summary(sessions, DAY, dec(1))) == [d]
    assert sorted(ids(summary(sessions, WEEK, dec(3)))) == sorted([a, b, c, d])       # 27 November to 3 December
    assert ids(summary(sessions, WEEK, date(2026, 11, 29))) == []
    assert Period.of(WEEK, dec(3)) == Period(WEEK, date(2026, 11, 27), dec(3))

    assert main(["summary", "day", "2026-12-03"], settings=cli_settings) == EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("# Disaster summary: Thursday 3 December 2026\n")
    assert main(["summary", "week", "2026-12-03"], settings=cli_settings) == EXIT_OK
    assert capsys.readouterr().out.startswith("# Weekly disaster summary: 27 November to 3 December 2026\n")

    assert main(["summary", "day"], settings=cli_settings) == EXIT_OK                  # yesterday
    yesterday = date.today() - timedelta(days=1)
    assert (tmp_path / "summaries" / f"day-{yesterday.isoformat()}.md").exists()
    assert main(["summary", "week"], settings=cli_settings) == EXIT_OK
    assert (tmp_path / "summaries" / f"week-{yesterday.isoformat()}.md").exists()


def test_which_events_are_listed(sessions):
    """S008-1.2: an event with a report of the period not rejected, current by its reports up to the period's end.
    Not an event whose every report was rejected; an event with no point is listed, marked as not on the map."""
    rejected = ingest_report(sessions, flood("Silchar", "2026-12-03"), published=dec(3))
    decide(sessions, {rejected.outcomes[0].report_id: REJECTED})
    old = ingest_report(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                             date="2026-12-03", is_current_event=False), published=dec(3))
    nowhere = ingest_report(sessions, flood("Nowhereville", "2026-12-03"), published=dec(3), hits={})
    # Dhemaji: reported on the 1st, and on the 3rd by a report a reviewer rejected.
    first = ingest_report(sessions, flood("Dhemaji", "2026-12-01"), published=dec(1))
    second = ingest_report(sessions, flood("Dhemaji", "2026-12-03", deaths=9), published=dec(3))
    assert second.outcomes[0].event_id == first.outcomes[0].event_id
    decide(sessions, {second.outcomes[0].report_id: REJECTED})
    # Morigaon: current on the 1st; the report of the 3rd says it is a past event. The event is still current.
    morigaon = ingest_report(sessions, flood("Morigaon", "2026-12-01"), published=dec(1)).outcomes[0].event_id
    ingest_report(sessions, flood("Morigaon", "2026-12-03", is_current_event=False), published=dec(3))

    s = summary(sessions, DAY, dec(3))
    assert sorted(ids(s)) == sorted([nowhere.outcomes[0].event_id, morigaon])
    assert old.outcomes[0].event_id not in ids(s) and rejected.outcomes[0].event_id not in ids(s)
    unmapped = next(e for e in s.events if e.event_id == nowhere.outcomes[0].event_id)
    assert not unmapped.mapped
    text = to_markdown(s)
    assert "- Not on the map: its place wasn't found." in text
    assert "1 not on the map: the place wasn't found." in text
    assert ids(summary(sessions, DAY, dec(1))) == sorted([first.outcomes[0].event_id, morigaon])


def test_new_or_update_and_the_order(sessions):
    """S008-1.3: new if first reported in the period, else update; the event's details; listed by deaths, then
    displaced, highest first, then by ID."""
    ingest_report(sessions, flood("Dhemaji", "2026-12-01", deaths=2, displaced=None), published=dec(1))
    dhemaji = ingest_report(sessions, flood("Dhemaji", "2026-12-03", deaths=6, displaced=100,
                                            summary="Six dead in Dhemaji."), published=dec(3), accept=False)
    haflong = ingest_report(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                                 date="2026-12-03", deaths=9, displaced=None), published=dec(3))
    morigaon = ingest_report(sessions, flood("Morigaon", "2026-12-03", deaths=None, displaced=5000), published=dec(3))
    barpeta = ingest_report(sessions, flood("Barpeta", "2026-12-03", deaths=None, displaced=None), published=dec(3))
    silchar = ingest_report(sessions, flood("Silchar", "2026-12-03", deaths=None, displaced=5000), published=dec(3))

    s = summary(sessions, DAY, dec(3))
    event = {e.event_id: e for e in s.events}
    order = [haflong, dhemaji, morigaon, silchar, barpeta]
    assert ids(s) == [r.outcomes[0].event_id for r in order]
    d = event[dhemaji.outcomes[0].event_id]
    assert (d.status, d.reports_known, d.reports_in_period, d.needs_review) == ("update", 2, 1, True)
    assert d.text == "Six dead in Dhemaji." and d.hazard == "flood"
    assert (d.first_date, d.last_date) == ("2026-12-01", "2026-12-03")
    h = event[haflong.outcomes[0].event_id]
    assert (h.status, h.reports_known, h.needs_review, h.hazard) == ("new", 1, False, "landslide")

    text = to_markdown(s)
    assert f"### 2. Flood in {md(d.where)}: update (event #{d.event_id})" in text
    assert f"### 1. Landslide in {md(h.where)}: new (event #{h.event_id})" in text
    assert "- Dates: 2026-12-01 to 2026-12-03 · 2 reports, 1 in this period · confidence low · a report waits " \
           "for review" in text
    assert "- Summary: Six dead in Dhemaji." in text
    assert "5 events: 4 new, 1 updated." in text


def test_figures_as_they_stood_at_the_end_of_the_period_with_their_article(sessions):
    """S008-1.4: the latest and highest figure from the reports dated up to the period's last day and not rejected;
    each names its article; a later report doesn't change a past period; a figure nobody stated is not reported."""
    ingest_report(sessions, flood("Dhemaji", "2026-12-01", deaths=5, displaced=None), published=dec(1),
                  outlet="The Assam Tribune", url="https://example.org/one")
    second = ingest_report(sessions, flood("Dhemaji", "2026-12-03", deaths=8, displaced=None), published=dec(3),
                           outlet="The Sentinel", url="https://example.org/two")
    zero = ingest_report(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                              date="2026-12-03", deaths=0, displaced=None), published=None)
    before = to_markdown(summary(sessions, DAY, dec(3)))
    third = ingest_report(sessions, flood("Dhemaji", "2026-12-05", deaths=7, displaced=None), published=dec(5),
                          url="https://example.org/three")
    event_id = third.outcomes[0].event_id
    assert second.outcomes[0].event_id == event_id

    on_3rd = summary(sessions, DAY, dec(3))
    assert to_markdown(on_3rd) == before                                # unchanged by the report of the 5th
    deaths = on_3rd.events[0].figures["deaths"]
    assert (deaths.latest, deaths.highest, deaths.source.article_id) == (8, 8, second.article_id)
    text = to_markdown(summary(sessions, DAY, dec(3)))
    assert (f"- Deaths: **8**, from The Sentinel, [article #{second.article_id}](<https://example.org/two>), "
            f"3 December 2026") in text
    assert "- Displaced: not reported" in text and "- Shelters damaged: not reported" in text
    # Haflong said 0 deaths, in an article with no publication date: dated by the event's own date.
    assert f"- Deaths: **0**, from article #{zero.article_id}, 3 December 2026 (no publication date)" in text

    later = summary(sessions, DAY, dec(5)).events[0].figures["deaths"]
    assert (later.latest, later.highest, later.source.article_id) == (7, 8, third.article_id)
    on_5th = to_markdown(summary(sessions, DAY, dec(5)))
    assert (f"- Deaths: **7** (highest 8), from example.org, "
            f"[article #{third.article_id}](<https://example.org/three>), 5 December 2026") in on_5th
    assert summary(sessions, WEEK, dec(2)).events[0].figures["deaths"].latest == 5

    decide(sessions, {second.outcomes[0].report_id: REJECTED})          # a rejected report's figure doesn't count
    week = {e.event_id: e for e in summary(sessions, WEEK, dec(4)).events}
    assert week[event_id].figures["deaths"].latest == 5


def test_totals_by_hazard_and_state_never_count_a_missing_figure_as_zero(sessions, tmp_path):
    """S008-1.5: per hazard and per state, the events, new and updated, and per figure the sum with how many events
    stated it. The state is the gazetteer's name, else the article's."""
    load_assam_gazetteer(sessions, tmp_path, states=True)
    hits = {**SPEC008_HITS, "Pokhara": [hit(28.21, 83.99, cls="place", typ="city", osm_type="node", osm_id=106)]}
    ingest_report(sessions, flood("Dhemaji", "2026-12-03", deaths=6, displaced=12000), published=dec(3), hits=hits)
    ingest_report(sessions, flood("Morigaon", "2026-12-03", deaths=None, displaced=8500, state="Asam"),
                  published=dec(3), hits=hits)
    ingest_report(sessions, make_event(event_type="landslide", place="Haflong", district="Dima Hasao",
                                       date="2026-12-03", deaths=3, displaced=None), published=dec(3), hits=hits)
    ingest_report(sessions, make_event(event_type="landslide", place="Pokhara", district=None, state=None,
                                       country="Nepal", country_code="np", date="2026-12-03", deaths=None,
                                       displaced=None), published=dec(3), hits=hits)

    s = summary(sessions, DAY, dec(3))
    hazards = {g.label: g for g in s.by_hazard}
    assert (hazards["Flood"].events, hazards["Flood"].new) == (2, 2)
    assert hazards["Flood"].totals == {"deaths": (6, 1), "displaced": (20500, 2), "shelters_damaged": (0, 0)}
    assert hazards["Landslide"].totals["deaths"] == (3, 1)
    assert [(g.label, g.events) for g in s.by_state] == [("Assam, India", 3), ("Nepal (state not known)", 1)]

    text = to_markdown(s)
    assert "| Flood | 2 | 2 | 6 (1 of 2 events) | 20,500 (2 of 2 events) | not reported |" in text
    assert "| Landslide | 2 | 2 | 3 (1 of 2 events) | not reported | not reported |" in text
    assert "| Assam, India | 3 | 3 | 9 (2 of 3 events) | 20,500 (2 of 3 events) | not reported |" in text
    assert figure_totals([{"deaths": None, "displaced": 0, "shelters_damaged": None}]) == {
        "deaths": (0, 0), "displaced": (0, 1), "shelters_damaged": (0, 0)}
    assert total_text((0, 0), 4) == "not reported" and total_text((0, 1), 1) == "0 (1 of 1 event)"


def test_what_waits_for_review_and_how_collection_went(sessions):
    """S008-1.6: the period's reports waiting for review and how to review them; articles saved in the period
    (UTC days); each source whose listing failed, how many times, and its last error."""
    waiting = ingest_report(sessions, flood("Dhemaji", "2026-12-03"), published=dec(3), accept=False)
    ingest_report(sessions, flood("Morigaon", "2026-12-02"), published=dec(2), accept=False)     # another day
    second = ingest_report(sessions, flood("Barpeta", "2026-12-03"), published=dec(3))
    third = ingest_report(sessions, flood("Silchar", "2026-12-03"), published=dec(3))
    with sessions.begin() as s:
        for article_id, at in ((waiting.article_id, datetime(2026, 12, 3, 0, 0, tzinfo=UTC)),
                               (second.article_id, datetime(2026, 12, 3, 23, 59, tzinfo=UTC)),
                               (third.article_id, datetime(2026, 12, 4, 0, 1, tzinfo=UTC))):
            s.execute(update(Article).where(Article.id == article_id).values(ingested_at=at))
        for source, status, hour, error in (("ndtv", "failed", 8, "HTTP 503"), ("ndtv", "ok", 12, None),
                                            ("ndtv", "failed", 20, "timed out"), ("gdelt", "failed", -2, "429")):
            s.add(SourceRun(source=source, source_kind="rss", status=status, error=error,
                            listed_at=datetime(2026, 12, 3, tzinfo=UTC) + timedelta(hours=hour)))

    s = summary(sessions, DAY, dec(3))
    assert [r.report_id for r in s.to_review] == [waiting.outcomes[0].report_id]
    assert s.articles_saved == 2
    assert [(f.source, f.times, f.last_error) for f in s.failed_listings] == [("ndtv", 2, "timed out")]
    text = to_markdown(s)
    assert "1 report of this period waits for a person; see them with `dtrack review`:" in text
    assert f"- report #{waiting.outcomes[0].report_id} (event #{waiting.outcomes[0].event_id}, Flood, " in text
    assert "2 articles saved in this period (by the day they were saved, UTC)." in text
    assert "- ndtv: 2 times, last: timed out" in text

    quiet = to_markdown(summary(sessions, DAY, dec(1)))
    assert "No report of this period waits for review." in quiet and "No source listing failed." in quiet


def test_printed_and_written_reading_only(sessions, cli_settings, capsys, tmp_path, monkeypatch):
    """S008-1.7: printed as Markdown and written to summaries/day-DATE.md or week-DATE.md in the data folder, in one
    step, or to --out. Only reads the database: no LLM, no key (none is set), nothing changed."""
    ingest_report(sessions, flood("Dhemaji", "2026-12-03"), published=dec(3))
    before = snapshot(sessions)
    import disaster_tracker.export as export_module
    replaced = []
    real_replace = export_module.os.replace
    monkeypatch.setattr(export_module.os, "replace", lambda a, b: (replaced.append((str(a), str(b))),
                                                                   real_replace(a, b)))
    path = tmp_path / "summaries" / "day-2026-12-03.md"
    path.parent.mkdir()
    path.write_text("an older summary", encoding="utf-8")

    assert main(["summary", "day", "2026-12-03"], settings=cli_settings) == EXIT_OK
    captured = capsys.readouterr()
    assert captured.out == path.read_text(encoding="utf-8")
    assert captured.out.startswith("# Disaster summary") and "## Events" in captured.out
    assert f"Written to {path}" in captured.err and "Written to" not in captured.out
    assert replaced == [(str(path) + ".tmp", str(path))]

    out = tmp_path / "elsewhere" / "mine.md"
    assert main(["summary", "week", "2026-12-05", "--out", str(out)], settings=cli_settings) == EXIT_OK
    assert out.read_text(encoding="utf-8").startswith("# Weekly disaster summary: 29 November to 5 December 2026")
    assert snapshot(sessions) == before


def test_a_bad_or_future_date_is_refused_and_an_empty_period_says_so(cli_settings, capsys, tmp_path):
    """S008-1.8: a date that isn't one, or after today: exit 2. A period with no event says so."""
    with pytest.raises(SystemExit) as stop:
        main(["summary", "day", "2026-13-01"], settings=cli_settings)
    assert stop.value.code == EXIT_USAGE
    assert "not a date: write it as YYYY-MM-DD" in capsys.readouterr().err
    tomorrow = date.today() + timedelta(days=1)
    assert main(["summary", "week", tomorrow.isoformat()], settings=cli_settings) == EXIT_USAGE
    assert "is after today" in capsys.readouterr().err
    assert not (tmp_path / "summaries").exists()

    assert main(["summary", "day", "2026-12-03"], settings=cli_settings) == EXIT_OK
    out = capsys.readouterr().out
    assert "No event was reported in this period." in out and "## Events" not in out


# ----------------------------------------------------------------------------- R5 ----

def test_markdown_text_is_shown_as_written():
    """S008-5.1: md() puts text on one line with every inline Markdown character escaped; it reads as written."""
    escaped = md(NASTY)
    assert "\n" not in escaped
    assert unescape(escaped) == " ".join(NASTY.split())
    assert bare_specials(escaped) == []
    assert "www\\.evil" in escaped                          # no www. autolink
    assert md("Dhemaji, Assam (India) 2026-12-03.") == "Dhemaji, Assam (India) 2026-12-03."


def test_only_http_links_and_they_cant_break_out():
    """S008-5.1: only an http(s) URL is a link, percent-encoded where it could end the link."""
    for bad in ("javascript:alert(1)", "data:text/html,hi", "ftp://example.org/a", "mailto:a@b.org", "  ", None,
                "http://[bad", "//example.org/a", "example.org/a"):
        assert safe_url(bad) is None, bad
    assert safe_url("https://example.org/a b<c>`\\\"{}|^") == "https://example.org/a%20b%3Cc%3E%60%5C%22%7B%7D%7C%5E"
    assert safe_url(" HTTP://example.org/x?q=1&r=(2)#f ") == "HTTP://example.org/x?q=1&r=(2)#f"


def test_a_summary_of_nasty_text_adds_no_markup(sessions):
    """S008-5.1: names, summaries, outlets, URLs and feed errors in a summary add no heading, list item, table cell,
    link, image, emphasis, math or HTML; only an article's own http(s) URL is a link."""
    ingest_report(sessions, flood("Dhemaji", "2026-12-03", landmark=NASTY, summary=NASTY, state=NASTY),
                  published=dec(3), outlet=NASTY, url="javascript:alert(1)", accept=False)
    ingest_report(sessions, flood("Morigaon", "2026-12-03"), published=dec(3), outlet="Fine",
                  url="https://example.org/a)(b c")
    with sessions.begin() as s:
        s.add(SourceRun(source=NASTY, source_kind="rss", status="failed", error=NASTY,
                        listed_at=datetime(2026, 12, 3, 9, tzinfo=UTC)))
    text = to_markdown(summary(sessions, DAY, dec(3)))

    headings = [line for line in text.splitlines() if line.startswith("#")]
    assert all(re.match(r"(# Disaster summary|## [A-Z]|### \d+\. )", line) for line in headings), headings
    assert not any(line.startswith(("- item", "-item")) for line in text.splitlines())
    links = [m.start() for m in re.finditer(r"(?<!\\)\]\(", text)]          # every link in the text
    assert links and all(text.startswith("](<https://example.org/a)(b%20c>)", i) for i in links)
    escaped = md(NASTY)
    assert text.count(escaped) >= 5                         # place, state, summary, outlet, source and its error
    for line in text.splitlines():                           # nothing of it is left bare
        line_without = line.replace(escaped, "")
        assert "<img" not in line_without and "**bold**" not in line_without and "$x^2$" not in line_without
    # Table rows keep their cells: the escaped | doesn't split one.
    for row in (line for line in text.splitlines() if line.startswith("| ")):
        assert len(re.findall(r"(?<!\\)\|", row)) == 7, row
