"""Turn a route into days: where to sleep, where to fill up and what to see.

The result is plain JSON, so a trip can be saved, shown and edited without
asking any outside service again.
"""

import datetime
import math

from . import catalog, places
from .geo import haversine

STAY_RADIUS_M = 12_000
TOWN_RADIUS_M = 20_000
LATEST_ARRIVAL = 20 * 60 + 30  # automatic plans arrive by 8:30 pm where possible
DETOUR_SPEED = 50_000 / 3600  # metres per second on side roads
ROAD_FACTOR = 1.35  # side roads are longer than a straight line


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
    nearby = [p for p in places.along(track, "sight", radius, categories=categories) if p["score"] >= 0.3]
    used = set()
    seen = {}
    for number, day in enumerate(days):
        if day["kind"] == "stay":
            pool = [
                {**p, "pos": day["end"]}
                for p in places.around(day["lat"], day["lon"], "sight", max(radius, 25_000), categories=categories)
                if p["score"] >= 0.3 and p["id"] not in used
            ]
        else:
            # Nobody needs a tour of the street they live on.
            begin = day["start"] + (min(15_000, day["distance_m"] * 0.1) if number == 0 else 0)
            pool = [p for p in nearby if begin <= p["pos"] <= day["end"] and p["id"] not in used]
        gap = day["drive_s"] / (prefs["pace"] + 1) * 0.45 if day["kind"] == "drive" and prefs["pace"] else 0
        picked = [p for p in pool if p["id"] in must_see][: max(prefs["pace"], 1)] if prefs["pace"] else []
        for place in picked:
            _count(seen, place)
        while len(picked) < prefs["pace"]:
            free = [
                p for p in pool
                if p not in picked
                and all(abs(track.time_at(p["pos"]) - track.time_at(q["pos"])) >= gap for q in picked)
            ]  # fmt: skip
            if not free:
                break
            best = max(free, key=lambda p: places.sight_value(p, radius, seen))
            if places.sight_value(best, radius, seen) < 0.05:
                break
            picked.append(best)
            _count(seen, best)
        used.update(p["id"] for p in picked)
        rest = sorted((p for p in pool if p["id"] not in used), key=lambda p: -places.sight_value(p, radius))
        day["items"] += [_as_item(p) for p in picked]
        day["extras"] = [_as_item(p) for p in rest[:8]]
        used.update(p["id"] for p in day["extras"])


def _count(seen, place):
    for key in (place["category"], catalog.INTEREST_OF.get(place["category"])):
        seen[key] = seen.get(key, 0) + 1


def _as_item(place):
    return {**place, "minutes": catalog.minutes(place["category"])}


# --- Fuel -----------------------------------------------------------------


def fuel_stops(track, prefs):
    """Where to fill up so the car never runs dry. Returns (stations, gaps longer than the range)."""
    kind = "ev" if prefs["vehicle"] == "ev" else "fuel"
    tank = prefs["range_km"] * 1000
    stations, gaps, last = [], [], 0.0

    def best(low, high, aim):
        start, end = last + tank * low, min(track.length, last + tank * high)
        if start >= end:
            return None
        for radius in (3_000, 10_000):
            found = places.along(track, kind, radius, start=start, end=end, limit=800)
            found = [p for p in found if p["pos"] > last + tank * 0.02]
            if found:
                target = last + tank * aim
                return min(found, key=lambda p: p["off"] / 3000 + abs(p["pos"] - target) / (tank * 0.3) - p["score"] * 0.8)
        return None

    while track.length - last > tank * 0.85:
        # Usually near three quarters used; earlier when the road ahead is empty.
        station = best(0.55, 0.85, 0.75) or best(0.25, 0.92, 0.75) or best(0.03, 0.25, 0.25)
        if not station:
            if track.length - last <= tank * 0.95:
                break
            station = best(0.92, 3, 0.92)
            reached = station["pos"] if station else min(track.length, last + tank * 3)
            gaps.append({"start": last, "length": round(reached - last)})
            if not station:
                last = reached
                continue
        stations.append(station)
        last = station["pos"]
    return stations, gaps


def _add_fuel(track, days, prefs, warnings):
    stations, gaps = fuel_stops(track, prefs)
    drives = [day for day in days if day["kind"] == "drive"]
    for station in stations:
        day = next((d for d in drives if d["start"] <= station["pos"] <= d["end"]), drives[-1])
        day["items"].append(_as_item(station))
    word = "fast charger" if prefs["vehicle"] == "ev" else "gas station"
    for gap in gaps:
        day = next((d for d in drives if d["end"] >= gap["start"]), drives[-1])
        miles = prefs["units"] == "mi"
        length = f"{gap['length'] / (1609.344 if miles else 1000):,.0f} {'mi' if miles else 'km'}"
        warnings.append(
            f"Day {days.index(day) + 1}: {length} without a {word} that we know of, which is more than your range. "
            "Choose another route or find one before you go."
        )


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


# --- Edits ----------------------------------------------------------------


def edit(track, plan, prefs, action, day_number, place_id):
    """Apply one change from the trip page. Raises ValueError if it no longer makes sense."""
    try:
        day = plan["days"][day_number - 1]
    except IndexError:
        raise ValueError("That day is not part of this trip.") from None
    if day_number < 1:
        raise ValueError("That day is not part of this trip.")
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
    return plan


def _take(items, place_id):
    for index, item in enumerate(items):
        if item["id"] is not None and item["id"] == place_id:
            return items.pop(index)
    raise ValueError("That place is not on this day any more.")
