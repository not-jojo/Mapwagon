"""Find places in our own database along a stretch of road."""

import math

from ..models import Place
from . import catalog
from .geo import M_PER_DEG, cell_of, cells_around

FIELDS = (
    "id", "kind", "category", "name", "brand", "lat", "lon", "address", "city", "region",
    "website", "phone", "score", "summary", "image", "wiki",
)  # fmt: skip


def along(track, kind, radius_m, *, start=0, end=None, categories=None, limit=4000):
    """Places within radius_m of the track, each with `pos` (metres along) and `off` (metres away)."""
    step = max(500, min(2500, radius_m / 4))
    lookup = {}
    for sample in track.samples(step, start, end):
        for cell in cells_around(sample[0], sample[1], radius_m):
            lookup.setdefault(cell, []).append(sample)
    query = Place.objects.filter(kind=kind, cell__in=list(lookup))
    if categories is not None:
        query = query.filter(category__in=categories)
    found = []
    for row in query.order_by("-score").values(*FIELDS)[:limit]:
        k = math.cos(math.radians(row["lat"]))
        off, pos = min(
            (((row["lat"] - lat) ** 2 + ((row["lon"] - lon) * k) ** 2), pos)
            for lat, lon, pos in lookup[cell_of(row["lat"], row["lon"])]
        )
        off = math.sqrt(off) * M_PER_DEG
        if off <= radius_m:
            row["pos"], row["off"] = round(pos), round(off)
            found.append(row)
    return found


def around(lat, lon, kind, radius_m, *, categories=None, limit=400):
    """Places within radius_m of one point."""
    query = Place.objects.filter(kind=kind, cell__in=cells_around(lat, lon, radius_m))
    if categories is not None:
        query = query.filter(category__in=categories)
    k = math.cos(math.radians(lat))
    found = []
    for row in query.order_by("-score").values(*FIELDS)[:limit]:
        row["off"] = round(math.hypot(row["lat"] - lat, (row["lon"] - lon) * k) * M_PER_DEG)
        if row["off"] <= radius_m:
            found.append(row)
    return found


def sight_value(place, radius_m, seen=None):
    """How much a sight is worth stopping for: fame, minus the detour, minus repetition."""
    value = place["score"] - 0.3 * place["off"] / max(1, radius_m)
    if seen:
        value -= 0.14 * seen.get(place["category"], 0)
        value -= 0.05 * seen.get(catalog.INTEREST_OF.get(place["category"]), 0)
    return value
