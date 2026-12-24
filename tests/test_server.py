"""MCP-level tests. They need the official SDK: pip install "mcp>=2.4"."""

from __future__ import annotations

import datetime

import pytest

pytest.importorskip("mcp", reason="the MCP SDK is not installed")

from conftest import fake_gbif, make_transport  # noqa: E402
from mcp import Client  # noqa: E402

from field_naturalist import server  # noqa: E402
from field_naturalist.gbif import Gbif  # noqa: E402
from field_naturalist.service import FieldNaturalist  # noqa: E402

pytestmark = pytest.mark.anyio

EXPECTED_TOOLS = {"match_species", "range_shift", "first_sightings", "observation_gaps", "data_behind_paper"}


@pytest.fixture
def naturalist(recorder):
    api = Gbif(None, transport=make_transport(recorder, fake_gbif), sleep=recorder.sleep)
    server.set_naturalist(FieldNaturalist(api, today=lambda: datetime.date(2026, 12, 23)))
    yield
    server.set_naturalist(None)


async def test_tools_are_listed_with_descriptions_and_read_only_hints(naturalist):
    async with Client(server.mcp, raise_exceptions=True) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description and len(tool.description) > 60
        assert tool.annotations.read_only_hint is True
        for prop in tool.input_schema["properties"].values():
            assert prop.get("description"), f"{tool.name} has an undescribed argument"


async def test_range_shift_returns_structured_content(naturalist):
    async with Client(server.mcp, raise_exceptions=True) as client:
        result = await client.call_tool(
            "range_shift",
            {"species": "Polygonia c-album", "country": "GB", "lat_min": 50, "lat_max": 54, "band_degrees": 2},
        )
    assert result.is_error is False
    assert result.structured_content["direction"] == "northward"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("range_shift", {"species": "Apis mellifera", "country": "gb"}),
        ("range_shift", {"species": "Apis mellifera", "country": "GBR"}),
        ("range_shift", {"species": "Apis mellifera", "band_degrees": 3}),
        ("range_shift", {"species": "Apis mellifera", "lat_max": 120}),
        ("range_shift", {"species": "Apis mellifera", "early_start": "; DROP TABLE"}),
        ("first_sightings", {"species": "Apis mellifera", "max_countries": 500}),
        ("match_species", {"name": "x" * 500}),
        ("data_behind_paper", {}),
    ],
)
async def test_invalid_arguments_are_rejected_before_any_api_call(naturalist, recorder, tool, arguments):
    async with Client(server.mcp) as client:
        result = await client.call_tool(tool, arguments)
    assert result.is_error is True
    assert recorder.requests == []


async def test_service_errors_reach_the_caller_as_readable_tool_errors(naturalist):
    async with Client(server.mcp) as client:
        result = await client.call_tool("match_species", {"name": "Nonexistus fakeus"})
    assert result.is_error is True
    assert "could not match" in result.content[0].text
