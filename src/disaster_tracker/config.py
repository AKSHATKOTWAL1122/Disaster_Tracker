"""Settings from environment variables or a .env file (spec 001, R2; spec 002 §8; spec 004 §12; spec 005 §10;
spec 006 §13; spec 008 §7)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, find_dotenv

# Chosen 2026-12-03 (spec 001 design, amendment A1): it answers as itself and gave identical
# output on repeated runs. "gemini-2.5-flash" is now answered by gemini-3.5-flash-lite, which
# ignores temperature. The model that really answered is recorded on every report anyway.
DEFAULT_MODEL = "gemini-3.1-flash-lite"
DEFAULT_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
DEFAULT_USER_AGENT = "disaster-tracker/0.1 (spec-driven learning project)"
DEFAULT_GEOCODE_CACHE_DAYS = 90
DEFAULT_MERGE_KM = 10.0        # two reports this close can be one event (spec 005, S005-2.1)
DEFAULT_MERGE_DAYS = 3         # ... if their dates are at most this many days apart
LANDMARKS_FILE = "disaster_landmarks.geojson"
DEFAULT_SOURCES_FILE = "sources.toml"   # what `dtrack fetch` watches (spec 006, S006-1.1)


class ConfigError(Exception):
    """A setting is missing or not allowed. The message is written for the user."""


@dataclass(frozen=True)
class Settings:
    google_api_key: str | None
    llm_model: str
    database_url: str
    geojson_path: Path
    nominatim_url: str
    nominatim_user_agent: str
    geocode_cache_days: int = DEFAULT_GEOCODE_CACHE_DAYS    # 0 = always ask Nominatim again (S002-5.2)
    landmarks_geojson_path: Path | None = None               # None: next to geojson_path (S004-6.3)
    merge_km: float = DEFAULT_MERGE_KM                       # S005-2.4
    merge_days: int = DEFAULT_MERGE_DAYS
    data_dir: Path = Path("data")                            # fetch.lock and fetch.log (spec 006 §11)
    sources_path: Path = Path(DEFAULT_SOURCES_FILE)          # S006-1.1
    fetch_user_agent: str = DEFAULT_USER_AGENT               # S006-3.3
    reliefweb_appname: str | None = None                     # S006-2.4
    map_tiles: str | None = None                             # the dashboard's basemap; None: OpenStreetMap (S008-3.4)
    map_attribution: str | None = None                       # its credit, required with map_tiles

    @property
    def landmarks_path(self) -> Path:
        """The lines-and-areas layer: DT_LANDMARKS_GEOJSON_PATH, else next to the point layer (S004-6.3)."""
        return self.landmarks_geojson_path or self.geojson_path.with_name(LANDMARKS_FILE)

    def require_api_key(self) -> str:
        """The API key, or a ConfigError that tells the user where to put it (S001-2.4)."""
        if not self.google_api_key:
            raise ConfigError(
                "GOOGLE_API_KEY is not set. Put it in a .env file in the project folder "
                "(copy .env.example to .env) or export it in your shell."
            )
        return self.google_api_key


def check_model_is_pinned(model: str) -> None:
    """Refuse moving aliases: they can change behind your back and shift the numbers (S001-2.2)."""
    if "latest" in model.lower():
        raise ConfigError(
            f"DT_LLM_MODEL={model!r} is a moving alias. Pin a fixed model such as "
            f"{DEFAULT_MODEL!r}, so a silent model update can't change your numbers."
        )


def load_settings(env: Mapping[str, str] | None = None, dotenv_path: str | Path | None = None) -> Settings:
    """Build Settings from the environment. Real environment variables win over .env values.

    `env` and `dotenv_path` exist for tests. Normally both are left out: os.environ is used,
    and .env is found by searching upward from the current folder.
    """
    if env is None:
        found = dotenv_path if dotenv_path is not None else find_dotenv(usecwd=True)
        file_values = {k: v for k, v in dotenv_values(found).items() if v is not None} if found else {}
        env = {**file_values, **os.environ}

    def get(name: str) -> str | None:
        value = env.get(name)
        return value.strip() if value and value.strip() else None

    model = get("DT_LLM_MODEL") or DEFAULT_MODEL
    check_model_is_pinned(model)

    cache_days_text = get("DT_GEOCODE_CACHE_DAYS") or str(DEFAULT_GEOCODE_CACHE_DAYS)
    if not cache_days_text.isdigit():
        raise ConfigError(f"DT_GEOCODE_CACHE_DAYS={cache_days_text!r} must be a whole number of days, 0 or more.")

    merge_km_text = get("DT_MERGE_KM") or str(DEFAULT_MERGE_KM)
    try:
        merge_km = float(merge_km_text)
    except ValueError:
        merge_km = float("nan")
    if not merge_km > 0 or merge_km == float("inf"):
        raise ConfigError(f"DT_MERGE_KM={merge_km_text!r} must be a distance in kilometres above 0, e.g. 10.")
    merge_days_text = get("DT_MERGE_DAYS") or str(DEFAULT_MERGE_DAYS)
    if not merge_days_text.isdigit():
        raise ConfigError(f"DT_MERGE_DAYS={merge_days_text!r} must be a whole number of days, 0 or more.")

    data_dir = Path(get("DT_DATA_DIR") or "data")
    database_url = get("DT_DATABASE_URL") or f"sqlite:///{data_dir / 'disaster_tracker.db'}"
    geojson_path = Path(get("DT_GEOJSON_PATH") or data_dir / "disaster_events.geojson")

    nominatim_user_agent = get("DT_NOMINATIM_USER_AGENT") or DEFAULT_USER_AGENT
    map_tiles, map_attribution = get("DT_MAP_TILES"), get("DT_MAP_ATTRIBUTION")
    check_map_tiles(map_tiles, map_attribution)

    return Settings(
        google_api_key=get("GOOGLE_API_KEY"),
        llm_model=model,
        database_url=database_url,
        geojson_path=geojson_path,
        nominatim_url=get("DT_NOMINATIM_URL") or DEFAULT_NOMINATIM_URL,
        nominatim_user_agent=nominatim_user_agent,
        geocode_cache_days=int(cache_days_text),
        landmarks_geojson_path=Path(landmarks) if (landmarks := get("DT_LANDMARKS_GEOJSON_PATH")) else None,
        merge_km=merge_km,
        merge_days=int(merge_days_text),
        data_dir=data_dir,
        sources_path=Path(get("DT_SOURCES") or DEFAULT_SOURCES_FILE),
        # One identity for every site: a person who put contact details in DT_NOMINATIM_USER_AGENT gets them here too.
        fetch_user_agent=get("DT_FETCH_USER_AGENT") or nominatim_user_agent,
        reliefweb_appname=get("DT_RELIEFWEB_APPNAME"),
        map_tiles=map_tiles,
        map_attribution=map_attribution,
    )


def check_map_tiles(tiles: str | None, attribution: str | None) -> None:
    """DT_MAP_TILES: an http(s) tile URL with {z}, {x} and {y}, credited by DT_MAP_ATTRIBUTION (S008-3.4)."""
    if tiles is None:
        return
    if not tiles.lower().startswith(("https://", "http://")) or not all(p in tiles for p in ("{z}", "{x}", "{y}")):
        raise ConfigError(f"DT_MAP_TILES={tiles!r} must be a tile URL starting with https:// (or http://) with {{z}}, "
                          f"{{x}} and {{y}} in it, e.g. https://tiles.example.org/{{z}}/{{x}}/{{y}}.png")
    if not attribution:
        raise ConfigError("DT_MAP_TILES is set but DT_MAP_ATTRIBUTION isn't. Every tile service requires its credit "
                          "on the map: put the text its terms give in DT_MAP_ATTRIBUTION.")
