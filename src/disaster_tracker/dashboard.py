"""The web dashboard's data, map and start (spec 008, R2–R4, R5.2; design §4–§8).

    load_map_data(sessions)            the map layer's events as the export builds them, their articles
    Filters / filter_events()          hazard, state, district, confidence, dates (S008-4.1)
    build_map(markers, data, tiles)    the Folium map: coloured markers, popups, landmarks, legend (R3)
    html(text)                         text from articles and the LLM, safe in the map's HTML (S008-5.2)
    streamlit_command() / Launcher     how `dtrack dashboard` starts the page (R2)

The page itself is ui/dashboard_app.py. Folium is imported only where a map is drawn, so the CLI doesn't load it.
"""

from __future__ import annotations

import html as html_lib
import os
import socket
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from disaster_tracker.checks import FIGURES
from disaster_tracker.export import REJECTED, map_layers
from disaster_tracker.merge import family
from disaster_tracker.models import Article, Event, Report
from disaster_tracker.summary import (
    FIGURE_LABELS,
    NOT_REPORTED,
    figure_totals,
    hazard_label,
    plural,
    safe_url,
    state_label,
)

if TYPE_CHECKING:
    import folium

    from disaster_tracker.config import Settings

APP = Path(__file__).parent / "ui" / "dashboard_app.py"
DEFAULT_HOST, DEFAULT_PORT = "localhost", 8501
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
STOP_WAIT_SECONDS = 10
NOT_CHECKED = "not checked"
CONFIDENCES = ("high", "medium", "low", NOT_CHECKED)
PENDING = "pending"

# By EM-DAT disaster type, the family merging uses (design §8).
FAMILY_COLOURS = {
    "Flood": "#1f6fb4",
    "Storm": "#7b3fa0",
    "Mass movement (wet)": "#8c5a2b",
    "Earthquake": "#c0392b",
    "Extreme temperature": "#e67e22",
    "Wildfire": "#d81b60",
    "Drought": "#9a8c3a",
    "Industrial accident (General)": "#4d4d4d",
}
OTHER_COLOUR = "#999999"
FAMILY_NAMES = {"Mass movement (wet)": "Landslide", "Industrial accident (General)": "Industrial accident"}


# ------------------------------------------------------------------ text as written (R5.2) ----

def html(text: object) -> str:
    """Text from an article, a feed or the LLM, for the map's HTML (S008-5.2).

    HTML-escaped, on one line, and with `, $ and \\ as character references: Folium puts popups and tooltips in a
    JavaScript template literal, where `${…}` would run and \\ or ` would end it (design §2). The browser shows the
    original characters.
    """
    one_line = " ".join(str(text).split())
    return (html_lib.escape(one_line, quote=True)
            .replace("`", "&#96;").replace("$", "&#36;").replace("\\", "&#92;"))


def html_link(text: str, url: str | None) -> str:
    """A link that opens in a new tab if the URL is http(s); else the text alone. `text` must already be HTML."""
    link = safe_url(url)
    if link is None:
        return text
    return f'<a href="{html(link)}" target="_blank" rel="noopener noreferrer">{text}</a>'


# ------------------------------------------------------------------------- the map's data ----

@dataclass(frozen=True)
class ArticleLink:
    outlet: str | None
    url: str | None


@dataclass(frozen=True)
class Marker:
    """One event of the map layer: a feature of disaster_events.geojson (S008-3.1)."""

    id: int
    hazard: str
    where: str
    state: str                                          # filter label: the gazetteer's name, else the article's
    district: str
    date: str | None
    end_date: str | None
    last_reported: date | None
    figures: dict[str, tuple[int | None, int | None]]   # name: (latest, highest)
    confidence: str | None
    review_status: str | None
    report_count: int
    article_ids: tuple[int, ...]
    lat: float
    lon: float

    @property
    def latest(self) -> dict[str, int | None]:
        return {name: values[0] for name, values in self.figures.items()}


