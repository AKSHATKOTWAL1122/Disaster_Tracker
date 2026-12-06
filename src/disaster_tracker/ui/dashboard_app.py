"""The dashboard page (spec 008, R3, R4; design §4). `dtrack dashboard` starts it with Streamlit.

It reads the database named by DT_DATABASE_URL through a read-only connection (S008-2.4) and runs again from the top
on every click, so every view shows the database as it is now (S008-3.1). Text from articles and the LLM is shown
through md(), html() or as plain table cells (R5).

This folder holds only this file: Streamlit puts the script's folder first on sys.path (design §1).
"""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.checks import FIGURES
from disaster_tracker.config import ConfigError, load_settings
from disaster_tracker.dashboard import (
    CONFIDENCES,
    Filters,
    MapData,
    Marker,
    build_map,
    counts_text,
    dates_text,
    figure_text,
    filter_events,
    load_map_data,
    tiles_of,
)
from disaster_tracker.db import make_engine, session_factory, shown
from disaster_tracker.merge import event_view
from disaster_tracker.summary import (
    DAY,
    FIGURE_LABELS,
    WEEK,
    Period,
    build_summary,
    hazard_label,
    md,
    safe_url,
    to_markdown,
)

MAP_HEIGHT = 620


@st.cache_resource(show_spinner=False)
def _sessions(database_url: str) -> sessionmaker[Session]:
    """One read-only engine per database (S008-2.4). Data is never cached: each run reads it again (design D4)."""
    return session_factory(make_engine(database_url, read_only=True))


def _filters(data: MapData) -> Filters:
    """The sidebar (S008-4.1). An empty choice passes every event."""
    markers = data.markers
    st.header("Filters")
    hazards = st.multiselect("Hazard", sorted({m.hazard for m in markers}, key=hazard_label),
                             format_func=hazard_label, key="hazards")
    states = st.multiselect("State", sorted({m.state for m in markers}), key="states")
    districts = st.multiselect("District", sorted({m.district for m in markers if not states or m.state in states}),
                               key="districts")
    confidences = st.multiselect("Confidence", CONFIDENCES, key="confidences")
    reported = None
    days = sorted(m.last_reported for m in markers if m.last_reported)
    if days and st.checkbox("Only events last reported between", key="by_date"):
        chosen = st.date_input("Last reported", value=(days[0], days[-1]), key="reported")
        if isinstance(chosen, tuple) and len(chosen) == 2:
            reported = (chosen[0], chosen[1])
    return Filters(frozenset(hazards), frozenset(states), frozenset(districts), frozenset(confidences), reported)


def _map_tab(shown_markers: list[Marker], data: MapData, settings) -> None:
    st.markdown("  \n".join(counts_text(shown_markers, data)))               # S008-4.2: one line each
    if not data.markers:                                                    # S008-4.5
        st.info("No event is on the map yet. Events appear here once `dtrack ingest`, `batch` or `fetch` has saved "
                "a current event whose place was found.")
    elif not shown_markers:
        st.info("No event passes these filters. Empty a filter to see more.")
    else:
        the_map = build_map(shown_markers, data, tiles_of(settings))
        st.iframe(the_map.get_root().render(), height=MAP_HEIGHT)


def _event_row(m: Marker, data: MapData) -> dict:
    first = data.articles.get(m.article_ids[0]) if m.article_ids else None
    return {
        "ID": m.id, "Hazard": hazard_label(m.hazard), "Where": m.where, "Dates": dates_text(m),
        **{FIGURE_LABELS[name]: figure_text(*m.figures[name]) for name in FIGURES},
        "Confidence": m.confidence or "not checked", "Review": m.review_status or "none needed",
        "Reports": m.report_count, "Last reported": m.last_reported.isoformat() if m.last_reported else "",
        "First article": safe_url(first.url) if first else None,
    }


def _events_tab(shown_markers: list[Marker], data: MapData, sessions: sessionmaker[Session]) -> None:
    if not shown_markers:                                                   # S008-4.5
        st.info("No event to list." if not data.markers else "No event passes these filters.")
        return
    st.dataframe([_event_row(m, data) for m in shown_markers], hide_index=True,
                 column_config={"First article": st.column_config.LinkColumn("First article")})
    labels = {m.id: f"#{m.id} {hazard_label(m.hazard)} | {m.where} | {dates_text(m)}" for m in shown_markers}
    chosen = st.selectbox("An event's timeline", list(labels), format_func=labels.__getitem__, key="event")
    view = event_view(sessions, chosen) if chosen is not None else None
    if view is None:
        return
    st.markdown(f"**{md(hazard_label(view.hazard))} in {md(view.where)}** (event #{view.event_id})")
    st.markdown(" · ".join(f"{FIGURE_LABELS[name]}: {figure_text(*values)}" for name, values in view.figures.items()))
    rows = []
    for t in view.timeline:                                                 # S008-4.3, as S005-6.2
        article = data.articles.get(t.article_id)
        rows.append({
            "Reported": t.reported_on.isoformat() + ("*" if t.estimated else ""),
            "Report": t.report_id, "Article": t.article_id, "Source": t.source or "",
            "Link": safe_url(article.url) if article else None,
            **{FIGURE_LABELS[name]: figure_text(value, None) for name, value in t.figures.items()},
            "How it joined": (t.merge_status or "new") + (f": {t.merge_note}" if t.merge_note else ""),
            "Review": t.review_status or "",
        })
    st.dataframe(rows, hide_index=True, column_config={"Link": st.column_config.LinkColumn("Link")})
    st.caption("Reported: the article's publication date; * it has none, so the event's date, else the day it was "
               "saved.")


def _summary_tab(sessions: sessionmaker[Session]) -> None:
    """The same text as `dtrack summary` (S008-4.4)."""
    today = date.today()
    kind = st.radio("Period", (DAY, WEEK), horizontal=True, key="period",
                    format_func=lambda k: "One day" if k == DAY else "Seven days ending on")
    last = st.date_input("Last day", value=today - timedelta(days=1), max_value=today, key="last_day")
    period = Period.of(kind, last)
    text = to_markdown(build_summary(sessions, period))
    st.download_button("Download as Markdown", text, file_name=period.file_name, mime="text/markdown",
                       key="download")
    st.markdown(text)


def main() -> None:
    st.set_page_config(page_title="Disaster tracker", layout="wide")
    try:
        settings = load_settings()
    except ConfigError as err:
        st.error(str(err))
        return
    sessions = _sessions(settings.database_url)
    try:
        data = load_map_data(sessions)
    except SQLAlchemyError as err:
        st.error(f"The database {shown(settings.database_url)} can't be read: "
                 f"{str(err).splitlines()[0] if str(err) else type(err).__name__}")
        return

    st.title("Disaster tracker")
    with st.sidebar:
        filters = _filters(data)
    shown_markers = filter_events(data.markers, filters)
    map_tab, events_tab, summary_tab = st.tabs(["Map", "Events", "Summary"])
    with map_tab:
        _map_tab(shown_markers, data, settings)
    with events_tab:
        _events_tab(shown_markers, data, sessions)
    with summary_tab:
        _summary_tab(sessions)


main()
