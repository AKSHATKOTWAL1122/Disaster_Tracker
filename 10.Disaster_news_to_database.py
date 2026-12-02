# ---------------------------------------------------------------------------
# DISASTER NEWS -> EVENT DATABASE -> QGIS
# run with: python 5.StructuredOutput/10.Disaster_news_to_database.py
#
# Paste a news article -> LLM pulls out every disaster event in it
# -> we look up lat/lon for each place -> save in SQLite
# -> export current events as GeoJSON points that QGIS opens directly.
#
# Practice file for: list of nested models (one article can hold many events),
# Literal categories, Optional numbers (None != 0), system prompts with structured
# output, and checking LLM data before using it downstream.
# ---------------------------------------------------------------------------
import sys
import json
import time
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Literal, Optional
from pydantic import BaseModel, Field
from langchain_google_genai import ChatGoogleGenerativeAI
from dotenv import load_dotenv

load_dotenv()

llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash", temperature=0)


# ---------------------------------------------------------------------------
# STEP 1: THE SCHEMA
# ---------------------------------------------------------------------------
class DisasterEvent(BaseModel):
    # Literal -> fixed list, so "Flood", "flooding", "floods" all end up as "flood"
    # (free-text categories make QGIS styling by type a mess)
    event_type: Literal[
        "flood", "flash_flood", "cyclone", "earthquake", "landslide", "drought",
        "heatwave", "cloudburst", "wildfire", "storm", "tsunami", "industrial_accident", "other",
    ] = Field(description="Type of hazard. Use 'other' if none fit")

    # Landmark -> roads, bridges, rivers, dams. Without this field the LLM dropped
    # "Route 40 closed at Ein Avdat" because it wasn't a town or district.
    landmark: Optional[str] = Field(
        default=None,
        description="Specific road, bridge, river, dam or site affected, e.g. 'Tze'elim Bridge, Route 234'. None if not mentioned",
    )
    place: Optional[str] = Field(
        default=None,
        description="Nearest town, village, neighbourhood, kibbutz or named natural area (valley, river, spring). None if not mentioned",
    )
    # Other spellings -> news writes "Tzeelim" / "Ashosh River", OpenStreetMap has
    # "Ze'elim" / "Nahal Ashosh". The LLM is good at knowing these variants.
    search_names: list[str] = Field(
        default_factory=list,
        description=(
            "2-4 alternative names or spellings for the place, as they might appear on OpenStreetMap, most specific first. "
            "E.g. 'Tzeelim Bridge' -> ['Kibbutz Ze'elim', 'Tze'elim']; 'Ashosh River' -> ['Nahal Ashosh', 'Ashosh']"
        ),
    )
    district: Optional[str] = Field(default=None, description="District name, if mentioned or clearly known")
    state: Optional[str] = Field(default=None, description="State, province or region (e.g. 'Negev', 'Assam'), if known")
    country: str = Field(description="Country where the event happened")
    # ISO code -> lets the map lookup search ONLY inside that country
    country_code: Optional[str] = Field(
        default=None, description="Two-letter ISO country code in lowercase, e.g. 'in', 'il', 'ps'"
    )

    date: Optional[str] = Field(
        default=None,
        description="Date the event happened as YYYY-MM-DD. Use YYYY-MM if only month is known. None if unknown",
    )

    # Optional numbers, default None -> "not reported" is NOT the same as "zero"
    deaths: Optional[int] = Field(default=None, ge=0, description="Number of PEOPLE killed. None if not reported")
    displaced: Optional[int] = Field(
        default=None, ge=0,
        description=(
            "Number of PEOPLE displaced, evacuated or in relief camps. Only a count of people. "
            "Never put a count of tents, houses, families or buildings here. None if no count of people is given"
        ),
    )
    # Separate field -> "20,000 tents flooded" was wrongly saved as 20,000 people displaced
    shelters_damaged: Optional[int] = Field(
        default=None, ge=0,
        description="Number of houses, tents, shelters or buildings damaged or destroyed. None if not reported",
    )

    # Anniversary / history articles (e.g. Bhopal 1984) should stay in the DB but off the map
    is_current_event: bool = Field(
        description="True if the event is happening now or in the last few weeks. False for anniversaries, history or old events",
    )

    summary: str = Field(description="One short sentence describing this event at this location")