@dataclass(frozen=True)
class MapData:
    markers: tuple[Marker, ...]
    landmarks: tuple[tuple[int, dict[str, Any]], ...]   # (event ID, GeoJSON geometry) of the landmarks layer
    articles: dict[int, ArticleLink] = field(default_factory=dict)
    unmapped: int = 0                                    # current events with no point (S008-4.2)


def _marker(feature: dict[str, Any]) -> Marker:
    p = feature["properties"]
    lon, lat = feature["geometry"]["coordinates"]
    state = state_label(p["admin1_name"] or p["state"], p["country"])
    district = f"{p['admin2_name'] or p['district'] or '(district not known)'}, {state}"
    return Marker(
        id=p["id"], hazard=p["event_type"],
        where=", ".join(x for x in (p["landmark"], p["place"], p["district"], p["state"], p["country"]) if x),
        state=state, district=district, date=p["date"], end_date=p["end_date"],
        last_reported=date.fromisoformat(p["last_reported"]) if p["last_reported"] else None,
        figures={name: (p[name], p[f"{name}_max"]) for name in FIGURES},
        confidence=p["confidence"], review_status=p["review_status"], report_count=p["report_count"],
        article_ids=tuple(int(a) for a in p["article_ids"].split(",") if a),
        lat=lat, lon=lon,
    )


def load_map_data(sessions: sessionmaker[Session]) -> MapData:
    """The map layer as the export builds it, read now (S008-3.1), with its articles' links."""
    with sessions() as session:
        points, lines = map_layers(session)
        markers = tuple(_marker(f) for f in points)
        wanted = sorted({a for m in markers for a in m.article_ids})
        articles = {}
        for start in range(0, len(wanted), 500):          # SQLite limits the parameters of one query
            for article_id, outlet, url in session.execute(
                    select(Article.id, Article.outlet, Article.url).where(Article.id.in_(wanted[start:start + 500]))):
                articles[article_id] = ArticleLink(outlet, url)
        unmapped = session.scalar(
            select(func.count()).select_from(Event)
            .where(Event.location_id.is_(None), Event.is_current.is_(True),
                   Event.reports.any(or_(Report.review_status.is_(None), Report.review_status != REJECTED)))) or 0
    landmarks = tuple((f["properties"]["id"], f["geometry"]) for f in lines)
    return MapData(markers, landmarks, articles, unmapped)


# ------------------------------------------------------------------------------ filters ----

@dataclass(frozen=True)
class Filters:
    """What to show (S008-4.1). An empty set passes every event; `reported` is a range of last-reported dates."""

    hazards: frozenset[str] = frozenset()
    states: frozenset[str] = frozenset()
    districts: frozenset[str] = frozenset()
    confidences: frozenset[str] = frozenset()
    reported: tuple[date, date] | None = None

    def passes(self, m: Marker) -> bool:
        if self.reported is not None and (m.last_reported is None
                                          or not self.reported[0] <= m.last_reported <= self.reported[1]):
            return False
        return ((not self.hazards or m.hazard in self.hazards)
                and (not self.states or m.state in self.states)
                and (not self.districts or m.district in self.districts)
                and (not self.confidences or (m.confidence or NOT_CHECKED) in self.confidences))


def filter_events(markers: Iterable[Marker], filters: Filters) -> list[Marker]:
    return [m for m in markers if filters.passes(m)]


def counts_text(shown: Sequence[Marker], data: MapData) -> list[str]:
    """The counts above the map (S008-4.2), as Markdown lines. Sums never count a missing figure as 0."""
    lines = [f"Showing **{len(shown)}** of the {plural(len(data.markers), 'event')} on the map."]
    totals = figure_totals(m.latest for m in shown)
    for name in FIGURES:
        value, stated = totals[name]
        text = f"**{value:,}**, stated for {stated} of {plural(len(shown), 'event')}" if stated else NOT_REPORTED
        lines.append(f"{FIGURE_LABELS[name]}: {text}")
    if data.unmapped:
        lines.append(f"{plural(data.unmapped, 'current event')} not on the map: the place wasn't found "
                     f"(`dtrack summary` lists them).")
    return lines


# -------------------------------------------------------------------------------- the map ----

