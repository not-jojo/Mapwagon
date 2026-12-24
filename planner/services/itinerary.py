"""Turn a route into days: where to sleep, where to fill up and what to see.

The result is plain JSON, so a trip can be saved, shown and edited without
asking any outside service again.
"""

import bisect
import datetime
import itertools
import math

from . import catalog, places, routing
from .geo import haversine

STAY_RADIUS_M = 12_000
SAME_NAME_M = 10_000
TOWN_RADIUS_M = 20_000
LATEST_ARRIVAL = 20 * 60 + 30  # automatic plans arrive by 8:30 pm where possible
DETOUR_SPEED = 50_000 / 3600  # metres per second on side roads
ROAD_FACTOR = 1.35  # side roads are longer than a straight line
PHOTO_STOPS = 3  # a day


def build(route, stops, prefs, vias=()):
    track = route.track
    warnings = []
    days = _split_days(track, route.stops, stops, prefs, warnings)
    _add_sights(track, days, prefs, {via["id"] for via in vias})
    _add_fuel(track, days, prefs, warnings)
    date = datetime.date.fromisoformat(prefs["start_date"])
    for number, day in enumerate(days):
        day["n"] = number + 1
        day["date"] = (date + datetime.timedelta(days=number)).isoformat()
        if day["kind"] == "drive":
            _trim(track, day, prefs)
        retime(track, day, prefs)
    return {"days": days, "warnings": warnings}


# --- Days and places to sleep ---------------------------------------------


def _split_days(track, positions, stops, prefs, warnings):
    per_day = prefs["hours"] * 3600
    days = []
    here, name = 0.0, stops[0]["name"]
    passing = []
    for index in range(1, len(stops)):
        stop, pos = stops[index], positions[index]
        last = index == len(stops) - 1
        if not stop["nights"] and not last:
            passing.append({**_visit(stop), "pos": round(pos), "off": 0})
            continue
        # Share the drive evenly instead of leaving a short last day.
        while True:
            left = track.time_at(pos) - track.time_at(here)
            count = max(1, math.ceil(left / per_day - 0.12))
            if count == 1:
                break
            target = track.time_at(here) + left / count
            options, fits = _find_stay(track, target, per_day, here, pos, prefs)
            if options:
                bed = options[0]
                town, end = bed["city"] or bed["name"], bed["pos"]
                if not fits:
                    warnings.append(f"Night {len(days) + 1}: none of your chosen kinds of stay are nearby, so this shows others.")
            else:
                bed, end = None, round(track.pos_at(target))
                town = "the road"
                warnings.append(f"Night {len(days) + 1}: no place to stay found on this stretch. Plan to carry on or camp.")
            days.append(_drive_day(track, name, town, here, end, passing, bed, options[1:]))
            passing = [p for p in passing if p["pos"] > end]
            here, name = end, town
        options = []
        if stop["nights"]:
            options = _stays_near(stop, prefs)
            for option in options:
                option["pos"] = round(pos)
        bed = options[0] if options else None
        days.append(_drive_day(track, name, stop["name"], here, pos, passing, bed, options[1:]))
        if stop["nights"] and not bed:
            warnings.append(f"No places to stay found near {stop['name']}.")
        for _ in range(stop["nights"] - 1):
            days.append(
                {
                    "kind": "stay", "from": stop["name"], "to": stop["name"], "start": round(pos), "end": round(pos),
                    "drive_s": 0, "distance_m": 0, "items": [], "extras": [], "stay": bed, "stay_options": [],
                    "lat": stop["lat"], "lon": stop["lon"],
                }  # fmt: skip
            )
        passing = []
        here, name = pos, stop["name"]
    return days


def _drive_day(track, start_name, end_name, start, end, passing, bed, options):
    return {
        "kind": "drive",
        "from": start_name,
        "to": end_name,
        "start": round(start),
        "end": round(end),
        "drive_s": round(track.time_at(end) - track.time_at(start)),
        "distance_m": round(end - start),
        "items": [p for p in passing if p["pos"] <= end],
        "extras": [],
        "stay": bed,
        "stay_options": options[:4],
    }


def _visit(stop):
    return {
        "id": None, "kind": "stop", "category": "stop", "name": stop["name"], "lat": stop["lat"], "lon": stop["lon"],
        "city": "", "region": stop.get("region", ""), "address": "", "website": "", "phone": "", "summary": "",
        "image": "", "wiki": "", "score": 1, "minutes": 60,
    }  # fmt: skip