# Wrapper -> one article can report several events
class EventList(BaseModel):
    events: list[DisasterEvent] = Field(
        default_factory=list,
        description="Every separate disaster event in the article. One entry per location affected",
    )


structured_llm = llm.with_structured_output(EventList)

# System message -> rules that apply to the whole article, not to one field
SYSTEM_PROMPT = """You extract disaster events from news articles for a map.
Rules:
- Make a SEPARATE event for every distinct location: each town, district, road, bridge, river or site mentioned as affected.
  Example: 'Route 90 closed near Ashosh River, Route 40 closed at Ein Avdat' = 2 events.
- For roads and bridges, put the road/bridge in 'landmark' and the nearest town or named area in 'place'.
- Only use numbers stated in the article. Never estimate or add numbers together.
- deaths and displaced count PEOPLE only.
- Ignore unrelated news items that appear in the text (other headlines, links, ads)."""


# ---------------------------------------------------------------------------
# STEP 2: GEOCODING -> place names to lat/lon using OpenStreetMap Nominatim (free, no key)
# Nominatim rules: max 1 request per second, and send a User-Agent.
# We ask the API, not the LLM, for coordinates -> LLMs make up coordinates confidently.
# ---------------------------------------------------------------------------
def nominatim(query, country_code):
    params = {"q": query, "format": "json", "limit": 5}
    if country_code:
        params["countrycodes"] = country_code  # search only inside this country
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "langchain-learning-disaster-mapper"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        hits = json.load(resp)
    time.sleep(1)  # respect the 1 request / second limit
    return hits


def geocode(e: DisasterEvent):
    # Each attempt: (query, allow_streets?, precision label)
    # Short queries work best -> "Ashosh River, southern Israel" found nothing, "Ashosh" does.
    # Streets are only OK when searching for the landmark itself (a road or bridge).
    # Otherwise "Tze'elim" matched a STREET called Tze'elim in Jerusalem, ~100 km away.
    attempts = []
    if e.place:
        attempts.append((e.place, False, "local"))
    for name in e.search_names:
        attempts.append((name, False, "local"))
    # Landmark AFTER place names -> "Route 90" alone would match a random spot on a 500 km road
    if e.landmark:
        attempts.append((e.landmark, True, "landmark"))
    if e.district:
        attempts.append((e.district, False, "district"))
    if e.state:
        attempts.append((e.state, False, "region"))  # rough! filter these out in QGIS if needed
    # We never fall back to just the country -> a dot in the middle of a country is misleading.

    tried = set()
    for query, allow_streets, precision in attempts:
        if query in tried:
            continue
        tried.add(query)
        try:
            hits = nominatim(query, e.country_code)
        except Exception as err:
            print(f"  geocoding failed for '{query}': {err}")
            return None, None, None, None
        for h in hits:
            # class 'highway' = streets and roads in OpenStreetMap
            if h.get("class") == "highway" and not allow_streets:
                continue
            return float(h["lat"]), float(h["lon"]), f"{query} -> {h['class']}/{h['type']}", precision
    return None, None, None, None


# ---------------------------------------------------------------------------
# STEP 3: DATABASE (SQLite) -> one row per event
# ---------------------------------------------------------------------------
BASE = Path(__file__).parent
DB_PATH = BASE / "disaster_events.db"
GEOJSON_PATH = BASE / "disaster_events.geojson"


def init_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            landmark TEXT, place TEXT, district TEXT, state TEXT, country TEXT, country_code TEXT,
            date TEXT,
            deaths INTEGER,
            displaced INTEGER,
            shelters_damaged INTEGER,
            is_current_event INTEGER,
            summary TEXT,
            lat REAL, lon REAL,
            geocoded_from TEXT,
            precision TEXT
        )
    """)


def save_event(conn, e: DisasterEvent, lat, lon, geocoded_from, precision):
    conn.execute(
        """INSERT INTO events
           (event_type, landmark, place, district, state, country, country_code, date,
            deaths, displaced, shelters_damaged, is_current_event, summary, lat, lon, geocoded_from, precision)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (e.event_type, e.landmark, e.place, e.district, e.state, e.country, e.country_code, e.date,
         e.deaths, e.displaced, e.shelters_damaged, int(e.is_current_event), e.summary,
         lat, lon, geocoded_from, precision),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# STEP 4: EXPORT -> GeoJSON point layer (QGIS: drag the file in, or Layer > Add Vector Layer)
