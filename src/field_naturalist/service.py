"""The five Field Naturalist operations, independent of the MCP layer."""

from __future__ import annotations

import datetime
from collections.abc import Callable
from typing import Any

from . import analysis
from .gbif import Gbif, normalize_doi
from .http import ApiError
from .safety import clean_text, with_notice

MAX_BANDS = 40
EARLIEST_YEAR = 1600


class NaturalistError(Exception):
    """A failure the caller can understand and usually fix."""


def _explain(exc: ApiError, what: str) -> NaturalistError:
    if exc.status == 400:
        return NaturalistError(f"GBIF rejected the request for {what} ({exc.message}).")
    if exc.status == 429:
        return NaturalistError(
            "GBIF is still rate limiting after several retries. Try again in a minute."
        )
    return NaturalistError(f"GBIF request for {what} failed ({exc.message}).")


def _flatten_predicate(predicate: Any, out: list[str], depth: int = 0) -> None:
    """Turn a GBIF download filter into short 'KEY = value' strings."""
    if not isinstance(predicate, dict) or depth > 6 or len(out) >= 12:
        return
    for child in predicate.get("predicates") or []:
        _flatten_predicate(child, out, depth + 1)
    if isinstance(predicate.get("predicate"), dict):
        _flatten_predicate(predicate["predicate"], out, depth + 1)
    key = predicate.get("key")
    if key:
        values = predicate.get("values") or [predicate.get("value")]
        shown = ", ".join(clean_text(v, 40) for v in values[:5] if v is not None)
        out.append(f"{clean_text(key, 40)} {clean_text(predicate.get('type'), 20)} {shown}".strip())