def _find_stay(track, target, per_day, here, limit, prefs):
    """Best beds near a moment of the drive. Returns (options, matches the chosen kinds)."""
    for kinds, fits in ((prefs["stay"], True), (list(catalog.STAYS), False)):
        for width in (0.12, 0.3):
            slack = per_day * width
            start = max(here, track.pos_at(target - slack))
            end = min(limit, track.pos_at(target + slack))
            found = places.along(track, "stay", STAY_RADIUS_M, start=start, end=end, categories=kinds, limit=1500)
            if found:
                ranked = _rank_stays(found, lambda p: abs(track.time_at(p["pos"]) - target) / slack)
                best = ranked[0]
                close = [p for p in ranked if haversine(p["lat"], p["lon"], best["lat"], best["lon"]) < 15_000]
                return close[:5], fits
    return [], True


def _stays_near(stop, prefs):
    for kinds in (prefs["stay"], list(catalog.STAYS)):
        found = places.around(stop["lat"], stop["lon"], "stay", TOWN_RADIUS_M, categories=kinds)
        if found:
            return _rank_stays(found, lambda p: p["off"] / TOWN_RADIUS_M)[:5]
    return []


def _rank_stays(found, distance):
    """Prefer sure listings in real towns, close to the road and to the target."""
    crowd = {}
    for place in found:
        key = (round(place["lat"], 1), round(place["lon"], 1))
        crowd[key] = crowd.get(key, 0) + 1

    def value(place):
        beds = crowd[(round(place["lat"], 1), round(place["lon"], 1))]
        town = min(1, math.log1p(beds) / math.log(15))
        return place["score"] + 0.25 * town + 0.05 * bool(place["website"]) - 0.35 * place["off"] / STAY_RADIUS_M - 0.35 * distance(place)

    return sorted(found, key=value, reverse=True)


# --- Sights ---------------------------------------------------------------


def _add_sights(track, days, prefs, must_see):
    categories = catalog.sight_categories(prefs["interests"])
    if not categories:
        return
    radius = prefs["detour_km"] * 1000
    pace = prefs["pace"]
    shots = 0
    if places.PHOTO in categories and pace:  # quick stops, so they come on top of the sights
        shots = PHOTO_STOPS if len(categories) > 1 else max(PHOTO_STOPS, pace)

    def good(place):
        return place["score"] >= 0.3 and places.worth_leaving_for(place)

    nearby = [p for p in places.along(track, "sight", radius, categories=categories) if good(p)]
    used = set()
    before, offered = [], []  # what earlier days have as a stop, and under "More to see"
    seen = {}
    for number, day in enumerate(days):
        if day["kind"] == "stay":
            pool = [
                {**p, "pos": day["end"]}
                for p in places.around(day["lat"], day["lon"], "sight", max(radius, 25_000), categories=categories)
                if good(p) and p["id"] not in used
            ]
        else:
            # Nobody needs a tour of the street they live on.
            begin = day["start"] + (min(15_000, day["distance_m"] * 0.1) if number == 0 else 0)
            pool = [p for p in nearby if begin <= p["pos"] <= day["end"] and p["id"] not in used]
        picked = [p for p in pool if p["id"] in must_see][: max(pace, 1)] if pace else []
        for place in picked:
            _count(seen, place)
        for photos, limit in ((True, shots), (False, pace)):
            gap = day["drive_s"] / (limit + 1) * 0.45 if day["kind"] == "drive" and limit else 0
            group = [p for p in pool if (p["category"] == places.PHOTO) == photos and places.quick(p)]
            chosen = [p for p in picked if (p["category"] == places.PHOTO) == photos]
            while len(chosen) < limit:
                free = [
                    p for p in group
                    if p not in chosen
                    and not any(_same_place(p, q) for q in [*before, *picked])
                    and all(abs(track.time_at(p["pos"]) - track.time_at(q["pos"])) >= gap for q in chosen)
                ]  # fmt: skip
                if not free:
                    break
                fresh = None if photos else seen  # one photo after another is the whole idea
                best = max(free, key=lambda p: places.sight_value(p, radius, fresh))
                if places.sight_value(best, radius, fresh) < 0.05:
                    break
                chosen.append(best)
                picked.append(best)
                _count(seen, best)
        used.update(p["id"] for p in picked)
        rest = []
        for place in sorted((p for p in pool if p["id"] not in used), key=lambda p: -places.sight_value(p, radius)):
            if len(rest) < 8 and not any(_same_place(place, other) for other in [*before, *offered, *picked, *rest]):
                rest.append(place)
        day["items"] += [_as_item(p) for p in picked]
        day["extras"] = [_as_item(p) for p in rest]
        used.update(p["id"] for p in rest)
        before += picked
        offered += rest


