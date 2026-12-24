"""A photo of where a trip ends: the town itself, or else the best known sight around it."""

import re
from urllib.parse import quote, unquote

from django.conf import settings
from django.core.cache import cache

from . import geocode, places
from .geo import haversine
from .http import ServiceError, request_json

SAME_PLACE_M = 50_000  # towns share names, and big parks have their pin far from where people arrive
NEARBY_M = 15_000
KEEP_S = 60 * 60 * 24 * 30
RETRY_S = 60 * 10  # after Wikipedia did not answer
ON_COMMONS = re.compile(r"/wikipedia/commons/(?:thumb/)?[0-9a-f]/[0-9a-f]{2}/([^/?]+)")
PHOTO_FILE = re.compile(r"\.(jpe?g|tiff?|webp)$", re.I)
NOT_A_VIEW = re.compile(
    r"(?<![a-z])(maps?|flag|logo|seal of|coat of arms|locator|montage|collage"
    r"|municipal (building|office)s?|town office|post office|border crossing|welcome sign)(?![a-z])", re.I)  # fmt: skip
REGION_NAMES = {short: name for name, short in geocode.REGIONS.items()}


def destination(stops):
    """The last stop. A round trip ends at home, so there it is the stop furthest from home."""
    first, last = stops[0], stops[-1]

    def from_home(stop):
        return haversine(first["lat"], first["lon"], stop["lat"], stop["lon"])

    return max(stops, key=from_home) if from_home(last) < 1000 else last


def find(stop):
    """{"image": file name on Wikimedia Commons, "of": what it shows}, or {} when there is nothing to show."""
    spot = f"{stop['lat']:.3f}|{stop['lon']:.3f}|{stop.get('region', '')}|{stop['name']}"
    key = "cover1:" + spot.encode().hex()[:220]
    found = cache.get(key)
    if found is None:
        keep = KEEP_S
        try:
            found = _town(stop)
        except ServiceError:
            found, keep = None, RETRY_S
        found = found or _sight(stop) or {}
        cache.set(key, found, keep)
    return found


def _town(stop):
    """The photo at the top of the Wikipedia article about this place."""
    name, region = stop["name"], stop.get("region", "")
    full = REGION_NAMES.get(region, region)
    # "Québec" alone is the province, so the last resort is "Québec City".
    for title in dict.fromkeys([f"{name}, {full}" if full else name, name, f"{name} City"]):
        address = settings.WIKIPEDIA_URL + quote(title.replace(" ", "_"), safe="")
        page = request_json("GET", address, timeout=4, missing_ok=True) or {}
        where, picture = page.get("coordinates"), page.get("originalimage") or {}
        if not where or haversine(stop["lat"], stop["lon"], where["lat"], where["lon"]) > SAME_PLACE_M:
            continue
        file = ON_COMMONS.search(picture.get("source", ""))
        file = file and unquote(file[1]).replace("_", " ")
        wide = picture.get("width", 0) > picture.get("height", 0)
        return {"image": file, "of": page["title"]} if file and wide and _is_view(file) else None
    return None


def _sight(stop):
    """The best known sight nearby that we have a picture of."""

    def value(place):
        return place["score"] + 0.2 * (place["category"] == places.PHOTO) - 0.3 * place["off"] / NEARBY_M

    near = [p for p in places.around(stop["lat"], stop["lon"], "sight", NEARBY_M) if p["image"] and _is_view(p["image"])]
    best = max(near, key=value, default=None)
    return best and {"image": best["image"], "of": best["name"]}


def _is_view(file):
    return bool(PHOTO_FILE.search(file)) and not NOT_A_VIEW.search(file)