def colour(hazard: str) -> str:
    return FAMILY_COLOURS.get(family(hazard) or "", OTHER_COLOUR)


def figure_text(latest: int | None, highest: int | None) -> str:
    """"6 (highest 7)", "12,000", or "not reported": never 0 for a missing figure (S008-3.3)."""
    if latest is None:
        return NOT_REPORTED
    return f"{latest:,}" + (f" (highest {highest:,})" if highest is not None and highest != latest else "")


def dates_text(m: Marker) -> str:
    if m.date and m.end_date and m.date != m.end_date:
        return f"{m.date} to {m.end_date}"
    return m.date or "no date"


def tooltip_html(m: Marker) -> str:
    return f"{html(hazard_label(m.hazard))}: {html(m.where)}"


def popup_html(m: Marker, articles: dict[int, ArticleLink]) -> str:
    """The popup's values (S008-3.3). Every text from an article or the LLM goes through html()."""
    links = []
    for article_id in m.article_ids:
        a = articles.get(article_id, ArticleLink(None, None))
        label = f"{a.outlet} (#{article_id})" if a.outlet else f"article #{article_id}"
        links.append(html_link(html(label), a.url))
    last = f" · last reported {m.last_reported.isoformat()}" if m.last_reported else ""
    rows = [
        f"<b>{html(hazard_label(m.hazard))}</b> · event #{m.id}",
        html(m.where),
        html(dates_text(m)) + last,
        *(f"{FIGURE_LABELS[name]}: {figure_text(*m.figures[name])}" for name in FIGURES),
        f"Confidence: {html(m.confidence or NOT_CHECKED)} · review: {html(m.review_status or 'none needed')} · "
        f"{plural(m.report_count, 'report')}",
        "Articles: " + (", ".join(links) or "none"),
    ]
    return "<br>".join(rows)


def legend_html() -> str:
    items = [(FAMILY_NAMES.get(name, name), colour_) for name, colour_ in FAMILY_COLOURS.items()]
    items.append(("Other", OTHER_COLOUR))
    swatches = "".join(
        f'<div><span style="display:inline-block;width:10px;height:10px;border-radius:5px;background:{c};'
        f'margin-right:6px"></span>{html(name)}</div>' for name, c in items)
    hollow = ('<div><span style="display:inline-block;width:8px;height:8px;border-radius:5px;background:#fff;'
              'border:2px solid #555;margin-right:6px"></span>a report waits for review</div>')
    return ('<div id="dtrack-legend" style="position:fixed;bottom:24px;left:12px;z-index:9999;background:white;'
            'padding:6px 9px;border:1px solid #bbb;border-radius:4px;font:12px sans-serif;line-height:17px">'
            f"{swatches}{hollow}</div>")


@dataclass(frozen=True)
class Tiles:
    url: str
    attribution: str


def tiles_of(settings: Settings) -> Tiles | None:
    """DT_MAP_TILES and its credit, or None for OpenStreetMap (S008-3.4)."""
    if settings.map_tiles and settings.map_attribution:
        return Tiles(settings.map_tiles, settings.map_attribution)
    return None


