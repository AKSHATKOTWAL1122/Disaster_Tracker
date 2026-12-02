"""Our hazard types mapped to the GLIDE and EM-DAT standards (spec 001, R5).

Sources, checked 2026-12-03:
  EM-DAT: https://doc.emdat.be/docs/data-structure-and-content/disaster-classification-system/
  GLIDE:  the "Select Event" list at https://glidenumber.net/glide/public/search/search.jsp

The LLM still picks from our own list (see schema.py). These codes are stored next to it,
so the data can be joined with EM-DAT or GLIDE-coded datasets.
"""

from __future__ import annotations

from dataclasses import dataclass

NATURAL = "Natural"
TECHNOLOGICAL = "Technological"


@dataclass(frozen=True)
class Hazard:
    code: str                    # our code, what the LLM returns
    label: str
    glide_code: str
    emdat_key: str | None
    emdat_group: str | None
    emdat_subgroup: str | None
    emdat_type: str | None
    emdat_subtype: str | None
    note: str | None = None


_FLOOD = ("Hydrological", "Flood")

HAZARDS: dict[str, Hazard] = {
    h.code: h
    for h in [
        Hazard("flood", "Flood", "FL", "nat-hyd-flo-flo", NATURAL, *_FLOOD, "Flood (General)"),
        Hazard("flash_flood", "Flash flood", "FF", "nat-hyd-flo-fla", NATURAL, *_FLOOD, "Flash flood"),
        Hazard(
            "cloudburst", "Cloudburst", "FF", "nat-hyd-flo-fla", NATURAL, *_FLOOD, "Flash flood",
            note="Our mapping: neither standard has a cloudburst code. Its damage is flash flooding.",
        ),
        Hazard("cyclone", "Tropical cyclone", "TC", "nat-met-sto-tro", NATURAL,
               "Meteorological", "Storm", "Tropical cyclone"),
        Hazard("storm", "Storm", "ST", "nat-met-sto-sto", NATURAL,
               "Meteorological", "Storm", "Storm (General)",
               note="GLIDE ST is 'Severe local storm'."),
        Hazard("earthquake", "Earthquake", "EQ", "nat-geo-ear-gro", NATURAL,
               "Geophysical", "Earthquake", "Ground movement"),
        Hazard("tsunami", "Tsunami", "TS", "nat-geo-ear-tsu", NATURAL,
               "Geophysical", "Earthquake", "Tsunami"),
        Hazard(
            "landslide", "Landslide", "LS", "nat-hyd-mmw-lan", NATURAL,
            "Hydrological", "Mass movement (wet)", "Landslide (wet)",
            note="Our mapping: assumed rain-triggered. Earthquake-triggered is nat-geo-mmd-lan.",
        ),
        Hazard("drought", "Drought", "DR", "nat-cli-dro-dro", NATURAL,
               "Climatological", "Drought", "Drought"),
        Hazard("heatwave", "Heat wave", "HT", "nat-met-ext-hea", NATURAL,
               "Meteorological", "Extreme temperature", "Heat wave"),
        Hazard("wildfire", "Wildfire", "WF", "nat-cli-wil-wil", NATURAL,
               "Climatological", "Wildfire", "Wildfire (General)"),
        Hazard("industrial_accident", "Industrial accident", "AC", "tec-ind-ind-ind", TECHNOLOGICAL,
               "Industrial accident", "Industrial accident (General)", "Industrial accident (General)"),
        Hazard("other", "Other", "OT", None, None, None, None, None),
    ]
}


def hazard(code: str) -> Hazard:
    """Look up a hazard by our code. A KeyError means the schema and this table disagree."""
    return HAZARDS[code]