class FieldNaturalist:
    def __init__(self, api: Gbif, *, today: Callable[[], datetime.date] = datetime.date.today) -> None:
        self._api = api
        self._today = today

    # ---------------------------------------------------------------- taxa

    async def match_species(self, name: str) -> dict[str, Any]:
        return with_notice({"taxon": await self._resolve(name)})

    async def _resolve(self, species: str) -> dict[str, Any]:
        species = clean_text(species, 120)
        if len(species) < 2:
            raise NaturalistError("species must be a scientific name or a GBIF taxon key")
        try:
            if species.isdigit():
                return await self._resolve_key(int(species))
            body = await self._api.match_name(species)
        except ApiError as exc:
            raise _explain(exc, "the species name") from exc

        diagnostics = body.get("diagnostics") or {}
        match_type = clean_text(diagnostics.get("matchType"), 20) or "NONE"
        # For a synonym GBIF also returns the accepted name; records are filed there.
        usage = body.get("acceptedUsage") or body.get("usage")
        if match_type == "NONE" or not isinstance(usage, dict) or not str(usage.get("key", "")).isdigit():
            raise NaturalistError(
                f"GBIF could not match {species!r} to a taxon. Use a scientific name "
                "such as 'Polygonia c-album'; common names are not matched."
            )
        confidence = diagnostics.get("confidence")
        warnings = []
        if match_type != "EXACT":
            warnings.append(f"Match type is {match_type}, not EXACT. Check the matched name.")
        if isinstance(confidence, int) and confidence < 90:
            warnings.append(f"Match confidence is {confidence} out of 100.")
        if body.get("acceptedUsage"):
            warnings.append("The name given is a synonym. The accepted name is used.")
        return {
            "taxon_key": int(usage["key"]),
            "scientific_name": clean_text(usage.get("name"), 160),
            "canonical_name": clean_text(usage.get("canonicalName"), 120),
            "rank": clean_text(usage.get("rank"), 30),
            "status": clean_text(usage.get("status"), 30),
            "match_type": match_type,
            "confidence": confidence,
            "classification": {
                clean_text(row.get("rank"), 30).lower(): clean_text(row.get("name"), 80)
                for row in body.get("classification") or []
                if isinstance(row, dict) and row.get("rank")
            },
            "warnings": warnings,
        }

    async def _resolve_key(self, key: int) -> dict[str, Any]:
        taxon = await self._api.taxon(key)
        if taxon is None:
            raise NaturalistError(f"GBIF has no taxon with key {key}.")
        return {
            "taxon_key": key,
            "scientific_name": clean_text(taxon.get("scientificName"), 160),
            "canonical_name": clean_text(taxon.get("canonicalName"), 120),
            "rank": clean_text(taxon.get("rank"), 30),
            "status": clean_text(taxon.get("taxonomicStatus"), 30),
            "match_type": "KEY",
            "confidence": None,
            "classification": {},
            "warnings": [],
        }

    async def _facets(
        self, filters: dict[str, Any], facets: list[str], facet_limit: int = 400
    ) -> tuple[int, dict[str, dict[str, int]]]:
        try:
            return await self._api.occurrence_facets(filters, facets, facet_limit)
        except ApiError as exc:
            raise _explain(exc, "occurrence counts") from exc

    # ---------------------------------------------------------------- tools

    async def range_shift(
        self,
        species: str,
        early_start: int,
        early_end: int,
        late_start: int,
        late_end: int,
        country: str | None,
        lat_min: float,
        lat_max: float,
        band_degrees: float,
    ) -> dict[str, Any]:
        this_year = self._today().year
        if not (EARLIEST_YEAR <= early_start <= early_end < late_start <= late_end <= this_year):
            raise NaturalistError(
                "Periods must satisfy early_start <= early_end < late_start <= late_end, "
                f"between {EARLIEST_YEAR} and {this_year}."
            )
        lat_min, lat_max, band_degrees = float(lat_min), float(lat_max), float(band_degrees)
        if lat_min >= lat_max:
            raise NaturalistError("lat_min must be less than lat_max.")
        bands = analysis.latitude_bands(lat_min, lat_max, band_degrees)
        if len(bands) > MAX_BANDS:
            raise NaturalistError(
                f"That is {len(bands)} latitude bands; the limit is {MAX_BANDS} (one GBIF "
                "request each). Use a larger band_degrees or a narrower latitude range."
            )

        taxon = await self._resolve(species)
        per_band: list[dict[int, int]] = []
        for index, (low, high) in enumerate(bands):
            # GBIF ranges include both ends. Stop just short of the upper edge,
            # except in the last band, so no record is counted in two bands.
            upper = high if index == len(bands) - 1 else round(high - 1e-5, 5)
            filters: dict[str, Any] = {
                "taxonKey": taxon["taxon_key"],
                "hasCoordinate": True,
                "hasGeospatialIssue": False,
                "decimalLatitude": f"{low},{upper}",
                "year": f"{early_start},{late_end}",
            }
            if country:
                filters["country"] = country
            _, grouped = await self._facets(filters, ["year"], late_end - early_start + 1)
            per_band.append(analysis.int_keys(grouped["year"]))

        return with_notice(
            {
                "taxon": taxon,
                "country": country,
                "latitude_range": [lat_min, lat_max],
                **analysis.range_shift_summary(
                    bands, per_band, (early_start, early_end), (late_start, late_end)
                ),
                "source": "GBIF occurrence search, records with coordinates and no geospatial issue",
            }
        )

    async def first_sightings(self, species: str, max_countries: int) -> dict[str, Any]:
        taxon = await self._resolve(species)
        base = {"taxonKey": taxon["taxon_key"]}
        total, grouped = await self._facets(base, ["country"], max_countries)
        try:
            names = await self._api.countries()
        except ApiError:
            names = {}  # Country names are a convenience; codes still identify them.

        rows: list[dict[str, Any]] = []
        for code, count in grouped["country"].items():
            _, by_year = await self._facets({**base, "country": code}, ["year"])
            years = analysis.int_keys(by_year["year"])
            if not years:
                continue
            first = min(years)
            rows.append(
                {
                    "country_code": clean_text(code, 4),
                    "country": names.get(code),
                    "first_year": first,
                    "records_in_first_year": years[first],
                    "latest_year": max(years),
                    "records": count,
                }
            )
        rows.sort(key=lambda row: (row["first_year"], -row["records"]))
        return with_notice(
            {
                "taxon": taxon,
                "records_worldwide": total,
                "countries_examined": len(rows),
                "first_records": rows,
                "cautions": [
                    f"Only the {max_countries} countries with the most records are examined.",
                    "A first record is the earliest dated record shared with GBIF, which "
                    "can be a museum specimen. It is not the date the species arrived.",
                    "Very old first years can be data-entry errors. Check the source record.",
                ],
            }
        )

    async def observation_gaps(
        self, species: str, country: str | None, start_year: int
    ) -> dict[str, Any]:
        this_year = self._today().year
        if not EARLIEST_YEAR <= start_year <= this_year:
            raise NaturalistError(f"start_year must be between {EARLIEST_YEAR} and {this_year}.")
        taxon = await self._resolve(species)
        filters: dict[str, Any] = {
            "taxonKey": taxon["taxon_key"],
            "year": f"{start_year},{this_year}",
        }
        if country:
            filters["country"] = country
        total, grouped = await self._facets(filters, ["year", "month", "basisOfRecord"])
        months = analysis.int_keys(grouped["month"])
        return with_notice(
            {
                "taxon": taxon,
                "country": country,
                "window": f"{start_year}-{this_year}",
                **analysis.gap_summary(analysis.int_keys(grouped["year"]), start_year, this_year),
                "records_in_window": total,
                "records_by_month": {str(m): months.get(m, 0) for m in range(1, 13)},
                "share_by_record_type": analysis.shares(grouped["basisOfRecord"]),
                "cautions": [
                    "A year without records means no one shared a record, not that the "
                    "species was absent.",
                    analysis.EFFORT_CAUTION,
                ],
            }
        )

    async def data_behind_paper(self, doi: str) -> dict[str, Any]:
        try:
            doi = normalize_doi(doi)
        except ValueError as exc:
            raise NaturalistError(str(exc)) from exc
        try:
            record = await self._api.literature_by_doi(doi)
        except ApiError as exc:
            raise _explain(exc, "the literature record") from exc
        if record is None:
            raise NaturalistError(
                f"GBIF's literature index has no entry for DOI {doi}. GBIF only indexes "
                "papers it has found using or discussing GBIF-mediated data."
            )

        download_keys = [str(k) for k in (record.get("gbifDownloadKey") or [])]
        downloads: list[dict[str, Any]] = []
        for key in download_keys[:3]:
            try:
                detail = await self._api.download(key)
            except ApiError:
                detail = None
            if detail is None:
                continue
            filters: list[str] = []
            _flatten_predicate((detail.get("request") or {}).get("predicate"), filters)
            downloads.append(
                {
                    "download_key": clean_text(detail.get("key"), 40),
                    "download_doi": clean_text(detail.get("doi"), 80) or None,
                    "created": clean_text(detail.get("created"), 40) or None,
                    "records": detail.get("totalRecords"),
                    "datasets": detail.get("numberDatasets"),
                    "filters": filters,
                }
            )

        return with_notice(
            {
                "doi": doi,
                "title": clean_text(record.get("title"), 300),
                "year": record.get("year"),
                "peer_reviewed": record.get("peerReview"),
                "open_access": record.get("openAccess"),
                "gbif_relevance": [clean_text(v, 40) for v in record.get("relevance") or []],
                "topics": [clean_text(v, 40) for v in record.get("topics") or []],
                "countries_of_coverage": [
                    clean_text(v, 4) for v in (record.get("countriesOfCoverage") or [])[:30]
                ],
                "gbif_downloads_cited": len(download_keys),
                "downloads": downloads,
            }
        )
