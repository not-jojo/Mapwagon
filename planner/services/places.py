"""Find places in our own database along a stretch of road."""

import math

from ..models import Place
from . import catalog
from .geo import M_PER_DEG, block_around, cell_of, cells_around, cells_in

FIELDS = (
    "id", "kind", "category", "name", "brand", "lat", "lon", "address", "city", "region",
    "website", "phone", "score", "summary", "image", "wiki", "photo",
)  # fmt: skip
PHOTO = "photo_spot"
FAMOUS = 0.55  # photo spots from this score up have checked tips, see scripts/build_photo_spots.py
QUICK_M = 5_000  # other photo spots are only worth a stop this close to the road
QUICK_MIN = 45  # photo spots that take longer are offered, but not planned
BRIEF = ("id", "category", "lat", "lon", "score")  # enough to count and compare places


def along(track, kind, radius_m, *, start=0, end=None, categories=None, limit=4000, fields=FIELDS):
    """Places within radius_m of the track, each with `pos` (metres along) and `off` (metres away)."""
    return along_parts(track, kind, radius_m, [(start, end)], categories=categories, limit=limit, fields=fields)[0]


def along_parts(track, kind, radius_m, parts, *, categories=None, limit=4000, fields=FIELDS):
    """`along` for several (start, end) parts of the track with one question to the database."""
    lookups = [_samples_by_cell(track, radius_m, start, end) for start, end in parts]
    query = Place.objects.filter(kind=kind, cell__in=list(set().union(*lookups)))
    if categories is not None:
        query = query.filter(category__in=categories)
    found = [[] for _ in parts]
    for row in query.order_by("-score").values(*fields)[: limit * len(parts)]:
        cell = cell_of(row["lat"], row["lon"])
        for lookup, near in zip(lookups, found):
            if cell in lookup:
                off, pos = _closest(row["lat"], row["lon"], lookup[cell])
                if off <= radius_m:
                    near.append({**row, "pos": round(pos), "off": round(off)})
    return found


def _samples_by_cell(track, radius_m, start, end):
    """For every grid square near the track: lists of the (lat, lon, pos) samples that could be close to it."""
    groups = {}  # neighbouring samples share a square, so they are handled together
    for sample in track.samples(max(500, min(2500, radius_m / 4)), start, end):
        groups.setdefault(block_around(sample[0], sample[1], radius_m), []).append(sample)
    lookup = {}
    for block, samples in groups.items():
        for cell in cells_in(block):
            lookup.setdefault(cell, []).append(samples)
    return lookup


def _closest(lat, lon, groups):
    """Metres to the closest sample and its position, the earliest one if several are as close."""
    k = math.cos(math.radians(lat))
    best, at = math.inf, 0
    for samples in groups:
        for s_lat, s_lon, pos in samples:
            y = lat - s_lat
            x = (lon - s_lon) * k
            d = y * y + x * x
            if d < best or d == best and pos < at:
                best, at = d, pos
    return math.sqrt(best) * M_PER_DEG, at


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


def worth_leaving_for(place):
    """False for a photo spot that is too far off the road for a quick stop."""
    return place["category"] != PHOTO or place["score"] >= FAMOUS or place["off"] <= QUICK_M


def quick(place):
    """False for a photo spot at the end of a long walk."""
    return ((place["photo"] or {}).get("minutes") or 0) <= QUICK_MIN


def sight_value(place, radius_m, seen=None):
    """How much a sight is worth stopping for: fame, minus the detour, minus repetition."""
    value = place["score"] - 0.3 * place["off"] / max(1, radius_m)
    if seen:
        value -= 0.14 * seen.get(place["category"], 0)
        value -= 0.05 * seen.get(catalog.INTEREST_OF.get(place["category"]), 0)
    return value