def _same_place(a, b):
    """True when a photo spot shows what the other one is: the lake, the bridge or the next viewpoint along."""
    if places.PHOTO not in (a["category"], b["category"]):
        return False
    broad = a["category"] in AREAS or b["category"] in AREAS or a["category"] == b["category"]
    limit = 1_000 if broad else 300
    short, long = sorted((a["name"].casefold(), b["name"].casefold()), key=len)
    if short == long or broad and long.startswith(f"{short} "):
        limit = SAME_NAME_M  # a long lake or a big park has its pin in the middle, far from the viewpoint
    return haversine(a["lat"], a["lon"], b["lat"], b["lon"]) < limit


def _count(seen, place):
    for key in (place["category"], catalog.INTEREST_OF.get(place["category"])):
        seen[key] = seen.get(key, 0) + 1


def _as_item(place):
    return {**place, "minutes": (place["photo"] or {}).get("minutes") or catalog.minutes(place["category"])}


# --- Fuel -----------------------------------------------------------------


FULL = 0.95  # never plan to use more of the range than this
LEGS = {  # comfortable share of the range per leg, and how strongly to avoid going past it
    "gas": (0.9, 15),  # run down to the last tenth, a bit further to save a stop
    "ev": (0.65, 6),  # charging is quick up to about 80%, and nobody arrives on empty
}
FIRST_EV_LEG = 0.85  # leaves home fully charged


def _aside(item):
    """Metres driven to leave the route for a place and come back."""
    return 0 if item["category"] == "mountain" else 2 * item["off"] * ROAD_FACTOR


