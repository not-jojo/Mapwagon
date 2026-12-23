"""Well-known road trips, checked by scripts/build_trips.py before they get here."""

import functools
import json
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "road_trips.json"
COUNTRIES = {"canada": "Canada", "usa": "United States"}
LANDSCAPES = {
    "mountains": "Mountains",
    "coast": "Coast",
    "desert": "Desert and canyons",
    "forest": "Lakes and forest",
    "north": "Far north",
}
FAVOURITES = ("icefields-parkway", "pacific-coast-highway", "cabot-trail", "utah-mighty-5", "blue-ridge-parkway")  # on the homepage
PROVINCES = {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}


@functools.cache
def _load():
    data = json.loads(FILE.read_text(encoding="utf-8"))
    for trip in data["trips"]:
        regions = {stop["region"] for stop in trip["stops"]}
        trip["countries"] = {"canada"} if regions <= PROVINCES else {"canada", "usa"} if regions & PROVINCES else {"usa"}
        trip["nights"] = sum(stop["nights"] for stop in trip["stops"])
        trip["towns"] = [stop["name"] for stop in trip["stops"]]
    return data


def listed(country="", landscape=""):
    """Every trip, or those in one country or kind of landscape. Best read about first."""
    trips = [
        trip
        for trip in _load()["trips"]
        if (country not in COUNTRIES or country in trip["countries"])
        and (landscape not in LANDSCAPES or landscape in trip["landscape"])
    ]
    return sorted(trips, key=lambda trip: -trip["readers"])


def favourites():
    return [trip for trip in map(find, FAVOURITES) if trip]


def find(slug):
    return slug and next((trip for trip in _load()["trips"] if trip["slug"] == slug), None)


def checked():
    return _load()["checked"]
