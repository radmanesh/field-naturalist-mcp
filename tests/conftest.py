from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Recorder:
    """Records fake sleeps and requests so tests can assert on them."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.requests: list[httpx.Request] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


def json_response(body: Any, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body), headers=headers)


def make_transport(
    recorder: Recorder, handler: Callable[[httpx.Request], httpx.Response]
) -> httpx.MockTransport:
    def wrapped(request: httpx.Request) -> httpx.Response:
        recorder.requests.append(request)
        return handler(request)

    return httpx.MockTransport(wrapped)


# ------------------------------------------------------------- fake GBIF data

TAXON_KEY = 1898286
DOWNLOAD_KEY = "0019562-240216155721649"

BAND_YEARS = {
    "50.0": {"1975": 80, "2010": 100},
    "52.0": {"1980": 20, "1995": 999, "2015": 300},
}
COUNTRY_YEARS = {
    "GB": {"1890": 2, "1990": 50, "2020": 900},
    "SE": {"1950": 1, "2021": 40},
}


def _facet(field: str, counts: dict[str, int]) -> dict[str, Any]:
    return {"field": field, "counts": [{"name": k, "count": v} for k, v in counts.items()]}


def _match(name: str) -> dict[str, Any]:
    if name.startswith("Nonexist"):
        return {"diagnostics": {"matchType": "NONE"}, "synonym": False}
    usage = {
        "key": str(TAXON_KEY),
        "name": "Polygonia c-album (Linnaeus, 1758)",
        "canonicalName": "Polygonia c-album",
        "rank": "SPECIES",
        "status": "ACCEPTED",
    }
    body: dict[str, Any] = {
        "usage": usage,
        "classification": [
            {"key": "1", "name": "Animalia", "rank": "KINGDOM"},
            {"key": "7017", "name": "Nymphalidae\u202e", "rank": "FAMILY"},
        ],
        "diagnostics": {"matchType": "EXACT", "confidence": 99},
    }
    if name.startswith("Oldname"):
        body["usage"] = {**usage, "key": "555", "name": "Oldname synonymus", "status": "SYNONYM"}
        body["acceptedUsage"] = usage
        body["diagnostics"] = {"matchType": "FUZZY", "confidence": 85}
    return body


def fake_gbif(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    params = request.url.params
    if path == "/v2/species/match":
        return json_response(_match(params["scientificName"]))
    if path.startswith("/v1/species/"):
        if path.endswith("/999"):
            return json_response({"message": "not found"}, 404)
        return json_response(
            {"scientificName": "Polygonia c-album (Linnaeus, 1758)", "canonicalName": "Polygonia c-album",
             "rank": "SPECIES", "taxonomicStatus": "ACCEPTED"}
        )
    if path == "/v1/enumeration/country":
        return json_response([{"iso2": "GB", "title": "United Kingdom"}, {"iso2": "SE", "title": "Sweden"}])
    if path == "/v1/literature/search":
        if params["doi"] != "10.1000/known":
            return json_response({"count": 0, "results": []})
        return json_response(
            {
                "count": 1,
                "results": [
                    {
                        "title": "Butterflies on the move",
                        "year": 2021,
                        "peerReview": True,
                        "openAccess": False,
                        "relevance": ["GBIF_USED"],
                        "topics": ["CLIMATE_CHANGE"],
                        "countriesOfCoverage": ["GB"],
                        "gbifDownloadKey": [DOWNLOAD_KEY, "not-a-key"],
                    }
                ],
            }
        )
    if path == f"/v1/occurrence/download/{DOWNLOAD_KEY}":
        return json_response(
            {
                "key": DOWNLOAD_KEY,
                "doi": "10.15468/dl.abc",
                "created": "2024-02-26T17:49:29.991+00:00",
                "totalRecords": 12345,
                "numberDatasets": 7,
                "request": {
                    "predicate": {
                        "type": "and",
                        "predicates": [
                            {"type": "equals", "key": "COUNTRY", "value": "GB"},
                            {"type": "in", "key": "BASIS_OF_RECORD", "values": ["HUMAN_OBSERVATION"]},
                        ],
                    }
                },
            }
        )
    if path == "/v1/occurrence/search":
        facets = params.get_list("facet")
        if "decimalLatitude" in params:
            low = params["decimalLatitude"].split(",")[0]
            return json_response({"count": 1, "facets": [_facet("YEAR", BAND_YEARS.get(low, {}))]})
        if facets == ["country"]:
            return json_response({"count": 993, "facets": [_facet("COUNTRY", {"GB": 952, "SE": 41})]})
        if facets == ["year"]:
            return json_response({"count": 1, "facets": [_facet("YEAR", COUNTRY_YEARS[params["country"]])]})
        return json_response(
            {
                "count": 60,
                "facets": [
                    _facet("YEAR", {"2000": 10, "2001": 5, "2005": 5, "2024": 40}),
                    _facet("MONTH", {"7": 45, "8": 15}),
                    _facet("BASIS_OF_RECORD", {"HUMAN_OBSERVATION": 57, "PRESERVED_SPECIMEN": 3}),
                ],
            }
        )
    return json_response({"message": "unexpected path"}, 500)
