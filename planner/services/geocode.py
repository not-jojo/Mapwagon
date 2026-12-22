"""Turn typed place names into coordinates. Covers the United States and Canada."""

import unicodedata

from django.conf import settings
from django.core.cache import cache

from .http import ServiceError, request_json

BOUNDS = (-170.0, 18.5, -52.0, 72.0)  # west, south, east, north
COUNTRIES = {"US", "CA"}
EMPTY_S = 60 * 10  # finding nothing may be a hiccup of the service, so do not hold on to it
REGIONS = {
    "Alberta": "AB", "British Columbia": "BC", "Manitoba": "MB", "New Brunswick": "NB", "Newfoundland and Labrador": "NL",
    "Northwest Territories": "NT", "Nova Scotia": "NS", "Nunavut": "NU", "Ontario": "ON", "Prince Edward Island": "PE",
    "Quebec": "QC", "Saskatchewan": "SK", "Yukon": "YT", "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
    "California": "CA", "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE", "District of Columbia": "DC",
    "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA",
    "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE",
    "Nevada": "NV", "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY",
    "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX", "Utah": "UT",
    "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY",
}  # fmt: skip


def _plain(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c)).strip()


def in_bounds(lat, lon):
    west, south, east, north = BOUNDS
    return south <= lat <= north and west <= lon <= east


def search(query, limit=6):
    """Suggestions for a partly typed name, best first."""
    query = " ".join(query.split())[:120]
    if len(query) < 2:
        return []
    key = "geo6:" + query.lower().encode("utf-8").hex()[:200]
    found = cache.get(key)
    if found is None:
        found = _photon(query)
        cache.set(key, found, 60 * 60 * 24 * 7 if found else EMPTY_S)
    return found[:limit]


def locate(query):
    """Best single match for a name nobody picked from the suggestions, or None."""
    try:
        found = search(query, 1)
        if found:
            return found[0]
    except ServiceError:
        pass
    data = request_json(
        "GET",
        settings.NOMINATIM_URL,
        params={"q": query[:120], "format": "jsonv2", "limit": 1, "countrycodes": "us,ca", "accept-language": "en"},
        timeout=10,
    )
    if not data:
        return None
    lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
    name = data[0].get("name") or query
    return {"name": name[:80], "detail": "", "lat": lat, "lon": lon} if in_bounds(lat, lon) else None


def _ask_photon(query):
    params = {"q": query, "limit": 12, "lang": "en", "bbox": ",".join(map(str, BOUNDS))}
    return request_json("GET", settings.PHOTON_URL, params=params, timeout=8).get("features", [])


def _photon(query):
    out, seen = [], set()
    typed = _plain(query.split(",")[0])

    def rank(feature):
        info = feature.get("properties", {})
        name = _plain(info.get("name") or "")
        if typed not in (name, f"{name} city"):
            return 2
        return {"city": 0, "town": 0, "state": 1}.get(info.get("osm_value"), 2)

    features = _ask_photon(query)
    if typed.endswith(" city") and not any(rank(feature) == 0 for feature in features):
        # "Quebec City" is mapped as "Québec", so the full name only finds its airport.
        features += [feature for feature in _ask_photon(typed.removesuffix(" city")) if rank(feature) == 0]

    for feature in sorted(features, key=rank):  # stable: keeps the service's own order otherwise
        info = feature.get("properties", {})
        if info.get("countrycode") not in COUNTRIES:
            continue
        lon, lat = feature["geometry"]["coordinates"][:2]
        street = " ".join(filter(None, [info.get("housenumber"), info.get("street")]))
        name = info.get("name") or street
        if not name or not in_bounds(lat, lon):
            continue
        state = info.get("state", "")
        town = info.get("city") or ("" if info.get("osm_value") in ("city", "state") else info.get("county")) or ""
        region = REGIONS.get(state, state)
        parts = [town if town != name else "", state if state != name else "", info.get("country", "")]
        detail = ", ".join(part for part in parts if part)
        if (name, detail) in seen:
            continue
        seen.add((name, detail))
        out.append(
            {"name": name[:80], "region": region[:20], "detail": detail[:120], "lat": round(lat, 5), "lon": round(lon, 5)}
        )
    return out
