"""Thin wrapper around the GBIF API (https://techdocs.gbif.org/en/openapi/).

Only read-only endpoints are used, so no GBIF account or key is needed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .http import ApiError, JsonApiClient
from .safety import clean_text

BASE_URL = "https://api.gbif.org"
CONTACT_ENV = "GBIF_CONTACT"

_DOI = re.compile(r"^10\.\d{4,9}/\S+$")
_DOI_URL = re.compile(r"^https?://(dx\.)?doi\.org/", re.IGNORECASE)
_DOWNLOAD_KEY = re.compile(r"^\d{7}-\d{15}$")


def normalize_doi(raw: str) -> str:
    """Return a bare DOI, or raise ValueError."""
    value = _DOI_URL.sub("", (raw or "").strip())
    if value.lower().startswith("doi:"):
        value = value[4:]
    if len(value) > 200 or not _DOI.match(value):
        raise ValueError("doi must look like 10.1234/abc (a DOI URL is also accepted)")
    return value


class Gbif:
    def __init__(
        self,
        contact: str | None = None,
        *,
        cache_dir: Path | None = None,
        cache_ttl: float = 24 * 3600,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_options: Any,
    ) -> None:
        # GBIF asks clients to put a contact URL or email in the User-Agent.
        agent = "field-naturalist-mcp/0.1"
        contact = clean_text(contact, 120)
        if contact:
            agent += f" ({contact})"
        # GBIF publishes no fixed rate limit. Four requests a second is a
        # polite ceiling; 429 responses are handled by the client's backoff.
        self._client = JsonApiClient(
            BASE_URL,
            headers={"User-Agent": agent},
            min_interval=0.25,
            cache_ttl=cache_ttl,
            cache_dir=cache_dir,
            transport=transport,
            **client_options,
        )

    @classmethod
    def from_env(cls) -> Gbif:
        cache_dir = Path(
            os.environ.get(
                "FIELD_NATURALIST_CACHE_DIR", Path.home() / ".cache" / "field-naturalist"
            )
        )
        ttl = float(os.environ.get("FIELD_NATURALIST_CACHE_TTL", 24 * 3600))
        return cls(os.environ.get(CONTACT_ENV), cache_dir=cache_dir, cache_ttl=ttl)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def match_name(self, name: str) -> dict[str, Any]:
        """Match a scientific name against the GBIF backbone taxonomy."""
        return await self._client.get("/v2/species/match", {"scientificName": name})

    async def taxon(self, key: int) -> dict[str, Any] | None:
        try:
            return await self._client.get(f"/v1/species/{int(key)}")
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    async def occurrence_facets(
        self, filters: dict[str, Any], facets: list[str], facet_limit: int = 300
    ) -> tuple[int, dict[str, dict[str, int]]]:
        """Count matching occurrence records, grouped by each facet.

        Returns (total, {facet_name: {value: count}}). No records are downloaded.
        """
        params: dict[str, Any] = {
            **filters,
            "limit": 0,
            "facet": facets,
            "facetLimit": facet_limit,
            "facetMincount": 1,
        }
        body = await self._client.get("/v1/occurrence/search", params)
        grouped: dict[str, dict[str, int]] = {name: {} for name in facets}
        wanted = {_facet_field(name): name for name in facets}
        for facet in body.get("facets") or []:
            name = wanted.get(str(facet.get("field", "")).upper())
            if name is None:
                continue
            for row in facet.get("counts") or []:
                grouped[name][str(row.get("name"))] = int(row.get("count") or 0)
        return int(body.get("count") or 0), grouped

    async def countries(self) -> dict[str, str]:
        """Map ISO 3166-1 alpha-2 codes to country names."""
        rows = await self._client.get("/v1/enumeration/country")
        return {
            str(row.get("iso2")): clean_text(row.get("title"), 80)
            for row in rows
            if isinstance(row, dict) and row.get("iso2")
        }

    async def literature_by_doi(self, doi: str) -> dict[str, Any] | None:
        body = await self._client.get("/v1/literature/search", {"doi": doi, "limit": 1})
        results = body.get("results") or []
        return results[0] if results else None

    async def download(self, key: str) -> dict[str, Any] | None:
        if not _DOWNLOAD_KEY.match(key):
            return None
        try:
            return await self._client.get("/v1/occurrence/download/" + quote(key, safe="-"))
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise


def _facet_field(name: str) -> str:
    """GBIF returns facet names in UPPER_SNAKE_CASE (basisOfRecord -> BASIS_OF_RECORD)."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).upper()
