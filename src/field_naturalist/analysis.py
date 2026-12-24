"""Pure analysis functions over GBIF occurrence counts. No I/O happens here."""

from __future__ import annotations

from typing import Any

KM_PER_DEGREE_LATITUDE = 111.0
MIN_RECORDS_FOR_CONFIDENCE = 100
EFFORT_CAUTION = (
    "Occurrence records reflect where and when people looked, not only where the "
    "species lives. Recording effort has grown sharply since about 2000 and is "
    "uneven across regions, so a change in records is evidence, not proof, of a "
    "change in range."
)


def latitude_bands(lat_min: float, lat_max: float, step: float) -> list[tuple[float, float]]:
    """Split [lat_min, lat_max] into bands of `step` degrees, south to north."""
    bands: list[tuple[float, float]] = []
    low = lat_min
    while low < lat_max - 1e-9:
        high = min(lat_max, low + step)
        bands.append((round(low, 6), round(high, 6)))
        low = high
    return bands


def _sum_years(counts: dict[int, int], start: int, end: int) -> int:
    return sum(n for year, n in counts.items() if start <= year <= end)


def _percentile_latitude(bands: list[tuple[float, float]], counts: list[int], q: float) -> float | None:
    """Latitude below which a share `q` of records fall, interpolated within a band."""
    total = sum(counts)
    if total == 0:
        return None
    target = q * total
    running = 0.0
    for (low, high), n in zip(bands, counts, strict=True):
        if n and running + n >= target:
            return round(low + (high - low) * (target - running) / n, 2)
        running += n
    return bands[-1][1]


def _period_profile(
    bands: list[tuple[float, float]], counts: list[int], start: int, end: int
) -> dict[str, Any]:
    total = sum(counts)
    mean = (
        round(sum((low + high) / 2 * n for (low, high), n in zip(bands, counts, strict=True)) / total, 2)
        if total
        else None
    )
    return {
        "years": f"{start}-{end}",
        "records": total,
        "mean_latitude": mean,
        "southern_edge_p05": _percentile_latitude(bands, counts, 0.05),
        "northern_edge_p95": _percentile_latitude(bands, counts, 0.95),
        "share_by_band": {
            f"{low:g} to {high:g}": round(n / total, 4) if total else 0.0
            for (low, high), n in zip(bands, counts, strict=True)
        },
    }


def _delta(late: float | None, early: float | None) -> float | None:
    return None if late is None or early is None else round(late - early, 2)


def range_shift_summary(
    bands: list[tuple[float, float]],
    year_counts_per_band: list[dict[int, int]],
    early: tuple[int, int],
    late: tuple[int, int],
) -> dict[str, Any]:
    """Compare the latitude profile of records in two periods.

    Each period is normalised to shares of its own total, so the comparison is
    about where records sit, not how many there are.
    """
    early_counts = [_sum_years(c, *early) for c in year_counts_per_band]
    late_counts = [_sum_years(c, *late) for c in year_counts_per_band]
    early_profile = _period_profile(bands, early_counts, *early)
    late_profile = _period_profile(bands, late_counts, *late)

    mean_shift = _delta(late_profile["mean_latitude"], early_profile["mean_latitude"])
    north_shift = _delta(late_profile["northern_edge_p95"], early_profile["northern_edge_p95"])
    south_shift = _delta(late_profile["southern_edge_p05"], early_profile["southern_edge_p05"])

    step = bands[0][1] - bands[0][0] if bands else 0.0
    threshold = max(0.25, step / 4)
    if mean_shift is None:
        direction = "not enough records to compare"
    elif mean_shift >= threshold:
        direction = "northward"
    elif mean_shift <= -threshold:
        direction = "southward"
    else:
        direction = "no clear shift"

    cautions = [EFFORT_CAUTION]
    smallest = min(early_profile["records"], late_profile["records"])
    if smallest < MIN_RECORDS_FOR_CONFIDENCE:
        cautions.insert(
            0,
            f"Small sample: one period has only {smallest} records. Treat the direction as weak.",
        )
    cautions.append(
        f"Latitudes are binned in {step:g}-degree bands, so shifts smaller than "
        f"about {threshold:g} degrees are not resolved."
    )

    return {
        "direction": direction,
        "mean_latitude_shift_degrees": mean_shift,
        "mean_latitude_shift_km": None if mean_shift is None else round(mean_shift * KM_PER_DEGREE_LATITUDE),
        "northern_edge_shift_degrees": north_shift,
        "southern_edge_shift_degrees": south_shift,
        "early": early_profile,
        "late": late_profile,
        "cautions": cautions,
    }


def gap_summary(year_counts: dict[int, int], start_year: int, end_year: int) -> dict[str, Any]:
    """Find the years with no records between the first and last recorded year."""
    present = sorted(y for y, n in year_counts.items() if n > 0 and start_year <= y <= end_year)
    if not present:
        return {
            "records": 0,
            "first_year": None,
            "last_year": None,
            "years_with_records": 0,
            "missing_years": [],
            "longest_gap": None,
            "recent_decade_share": None,
        }
    first, last = present[0], present[-1]
    have = set(present)
    missing = [y for y in range(first, last + 1) if y not in have]

    longest: dict[str, int] | None = None
    run_start: int | None = None
    for year in [*range(first, last + 1), last + 1]:
        if year in missing:
            run_start = year if run_start is None else run_start
        elif run_start is not None:
            length = year - run_start
            if longest is None or length > longest["years"]:
                longest = {"from": run_start, "to": year - 1, "years": length}
            run_start = None

    total = sum(year_counts[y] for y in present)
    recent = sum(year_counts[y] for y in present if y > end_year - 10)
    return {
        "records": total,
        "first_year": first,
        "last_year": last,
        "years_with_records": len(present),
        "missing_years": missing,
        "longest_gap": longest,
        "recent_decade_share": round(recent / total, 4),
    }


def shares(counts: dict[str, int]) -> dict[str, float]:
    total = sum(counts.values())
    if not total:
        return {}
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    return {name: round(n / total, 4) for name, n in ranked}


def int_keys(counts: dict[str, int]) -> dict[int, int]:
    """Convert facet names such as '1999' to integers, dropping anything else."""
    out: dict[int, int] = {}
    for name, n in counts.items():
        try:
            out[int(name)] = n
        except (TypeError, ValueError):
            continue
    return out
