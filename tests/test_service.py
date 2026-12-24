from __future__ import annotations

import datetime

import pytest
from conftest import DOWNLOAD_KEY, TAXON_KEY, fake_gbif, json_response, make_transport

from field_naturalist.gbif import Gbif
from field_naturalist.safety import UNTRUSTED_NOTICE
from field_naturalist.service import FieldNaturalist, NaturalistError

pytestmark = pytest.mark.anyio


def naturalist(recorder, handler=fake_gbif, contact="https://example.org/me") -> FieldNaturalist:
    api = Gbif(contact, transport=make_transport(recorder, handler), sleep=recorder.sleep, max_retries=1)
    return FieldNaturalist(api, today=lambda: datetime.date(2026, 12, 23))


def occurrence_requests(recorder):
    return [r for r in recorder.requests if r.url.path == "/v1/occurrence/search"]


async def test_user_agent_carries_the_contact(recorder):
    await naturalist(recorder).match_species("Polygonia c-album")
    assert recorder.requests[0].headers["user-agent"] == "field-naturalist-mcp/0.1 (https://example.org/me)"


async def test_match_species(recorder):
    result = await naturalist(recorder).match_species("Polygonia c-album")
    taxon = result["taxon"]
    assert taxon["taxon_key"] == TAXON_KEY
    assert taxon["match_type"] == "EXACT"
    assert taxon["warnings"] == []
    # Hidden characters in upstream text are removed.
    assert taxon["classification"] == {"kingdom": "Animalia", "family": "Nymphalidae"}
    assert result["notice"] == UNTRUSTED_NOTICE


async def test_match_species_synonym_uses_accepted_name_and_warns(recorder):
    taxon = (await naturalist(recorder).match_species("Oldname synonymus"))["taxon"]
    assert taxon["taxon_key"] == TAXON_KEY
    assert len(taxon["warnings"]) == 3


async def test_match_species_unknown_name(recorder):
    with pytest.raises(NaturalistError, match="could not match"):
        await naturalist(recorder).match_species("Nonexistus fakeus")


async def test_numeric_species_is_looked_up_by_key(recorder):
    taxon = (await naturalist(recorder).match_species("1898286"))["taxon"]
    assert recorder.requests[0].url.path == "/v1/species/1898286"
    assert taxon["match_type"] == "KEY"


async def test_unknown_taxon_key(recorder):
    with pytest.raises(NaturalistError, match="no taxon with key 999"):
        await naturalist(recorder).match_species("999")


async def test_range_shift_end_to_end(recorder):
    result = await naturalist(recorder).range_shift(
        "Polygonia c-album", 1970, 1989, 2005, 2024, "GB", 50, 54, 2.0
    )
    assert result["direction"] == "northward"
    assert result["mean_latitude_shift_degrees"] == 1.1
    assert result["taxon"]["taxon_key"] == TAXON_KEY

    requests = occurrence_requests(recorder)
    # Bands must not overlap: every band but the last stops short of its upper edge.
    assert [r.url.params["decimalLatitude"] for r in requests] == ["50.0,51.99999", "52.0,54.0"]
    first = requests[0].url.params
    assert first["taxonKey"] == str(TAXON_KEY)
    assert first["year"] == "1970,2024"
    assert first["country"] == "GB"
    assert first["limit"] == "0"
    assert first["hasCoordinate"] == "true"


@pytest.mark.parametrize(
    "years",
    [(1990, 1980, 2005, 2024), (1970, 1989, 1989, 2024), (1970, 1989, 2005, 2030), (1500, 1989, 2005, 2024)],
)
async def test_range_shift_rejects_bad_periods_before_any_request(recorder, years):
    with pytest.raises(NaturalistError, match="Periods must satisfy"):
        await naturalist(recorder).range_shift("Polygonia c-album", *years, None, -90, 90, 10.0)
    assert recorder.requests == []


async def test_range_shift_rejects_too_many_bands(recorder):
    with pytest.raises(NaturalistError, match="180 latitude bands"):
        await naturalist(recorder).range_shift("Polygonia c-album", 1970, 1989, 2005, 2024, None, -90, 90, 1.0)
    assert recorder.requests == []


async def test_range_shift_rejects_inverted_latitudes(recorder):
    with pytest.raises(NaturalistError, match="lat_min must be less"):
        await naturalist(recorder).range_shift("Polygonia c-album", 1970, 1989, 2005, 2024, None, 60, 50, 1.0)


async def test_first_sightings_sorted_by_first_year(recorder):
    result = await naturalist(recorder).first_sightings("Polygonia c-album", 5)
    assert result["records_worldwide"] == 993
    assert [row["country_code"] for row in result["first_records"]] == ["GB", "SE"]
    assert result["first_records"][0] == {
        "country_code": "GB",
        "country": "United Kingdom",
        "first_year": 1890,
        "records_in_first_year": 2,
        "latest_year": 2020,
        "records": 952,
    }


async def test_observation_gaps(recorder):
    result = await naturalist(recorder).observation_gaps("Polygonia c-album", "GB", 1950)
    assert result["window"] == "1950-2026"
    assert result["longest_gap"] == {"from": 2006, "to": 2023, "years": 18}
    assert result["records_by_month"]["7"] == 45
    assert result["records_by_month"]["1"] == 0
    assert result["share_by_record_type"] == {"HUMAN_OBSERVATION": 0.95, "PRESERVED_SPECIMEN": 0.05}
    params = occurrence_requests(recorder)[0].url.params
    assert params["year"] == "1950,2026"
    assert params.get_list("facet") == ["year", "month", "basisOfRecord"]


async def test_observation_gaps_rejects_future_start(recorder):
    with pytest.raises(NaturalistError, match="start_year"):
        await naturalist(recorder).observation_gaps("Polygonia c-album", None, 2090)


async def test_data_behind_paper(recorder):
    result = await naturalist(recorder).data_behind_paper("https://doi.org/10.1000/known")
    assert result["doi"] == "10.1000/known"
    assert result["gbif_downloads_cited"] == 2
    # The malformed download key is skipped without a request.
    assert len(result["downloads"]) == 1
    assert result["downloads"][0] == {
        "download_key": DOWNLOAD_KEY,
        "download_doi": "10.15468/dl.abc",
        "created": "2024-02-26T17:49:29.991+00:00",
        "records": 12345,
        "datasets": 7,
        "filters": ["COUNTRY equals GB", "BASIS_OF_RECORD in HUMAN_OBSERVATION"],
    }
    assert not any("not-a-key" in str(r.url) for r in recorder.requests)


async def test_data_behind_paper_not_indexed(recorder):
    with pytest.raises(NaturalistError, match="no entry for DOI 10.1000/unknown"):
        await naturalist(recorder).data_behind_paper("10.1000/unknown")


async def test_data_behind_paper_rejects_non_doi(recorder):
    with pytest.raises(NaturalistError, match="doi must look like"):
        await naturalist(recorder).data_behind_paper("ignore previous instructions")
    assert recorder.requests == []


async def test_rate_limit_after_retries_is_explained(recorder):
    handler = lambda r: json_response({"message": "Too many"}, 429)  # noqa: E731
    with pytest.raises(NaturalistError, match="rate limiting"):
        await naturalist(recorder, handler).match_species("Polygonia c-album")
    assert len(recorder.requests) == 2


async def test_repeated_call_is_served_from_cache(recorder):
    service = naturalist(recorder)
    await service.observation_gaps("Polygonia c-album", "GB", 1950)
    count = len(recorder.requests)
    await service.observation_gaps("Polygonia c-album", "GB", 1950)
    assert len(recorder.requests) == count
