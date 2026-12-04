"""What the LLM must return for each article.

Copied unchanged from legacy/10.Disaster_news_to_database.py (spec 001, decision D4).
The field descriptions are part of the prompt Gemini sees. Changing any of them changes
the extraction, and tests/test_extract.py will then ask you to bump PROMPT_VERSION.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

HazardCode = Literal[
    "flood", "flash_flood", "cyclone", "earthquake", "landslide", "drought",
    "heatwave", "cloudburst", "wildfire", "storm", "tsunami", "industrial_accident", "other",
]


class DisasterEvent(BaseModel):
    # Literal -> fixed list, so "Flood", "flooding", "floods" all end up as "flood"
    # (free-text categories make QGIS styling by type a mess). Each value maps to
    # GLIDE / EM-DAT codes in hazards.py.
    event_type: HazardCode = Field(description="Type of hazard. Use 'other' if none fit")

    # Landmark -> roads, bridges, rivers, dams. Without this field the LLM dropped
    # "Route 40 closed at Ein Avdat" because it wasn't a town or district.
    landmark: str | None = Field(
        default=None,
        description="Specific road, bridge, river, dam or site affected, e.g. 'Tze'elim Bridge, Route 234'. None if not mentioned",
    )
    place: str | None = Field(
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
    district: str | None = Field(default=None, description="District name, if mentioned or clearly known")
    state: str | None = Field(default=None, description="State, province or region (e.g. 'Negev', 'Assam'), if known")
    country: str = Field(description="Country where the event happened")
    # ISO code -> lets the map lookup search ONLY inside that country
    country_code: str | None = Field(
        default=None, description="Two-letter ISO country code in lowercase, e.g. 'in', 'il', 'ps'"
    )

    date: str | None = Field(
        default=None,
        description=(
            "Date the event happened as YYYY-MM-DD. Use YYYY-MM if only month is known. None if unknown. "
            "'Today', 'yesterday', 'last night', weekdays and dates without a year count from the publication "
            "date given before the article. Never guess a year"
        ),
    )

    # Optional numbers, default None -> "not reported" is NOT the same as "zero"
    # "No deaths have been reported" became 0 (spec 001 A1). The rule sits on the field, where the
    # model decides the value: the same rule only in the system prompt didn't fix it (spec 003 §12).
    # In Hindi and Hebrew it still became 0 (spec 006 design §9): the rule now says it holds in any language.
    deaths: int | None = Field(
        default=None, ge=0,
        description=(
            "Number of PEOPLE killed. None if not reported. 'No deaths have been reported' or 'no deaths were "
            "reported' is not a number: None. This holds in every language: wherever the article says that no "
            "deaths or casualties have been reported or are known so far, the value is None. A sentence that "
            "no casualties or injuries were reported is about the reports, not a count: None, even when everyone "
            "named in the article is safe. 0 only if the article says as a fact that nobody died"
        ),
    )
    displaced: int | None = Field(
        default=None, ge=0,
        description=(
            "Number of PEOPLE displaced, evacuated or in relief camps. Only a count of people. "
            "Never put a count of tents, houses, families or buildings here. None if no count of people is given"
        ),
    )
    # Separate field -> "20,000 tents flooded" was wrongly saved as 20,000 people displaced
    shelters_damaged: int | None = Field(
        default=None, ge=0,
        description=(
            "Number of houses, tents, shelters or buildings damaged or destroyed. None if not reported, including "
            "'no damage was reported'. 0 only if the article says as a fact that nothing was damaged"
        ),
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