def _stations(track, kind, tank, fields):
    """A few good stations for every short piece of the route, in driving order."""
    piece, window = tank * 0.05, 400_000
    pieces = {}

    def look(parts, radius):
        for found in places.along_parts(track, kind, radius, parts, limit=3000, fields=fields) if parts else []:
            for place in found:
                pieces.setdefault(int(place["pos"] // piece), {})[place["id"]] = place

    look([(n * window, min(track.length, (n + 1) * window)) for n in range(math.ceil(track.length / window))], 3_000)
    # Look further from the road where nothing is close to it.
    bare, empty = None, []
    for n in range(math.ceil(track.length / piece) + 1):
        if n in pieces or n * piece >= track.length:
            if bare is not None and n - bare >= 2:
                empty.append((bare * piece, min(track.length, n * piece)))
            bare = None
        elif bare is None:
            bare = n
    look(empty, 10_000)
    chosen = {}
    for group in pieces.values():
        group = sorted(group.values(), key=lambda p: p["off"] / 3000 - p["score"] * 0.8)
        ends = min(group, key=lambda p: p["pos"]), max(group, key=lambda p: p["pos"])
        chosen.update((p["id"], p) for p in (*group[:3], *ends))
    return sorted(chosen.values(), key=lambda p: p["pos"])


def fuel_stops(track, prefs, side_trips=(), fields=places.FIELDS):
    """Where to fill up so the car never runs dry. Returns (stations, stretches as long as the range).

    All stops are planned together, so a car fills up early only when the road ahead is
    empty. Gas cars drive until they are nearly empty; electric cars charge little and
    often. `side_trips` are (position, metres) driven off the route, which use range too.
    """
    electric = prefs["vehicle"] == "ev"
    tank = prefs["range_km"] * 1000
    comfortable, strict = LEGS[prefs["vehicle"]]
    side_trips = sorted(side_trips)
    turns = [pos for pos, _ in side_trips]
    extra = [0, *itertools.accumulate(metres for _, metres in side_trips)]

    def driven(pos):
        return pos + extra[bisect.bisect_right(turns, pos)]

    stops = _stations(track, "ev" if electric else "fuel", tank, fields)
    metres = [0.0, *(driven(p["pos"]) for p in stops), driven(track.length)]
    best = [(0.0, 0)]  # for each stop: lowest cost to get there, and the stop before it
    for here in range(1, len(metres)):
        finish = here == len(metres) - 1
        cheapest = None
        for before in range(here - 1, -1, -1):
            share = (metres[here] - metres[before]) / tank
            limit = FIRST_EV_LEG if electric and not before else comfortable
            if share > FULL:
                cost = 100 + 10 * share
            else:
                cost = strict * max(0, share - limit) + (0 if finish else 0.5 * max(0, limit - share))
            cost += best[before][0]
            if cheapest is None or cost < cheapest[0]:
                cheapest = cost, before
            if share > FULL:
                break  # anything further back is a longer gap still
        place = None if finish else stops[here - 1]
        best.append((cheapest[0] + (1 + place["off"] / 12_000 - place["score"] * 0.2 if place else 0), cheapest[1]))

    chosen, gaps, here = [], [], len(metres) - 1
    while here:
        before = best[here][1]
        if metres[here] - metres[before] > tank * FULL:
            gaps.append({"start": stops[before - 1]["pos"] if before else 0, "length": round(metres[here] - metres[before])})
        if here < len(metres) - 1:
            chosen.append(stops[here - 1])
        here = before
    return chosen[::-1], gaps[::-1]


def _side_trips(days):
    return [(item["pos"], _aside(item)) for day in days for item in day["items"] if item["kind"] == "sight"]


def _add_fuel(track, days, prefs, warnings):
    stations, gaps = fuel_stops(track, prefs, _side_trips(days))
    drives = [day for day in days if day["kind"] == "drive"]
    for station in stations:
        day = next((d for d in drives if d["start"] <= station["pos"] <= d["end"]), drives[-1])
        day["items"].append(_as_item(station))
    for gap in gaps:
        day = next((d for d in drives if d["end"] >= gap["start"]), drives[-1])
        warnings.append(_too_far(days.index(day) + 1, gap["length"], prefs, "Choose another route or find one before you go."))


def _too_far(day_number, metres, prefs, advice):
    """A warning whose distances are filled in when shown, in the units of the reader."""
    word = "fast charger" if prefs["vehicle"] == "ev" else "gas station"
    return {
        "text": f"Day {day_number}: {{}} without a {word} that we know of, and your range is {{}}. {advice}",
        "metres": [metres, prefs["range_km"] * 1000],
    }


def _longest_stretch(track, plan):
    """The most metres driven between two fill-ups, side trips included, and the day it ends."""
    worst, driven, last, number = 0, 0.0, 0.0, 1
    for day in plan["days"]:
        for item in [*sorted(day["items"], key=lambda item: item["pos"]), None]:
            pos = item["pos"] if item else day["end"]
            driven, last = driven + max(0, pos - last), max(last, pos)
            if item and item["kind"] == "sight":
                driven += _aside(item)
            if driven > worst:
                worst, number = driven, day["n"]
            if item and item["kind"] in ("fuel", "ev"):
                driven = 0
    return round(worst), number


# --- Clock ----------------------------------------------------------------


def clock(minutes):
    hours, rest = divmod(int(minutes) % 1440, 60)
    return f"{hours:02d}:{rest:02d}"


def _start_minutes(prefs):
    hours, minutes = prefs["depart"].split(":")
    return int(hours) * 60 + int(minutes)


def retime(track, day, prefs):
    """Recalculate arrival times after anything in the day changes. Returns the final minute."""
    now = _start_minutes(prefs)
    day["leave_at"] = clock(now)
    if day["kind"] == "stay":
        now = max(now, 10 * 60)
        for item in day["items"]:
            now += 10 + item["off"] * ROAD_FACTOR / DETOUR_SPEED / 60
            item["arrive"], now = clock(now), now + item["minutes"]
        day["arrive_at"], day["late"] = clock(now), now > 22 * 60
        return now
    day["items"].sort(key=lambda item: item["pos"])
    here = track.time_at(day["start"])
    for item in day["items"]:
        there = track.time_at(min(max(item["pos"], day["start"]), day["end"]))
        aside = 0 if item["category"] == "mountain" else item["off"] * ROAD_FACTOR / DETOUR_SPEED / 60
        now += max(0, there - here) / 60 + aside
        item["arrive"] = clock(now)
        now += item["minutes"] + aside
        here = max(here, there)
    now += max(0, track.time_at(day["end"]) - here) / 60
    day["drive_s"] = round(track.time_at(day["end"]) - track.time_at(day["start"]))
    day["distance_m"] = round(day["end"] - day["start"])
    day["arrive_at"], day["late"] = clock(now), now > 22 * 60
    return now


def _trim(track, day, prefs):
    """Drop the weakest sights until the day ends at a reasonable hour."""
    while retime(track, day, prefs) > LATEST_ARRIVAL:
        sights = [item for item in day["items"] if item["kind"] == "sight"]
        if not sights:
            return
        weakest = min(sights, key=lambda item: item["score"] - item["minutes"] / 400)
        day["items"].remove(weakest)
        day["extras"].insert(0, weakest)


# --- Road access ----------------------------------------------------------

AREAS = {"national_park", "park", "canyon", "natural_wonder", "mountain", "lake", "beach"}  # mapped by their middle
NEAR_ROAD_M = 60
FAR_FROM_ROAD_M = 3_000


def add_road_access(track, plan, prefs):
    """Note where a car can get to for every place that is not beside a road.

    Lakes are mapped in the water and parks in the woods, and no map app gives directions
    to those. `road` is the point to drive to and `road_off` how far it is from the place.
    Sights that no road leads to are taken out of the plan. A photo spot that is closed to
    cars has its own `park`, where the shuttle or the path starts, so it is not looked up.
    """
    spots = {}
    for day in plan["days"]:
        for place in [*day["items"], *day["extras"], day["stay"], *day["stay_options"]]:
            if place and place["category"] != "mountain" and not _parking(place):  # mountains are seen from the route
                spots.setdefault((place["lat"], place["lon"]), []).append(place)
    if spots:
        for same, access in zip(spots.values(), routing.road_access(track.point_at(0), list(spots))):
            for place in same:
                if access is None:
                    place["road"] = None
                elif access[2] > NEAR_ROAD_M:
                    place["road"], place["road_off"] = list(access[:2]), access[2]
    plan["roads_known"] = True
    for day in plan["days"]:
        lost = [item for item in day["items"] if item["kind"] == "sight" and item.get("road", True) is None]
        day["extras"] = [item for item in day["extras"] if item.get("road", True) is not None]
        if lost:
            day["items"] = [item for item in day["items"] if item not in lost]
            retime(track, day, prefs)


def _parking(place):
    return (place.get("photo") or {}).get("park")


def drive_to(track, plan, place):
    """The (lat, lon) to give a map app for this place."""
    if _parking(place):
        return tuple(_parking(place))
    area = place["category"] in AREAS
    beside = track.point_at(place["pos"]) if "pos" in place else (place["lat"], place["lon"])
    if place["category"] == "mountain" or area and place.get("road_off", 0) > FAR_FROM_ROAD_M:
        return beside
    if not plan.get("roads_known"):  # saved before road access was looked up
        return beside if area else (place["lat"], place["lon"])
    return tuple(place.get("road") or (place["lat"], place["lon"]))


# --- Edits ----------------------------------------------------------------


def edit(track, plan, prefs, action, day_number, place_id):
    """Apply one change from the trip page. Raises ValueError if it no longer makes sense."""
    try:
        day = plan["days"][day_number - 1]
    except IndexError:
        raise ValueError("That day is not part of this trip.") from None
    if day_number < 1:
        raise ValueError("That day is not part of this trip.")
    before, _ = _longest_stretch(track, plan)
    if action == "remove":
        item = _take(day["items"], place_id)
        if item["kind"] == "sight":
            day["extras"].insert(0, item)
    elif action == "add":
        day["items"].append(_take(day["extras"], place_id))
    elif action == "stay":
        chosen = _take(day["stay_options"], place_id)
        old, day["stay"] = day["stay"], chosen
        if old:
            day["stay_options"].insert(0, old)
        for later in plan["days"][day_number:]:
            if later["kind"] != "stay":
                if later["start"] == day["end"]:
                    later["start"] = chosen["pos"]
                    retime(track, later, prefs)
                break
            later["stay"] = chosen
        if day["kind"] == "drive":
            day["end"] = chosen["pos"]
    else:
        raise ValueError("Unknown change.")
    retime(track, day, prefs)
    after, number = _longest_stretch(track, plan)
    if after <= prefs["range_km"] * 1000:
        plan.pop("fuel_note", None)
    elif after > before:
        plan["fuel_note"] = _too_far(number, after, prefs, "Your last change made this longer.")
    return plan


def _take(items, place_id):
    for index, item in enumerate(items):
        if item["id"] is not None and item["id"] == place_id:
            return items.pop(index)
    raise ValueError("That place is not on this day any more.")
