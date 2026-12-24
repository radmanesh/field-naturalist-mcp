from __future__ import annotations

import pytest

from field_naturalist import analysis
from field_naturalist.gbif import _facet_field, normalize_doi
from field_naturalist.service import _flatten_predicate


def test_latitude_bands_cover_the_range_without_overlap():
    assert analysis.latitude_bands(49, 52, 1) == [(49, 50), (50, 51), (51, 52)]
    assert analysis.latitude_bands(-90, 90, 10)[0] == (-90, -80)
    assert len(analysis.latitude_bands(-90, 90, 10)) == 18


def test_latitude_bands_last_band_is_clipped():
    assert analysis.latitude_bands(50, 55, 2) == [(50, 52), (52, 54), (54, 55)]


BANDS = [(50.0, 52.0), (52.0, 54.0)]
COUNTS = [{1975: 80, 2010: 100}, {1980: 20, 1995: 999, 2015: 300}]


def test_range_shift_northward():
    result = analysis.range_shift_summary(BANDS, COUNTS, (1970, 1989), (2005, 2024))
    assert result["direction"] == "northward"
    assert result["early"]["records"] == 100
    assert result["late"]["records"] == 400
    assert result["early"]["mean_latitude"] == 51.4
    assert result["late"]["mean_latitude"] == 52.5
    assert result["mean_latitude_shift_degrees"] == 1.1
    assert result["mean_latitude_shift_km"] == 122
    assert result["early"]["northern_edge_p95"] == 53.5
    assert result["late"]["share_by_band"] == {"50 to 52": 0.25, "52 to 54": 0.75}


def test_range_shift_ignores_years_outside_both_periods():
    result = analysis.range_shift_summary(BANDS, COUNTS, (1970, 1989), (2005, 2024))
    assert result["early"]["records"] + result["late"]["records"] == 500


def test_range_shift_southward_and_stable():
    flipped = analysis.range_shift_summary(BANDS, COUNTS, (2005, 2024), (2025, 2026))
    assert flipped["direction"] == "not enough records to compare"
    same = analysis.range_shift_summary(
        BANDS, [{1975: 50, 2010: 50}, {1975: 50, 2010: 50}], (1970, 1989), (2005, 2024)
    )
    assert same["direction"] == "no clear shift"
    south = analysis.range_shift_summary(
        BANDS, [{1975: 10, 2010: 90}, {1975: 90, 2010: 10}], (1970, 1989), (2005, 2024)
    )
    assert south["direction"] == "southward"


def test_range_shift_warns_about_small_samples():
    result = analysis.range_shift_summary(
        BANDS, [{1975: 3, 2010: 500}, {1975: 1, 2010: 900}], (1970, 1989), (2005, 2024)
    )
    assert result["cautions"][0].startswith("Small sample: one period has only 4 records")


def test_gap_summary_finds_missing_years_and_longest_gap():
    result = analysis.gap_summary({2000: 10, 2001: 5, 2005: 5, 2024: 40}, 1950, 2026)
    assert result["first_year"] == 2000
    assert result["last_year"] == 2024
    assert result["years_with_records"] == 4
    assert result["missing_years"][:3] == [2002, 2003, 2004]
    assert result["longest_gap"] == {"from": 2006, "to": 2023, "years": 18}
    assert result["recent_decade_share"] == round(40 / 60, 4)


def test_gap_summary_without_records():
    result = analysis.gap_summary({}, 1950, 2026)
    assert result["records"] == 0
    assert result["longest_gap"] is None


def test_gap_summary_without_gaps():
    result = analysis.gap_summary({2001: 1, 2002: 1}, 1950, 2026)
    assert result["missing_years"] == []
    assert result["longest_gap"] is None


def test_shares_and_int_keys():
    assert analysis.shares({"a": 1, "b": 3}) == {"b": 0.75, "a": 0.25}
    assert analysis.shares({}) == {}
    assert analysis.int_keys({"1999": 2, "unknown": 5}) == {1999: 2}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.1038/35102054", "10.1038/35102054"),
        (" https://doi.org/10.1038/35102054 ", "10.1038/35102054"),
        ("doi:10.1038/35102054", "10.1038/35102054"),
    ],
)
def test_normalize_doi(raw, expected):
    assert normalize_doi(raw) == expected


@pytest.mark.parametrize("raw", ["", "not a doi", "10.1/x", "11.1038/abc", "10.1038/" + "x" * 300])
def test_normalize_doi_rejects_bad_input(raw):
    with pytest.raises(ValueError):
        normalize_doi(raw)


def test_facet_field_names():
    assert _facet_field("year") == "YEAR"
    assert _facet_field("basisOfRecord") == "BASIS_OF_RECORD"


def test_flatten_predicate_is_bounded_and_cleaned():
    nested: dict = {"type": "equals", "key": "COUNTRY\u202e", "value": "GB"}
    for _ in range(20):
        nested = {"type": "not", "predicate": nested}
    out: list[str] = []
    _flatten_predicate(nested, out)
    assert out == []  # deeper than the depth limit, so nothing is read

    out = []
    _flatten_predicate(
        {"type": "and", "predicates": [{"type": "equals", "key": "COUNTRY\u202e", "value": "GB"}]}, out
    )
    assert out == ["COUNTRY equals GB"]
