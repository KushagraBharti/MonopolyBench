"""Intervals for a seat- or game-weighted mean with independent seed blocks."""
from collections import defaultdict
from collections.abc import Iterable
from math import fsum, log, sqrt
from statistics import mean, median
from typing import Any

METRICS_VERSION = "seed_blocks_v2"


def seed_stats(observations: Iterable[tuple[Any, float | None]], *, binary: bool = False) -> dict[str, Any]:
    """Keep the point estimate's original weights. Never infer independent seats."""
    blocks: dict[int, list[float]] = defaultdict(list)
    values: list[float] = []
    missing_values = missing_seeds = 0
    for seed, value in observations:
        if value is None:
            missing_values += 1
            continue
        values.append(value)
        if type(seed) is int:
            blocks[seed].append(value)
        else:
            missing_seeds += 1

    n = len(values)
    g = len(blocks)
    weight_sum = sum(len(block) ** 2 for block in blocks.values())
    effective = n * n / weight_sum if g and not missing_seeds else None
    avg = mean(values) if values else None
    interval = None
    if not missing_values and avg is not None and effective is not None and g >= 2:
        if binary:
            # A seed contributes anywhere from zero to its fraction of all seats.
            margin = sqrt(log(40) / (2 * effective))
            interval = {"lower": max(0.0, avg - margin), "upper": min(1.0, avg + margin), "margin": margin}
        elif effective >= 50:
            # Intercept-only CR1 variance, normal approximation for large samples.
            residual_ss = fsum(fsum(x - avg for x in block) ** 2 for block in blocks.values())
            if residual_ss > 0:
                margin = 1.96 * sqrt(g / (g - 1) * residual_ss) / n
                interval = {"lower": avg - margin, "upper": avg + margin, "margin": margin}
    return {
        "count": n, "missing_count": missing_values, "missing_seed_count": missing_seeds,
        "seed_count": g, "effective_seed_count": effective, "mean": avg,
        "median": median(values) if values else None, "min": min(values, default=None),
        "max": max(values, default=None), "ci95": interval,
        "interval_method": "weighted_seed_hoeffding" if binary else "seed_cr1_normal_min_50_effective",
    }
