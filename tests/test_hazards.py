import re
from typing import get_args

from sqlalchemy import select

from disaster_tracker.hazards import HAZARDS, NATURAL, TECHNOLOGICAL
from disaster_tracker.models import HazardType
from disaster_tracker.schema import DisasterEvent

# Every code in GLIDE's "Select Event" list (glidenumber.net search page, checked 2026-12-03).
GLIDE_CODES = {
    "CW", "CE", "DR", "EQ", "EP", "EC", "ET", "FA", "FR", "FF", "FL", "HT", "IN", "LS",
    "MS", "OT", "ST", "SL", "AV", "SS", "AC", "TO", "TC", "TS", "VW", "VO", "WV", "WF",
}
EMDAT_KEY = re.compile(r"^(nat|tec)-[a-z]{3}-[a-z]{3}-[a-z]{3}$")


def schema_hazard_types() -> set[str]:
    return set(get_args(DisasterEvent.model_fields["event_type"].annotation))


def test_every_schema_hazard_has_a_mapping():
    """S001-5.3: the test suite fails if the LLM schema gains a hazard type with no mapping."""
    missing = schema_hazard_types() - set(HAZARDS)
    assert not missing, f"add these to hazards.py with their GLIDE/EM-DAT codes: {sorted(missing)}"
    assert set(HAZARDS) == schema_hazard_types(), "hazards.py lists types the LLM can never return"


def test_mapping_uses_real_glide_and_emdat_codes():
    """S001-5.1: every hazard maps to a GLIDE code from the official list, and a well-formed EM-DAT key."""
    for h in HAZARDS.values():
        assert h.glide_code in GLIDE_CODES, h
        if h.code == "other":
            assert (h.glide_code, h.emdat_key) == ("OT", None)
        else:
            assert h.emdat_key and EMDAT_KEY.match(h.emdat_key), h
            expected_group = TECHNOLOGICAL if h.emdat_key.startswith("tec-") else NATURAL
            assert h.emdat_group == expected_group, h


def test_mapping_matches_the_design_table():
    """S001-5.1: the mapping is the one in design.md §3."""
    table = {code: (h.glide_code, h.emdat_key) for code, h in HAZARDS.items()}
    assert table == {
        "flood": ("FL", "nat-hyd-flo-flo"),
        "flash_flood": ("FF", "nat-hyd-flo-fla"),
        "cloudburst": ("FF", "nat-hyd-flo-fla"),
        "cyclone": ("TC", "nat-met-sto-tro"),
        "storm": ("ST", "nat-met-sto-sto"),
        "earthquake": ("EQ", "nat-geo-ear-gro"),
        "tsunami": ("TS", "nat-geo-ear-tsu"),
        "landslide": ("LS", "nat-hyd-mmw-lan"),
        "drought": ("DR", "nat-cli-dro-dro"),
        "heatwave": ("HT", "nat-met-ext-hea"),
        "wildfire": ("WF", "nat-cli-wil-wil"),
        "industrial_accident": ("AC", "tec-ind-ind-ind"),
        "other": ("OT", None),
    }
    assert HAZARDS["landslide"].emdat_subgroup == "Hydrological"
    assert HAZARDS["industrial_accident"].emdat_subgroup == "Industrial accident"


def test_hazard_types_table_is_seeded_from_the_mapping(sessions):
    """S001-5.2: the mapping is stored in the hazard_types table."""
    with sessions() as s:
        rows = {r.code: r for r in s.scalars(select(HazardType))}
    assert set(rows) == set(HAZARDS)
    for code, h in HAZARDS.items():
        row = rows[code]
        assert (row.glide_code, row.emdat_key, row.emdat_group, row.emdat_subgroup, row.emdat_subtype) == (
            h.glide_code, h.emdat_key, h.emdat_group, h.emdat_subgroup, h.emdat_subtype)