# Rebuilt from the whole DB each run. Only CURRENT events with coordinates go on the map.
# ---------------------------------------------------------------------------
def export_geojson(conn):
    conn.row_factory = sqlite3.Row
    features = []
    rows = conn.execute(
        "SELECT * FROM events WHERE lat IS NOT NULL AND lon IS NOT NULL AND is_current_event = 1"
    )
    for row in rows:
        props = {k: row[k] for k in row.keys() if k not in ("lat", "lon")}
        features.append({
            "type": "Feature",
            # GeoJSON order is [lon, lat] (x, y) - easy to get backwards!
            "geometry": {"type": "Point", "coordinates": [row["lon"], row["lat"]]},
            "properties": props,
        })
    GEOJSON_PATH.write_text(json.dumps({"type": "FeatureCollection", "features": features}, indent=2))
    return len(features)


# ---------------------------------------------------------------------------
# STEP 5: RUN
# ---------------------------------------------------------------------------
print("Paste a disaster news article, then press Enter and Control+D:")
article = sys.stdin.read()

result = structured_llm.invoke([("system", SYSTEM_PROMPT), ("human", article)])
print(f"\nFound {len(result.events)} event(s)")

conn = sqlite3.connect(DB_PATH)
init_db(conn)

for e in result.events:
    lat, lon, used, precision = geocode(e)
    save_event(conn, e, lat, lon, used, precision)
    where = ", ".join(p for p in [e.landmark, e.place, e.district, e.state, e.country] if p)
    print(f"\n- {e.event_type} | {where} | {e.date}" + ("" if e.is_current_event else "  [OLD EVENT - not mapped]"))
    print(f"  deaths: {e.deaths} | displaced: {e.displaced} | shelters damaged: {e.shelters_damaged}")
    print(f"  coords: {lat}, {lon}  (matched: {used}, precision: {precision})" if lat else "  coords: NOT FOUND (saved without a point)")
    print(f"  {e.summary}")

count = export_geojson(conn)
conn.close()
print(f"\nSaved to {DB_PATH.name}. {count} current mapped event(s) in {GEOJSON_PATH.name}")
print("Always check the 'matched' line above: the map lookup can pick the wrong place with the same name.")

# ---------------------------------------------------------------------------
# SAMPLE INPUT TO PASTE (made-up article for practice)
#
#   GUWAHATI, July 4, 2025: Heavy rain over the past three days has triggered
#   floods across Assam. In Dhemaji district, 6 people have died and nearly
#   12,000 residents have been moved to relief camps. In Morigaon, rising
#   waters of the Brahmaputra have displaced about 8,500 people, though no
#   deaths have been reported. Separately, a landslide on July 3 near
#   Haflong in Dima Hasao district killed 3 people.
#
# Expected: 3 events (2 floods + 1 landslide).
# Morigaon deaths comes out as None, not 0 -> "no deaths have been REPORTED" is not
# the same as "zero deaths". If you want 0 there, change the deaths description.
#
# ---------------------------------------------------------------------------
# OPENING IT IN QGIS
#   1. Drag disaster_events.geojson onto the QGIS map (or Layer > Add Layer > Add Vector Layer)
#   2. Add a basemap: Browser panel > XYZ Tiles > OpenStreetMap
#   3. Layer Properties > Symbology > Categorized on "event_type" -> a colour per hazard
#      or Graduated on "displaced" with size -> bigger circles = more people affected
#   4. Join with a district boundary layer on the "district" field to make a choropleth
#   After a new run: right-click the layer > Refresh (or remove and re-add it)
# ---------------------------------------------------------------------------