def build_map(markers: Sequence[Marker], data: MapData, tiles: Tiles | None = None) -> folium.Map:
    """The events as coloured circles, their landmarks as a layer that can be turned off, and a legend (R3)."""
    import folium

    m = folium.Map(location=(20, 80), zoom_start=4, tiles=None, prefer_canvas=True)
    # One background, so it isn't offered as a choice in the layer switcher.
    if tiles is None:
        # https://tile.openstreetmap.org/{z}/{x}/{y}.png, credited "© OpenStreetMap contributors" (design §7)
        folium.TileLayer("OpenStreetMap", control=False).add_to(m)
    else:
        folium.TileLayer(tiles.url, attr=tiles.attribution, control=False).add_to(m)

    shown = {mk.id: mk for mk in markers}
    lines = folium.FeatureGroup(name="Roads, rivers and sites")
    for event_id, geometry in data.landmarks:
        if (mk := shown.get(event_id)) is None:
            continue
        line_colour = colour(mk.hazard)
        # The bare geometry: no property reaches Folium's own JavaScript (design §6).
        folium.GeoJson({"type": "Feature", "geometry": geometry, "properties": {}},
                       style_function=lambda _f, c=line_colour: {"color": c, "weight": 3, "opacity": 0.8},
                       tooltip=folium.Tooltip(tooltip_html(mk))).add_to(lines)
    lines.add_to(m)

    points = folium.FeatureGroup(name="Events")
    for mk in markers:
        c = colour(mk.hazard)
        pending = mk.review_status == PENDING                       # drawn hollow (S008-3.2)
        folium.CircleMarker(
            location=(mk.lat, mk.lon), radius=7, color=c, weight=3 if pending else 1, fill=True,
            fill_color="#ffffff" if pending else c, fill_opacity=0.9,
            tooltip=folium.Tooltip(tooltip_html(mk)),
            popup=folium.Popup(popup_html(mk, data.articles), max_width=380),
        ).add_to(points)
    points.add_to(m)
    folium.LayerControl(collapsed=True).add_to(m)                  # a button: open, it would cover popups
    m.get_root().html.add_child(folium.Element(legend_html()))
    if markers:
        lats, lons = [mk.lat for mk in markers], [mk.lon for mk in markers]
        fit = folium.FitBounds([(min(lats), min(lons)), (max(lats), max(lons))], max_zoom=10, padding=(30, 30))
        # Before the tile layer: the browser asks for the tiles of the final view only, not first those of the
        # starting view, which Leaflet would request and then abandon (rule 9: nothing downloaded that isn't seen).
        m.add_child(fit, index=0)
    return m


# ------------------------------------------------------------------------- starting it (R2) ----

def streamlit_command(host: str, port: int) -> list[str]:
    """`streamlit run` with the options Streamlit would otherwise default (S008-2.2; design §2, §5)."""
    return [
        sys.executable, "-m", "streamlit", "run", str(APP),
        "--server.address", host,                   # unset, Streamlit listens on every interface
        "--server.port", str(port),
        "--server.headless", "true",                # no browser opened, no prompt, no "agent skills" update
        "--server.showEmailPrompt", "false",
        "--browser.gatherUsageStats", "false",       # on by default: the browser sends statistics to Streamlit
        "--server.fileWatcherType", "none",
        "--client.toolbarMode", "viewer",
    ]


def child_environment(settings: Settings, base: dict[str, str] | None = None) -> dict[str, str]:
    """The page's settings, passed in its environment: the database the command opened, the map tiles."""
    env = dict(os.environ if base is None else base)
    env["DT_DATABASE_URL"] = settings.database_url
    for name, value in (("DT_MAP_TILES", settings.map_tiles), ("DT_MAP_ATTRIBUTION", settings.map_attribution)):
        if value:
            env[name] = value
        else:
            env.pop(name, None)
    return env


def is_local(host: str) -> bool:
    return host.lower().strip("[]") in LOCAL_HOSTS


def address(host: str, port: int) -> str:
    shown = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{shown}:{port}"


class Launcher(Protocol):
    def port_free(self, host: str, port: int) -> bool: ...
    def run(self, command: list[str], env: dict[str, str]) -> int: ...


class StreamlitLauncher:
    """Starts the page in a child process and waits for it; Control+C stops it (S008-2.1)."""

    def port_free(self, host: str, port: int) -> bool:
        """Whether the page could listen on host:port: False if it is in use, or not an address of this computer."""
        try:
            infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
        except OSError:
            return False
        for family_, kind, proto, _name, sockaddr in infos:
            with socket.socket(family_, kind, proto) as s:
                # As the server does: the port of a server that just stopped is free.
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    s.bind(sockaddr)
                except OSError:
                    return False
        return True

    def run(self, command: list[str], env: dict[str, str]) -> int:
        process = subprocess.Popen(command, env=env)
        try:
            return process.wait()
        except KeyboardInterrupt:
            # Control+C reaches Streamlit too; give it time to stop, then make sure it has.
            try:
                process.wait(timeout=STOP_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            return 0
