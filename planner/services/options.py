"""Work out a few different ways to drive the trip and say which suits the filters best."""

import logging
import math
from concurrent.futures import ThreadPoolExecutor, wait

from . import catalog, itinerary, places, routing
from .http import NoRoad, ServiceError

log = logging.getLogger("planner")

WEIGHTS = {  # time, sights, quiet roads
    "quick": (1.0, 0.15, 0.05),
    "balanced": (0.5, 0.4, 0.1),
    "scenic": (0.3, 0.5, 0.2),
}
NOT_A_VIA = {"national_park", "mountain", "park"}  # mapped by their middle, often far from any road
NEAR_ROAD_M = 1500
REACH_M = 50_000


def compare(stops, prefs):
    """Return (options, notes). Options are sorted with the recommended one first."""
    return finish(compare_steps(stops, prefs))


def finish(steps):
    """Run a generator that yields progress to its end and return its result."""
    while True:
        try:
            next(steps)
        except StopIteration as end:
            return end.value


def compare_steps(stops, prefs):
    """Same as `compare`, but yields the share of the work done (0 to 1) along the way."""
    points = [(stop["lat"], stop["lon"]) for stop in stops]
    yield 0.03
    guide = routing.osrm(points)
    yield 0.14
    categories = catalog.sight_categories(prefs["interests"])
    vias = _pick_vias(points, guide, categories, prefs["detour_km"] * 1000) if categories else []
    avoid = set(prefs["avoid"])
    rules = {"tolls": "tolls" not in avoid, "ferries": "ferries" not in avoid}
    keep_off = "highways" in avoid
    pieces_done = []

    def tick():
        pieces_done.append(1)

    yield 0.22

    def fastest(via=()):
        """The quickest road past `via` that keeps to the avoid rules."""
        if keep_off:
            return routing.valhalla(points, guide, vias=via, highways=False, tick=tick, **rules)
        if not via:
            return routing.follow(points, guide, tick=tick, **rules)
        order = sorted([(at, p, True) for at, p in zip(guide.stops, points)] + [(at, (lat, lon), False) for lat, lon, at in via])
        path = routing.osrm([p for _, p, _ in order])
        passed = [(*p, at) for at, (_, p, real) in zip(path.stops, order) if not real]
        path.stops = [at for at, (_, _, real) in zip(path.stops, order) if real]
        return routing.follow(points, path, vias=passed, tick=tick, **rules)

    jobs = {"direct": fastest}
    if vias:
        jobs["sights"] = lambda: fastest([(via["lat"], via["lon"], via["pos"]) for via in vias])
    if not keep_off:
        jobs["backroads"] = lambda: routing.valhalla(points, guide, highways=False, tick=tick, **rules)

    routes, notes = {}, []
    expected = len(jobs) * math.ceil(guide.track.length / routing.PIECE_M)
    with ThreadPoolExecutor(3) as pool:
        waiting = {key: pool.submit(job) for key, job in jobs.items()}
        while wait(waiting.values(), timeout=0.3).not_done:
            yield 0.22 + 0.66 * min(1, len(pieces_done) / expected)
        for key, future in waiting.items():
            try:
                routes[key] = future.result()
            except (ServiceError, NoRoad) as error:
                log.warning("option %s failed: %s", key, error)
    if "direct" not in routes:
        # Never mix engines: their time estimates differ too much to compare.
        routes = {"direct": guide}
        if avoid:
            notes.append("The service that avoids highways, tolls and ferries is not answering, so this route may use them.")
    else:
        for name, flag in (("tolls", "toll"), ("ferries", "ferry")):
            if name in avoid and getattr(routes["direct"], flag):
                notes.append(f"Some {name} could not be avoided on this trip.")

    direct = routes["direct"]
    for key in ("sights", "backroads"):
        other = routes.get(key)
        if other and (
            other.track.duration > direct.track.duration * 2
            or abs(other.track.length - direct.track.length) < direct.track.length * 0.01
        ):
            del routes[key]

    options = []
    for key, route in routes.items():
        yield 0.88 + 0.12 * len(options) / len(routes)
        options.append(_describe(key, route, vias if key == "sights" else [], categories, prefs))
    _rank(options, prefs)
    return options, notes


def _pick_vias(points, guide, categories, reach):
    """Well-known sights worth bending the route for, too far off to visit from the direct road."""
    hours = guide.track.duration / 3600
    wanted = max(1, min(8, round(hours / 3)))
    nearby = places.along(guide.track, "sight", REACH_M, categories=[c for c in categories if c not in NOT_A_VIA])
    margin = min(20_000, guide.track.length * 0.05)
    nearby = [
        p for p in nearby if p["score"] >= 0.55 and p["off"] > max(3000, reach * 0.6) and margin < p["pos"] < guide.track.length - margin
    ]
    nearby.sort(key=lambda p: -places.sight_value(p, REACH_M))
    shortlist = sorted(nearby[:40], key=lambda p: p["pos"])
    if not shortlist:
        return []
    try:
        times, snapped = routing.detours([*points, *((p["lat"], p["lon"]) for p in shortlist)])
    except (ServiceError, NoRoad):
        return []
    size = len(points)
    fixed = [(at, index) for index, at in enumerate(guide.stops)]
    budget = guide.track.duration * 0.25 + 1800
    chosen = []
    ranked = sorted(range(len(shortlist)), key=lambda i: -places.sight_value(shortlist[i], REACH_M))
    for i in ranked:
        place = shortlist[i]
        if len(chosen) >= wanted or snapped[size + i] > NEAR_ROAD_M:
            continue
        order = sorted(fixed + [(shortlist[c]["pos"], size + c) for c in chosen])
        before = [node for node in order if node[0] <= place["pos"]][-1][1]
        after = [node for node in order if node[0] > place["pos"]][0][1]
        legs = times[before][size + i], times[size + i][after], times[before][after]
        if None in legs:
            continue
        extra = legs[0] + legs[1] - legs[2]
        too_close = any(abs(shortlist[c]["pos"] - place["pos"]) < guide.track.length / (wanted * 3) for c in chosen)
        if too_close or extra > min(budget, 5400):
            continue
        budget -= max(0, extra)
        chosen.append(i)
    return [shortlist[i] for i in sorted(chosen, key=lambda c: shortlist[c]["pos"])]


def _describe(key, route, vias, categories, prefs):
    radius = prefs["detour_km"] * 1000
    sights = places.along(route.track, "sight", radius, categories=categories) if categories else []
    good = [p for p in sights if p["score"] >= 0.4 or p["category"] in catalog.INTERESTS["food"][1]]
    days = max(1, round(route.track.duration / 3600 / prefs["hours"]))
    seen, quality = {}, 0.0
    for place in sorted(good, key=lambda p: -places.sight_value(p, radius))[: days * max(1, prefs["pace"]) * 2]:
        quality += max(0, places.sight_value(place, radius, seen))
        seen[place["category"]] = seen.get(place["category"], 0) + 1
    _, gaps = itinerary.fuel_stops(route.track, prefs)
    names = {"direct": "Direct", "sights": "Sightseeing", "backroads": "Back roads"}
    return {
        "key": key,
        "name": names[key],
        "distance_m": round(route.track.length),
        "duration_s": round(route.track.duration),
        "highway": round(route.highway, 2),
        "toll": route.toll,
        "ferry": route.ferry,
        "sights": len(good),
        "gap_m": max((gap["length"] for gap in gaps), default=0),
        "via": [{"id": v["id"], "name": v["name"], "lat": v["lat"], "lon": v["lon"]} for v in vias],
        "quality": quality,
        "route": route.to_json(),
    }


def _rank(options, prefs):
    w_time, w_sights, w_roads = WEIGHTS[prefs["priority"]]
    fastest = min(o["duration_s"] for o in options)
    best = max(o["quality"] for o in options) or 1
    for option in options:
        option["score"] = (
            w_time * fastest / option["duration_s"]
            + w_sights * option.pop("quality") / best
            + w_roads * (1 - option["highway"])
            - (0.5 if option["gap_m"] else 0)  # a stretch the car cannot cover
        )
    options.sort(key=lambda o: -o["score"])
    top = options[0]
    top["recommended"] = True
    top["reason"] = _reason(top, fastest)


def _reason(option, fastest):
    extra = round((option["duration_s"] - fastest) / 60)
    if option["key"] == "sights":
        names = [via["name"] for via in option["via"][:3]]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        return f"Goes past {listed}" + (f" for {_span(extra)} more driving." if extra > 5 else ".")
    if option["key"] == "backroads":
        return f"Swaps highway for quieter roads, {_span(extra)} longer than the quickest way."
    return f"The quickest way, with {option['sights']} sights close to the road." if option["sights"] else "The quickest way."


def _span(minutes):
    hours, rest = divmod(max(0, minutes), 60)
    return " ".join(part for part in (f"{hours} h" if hours else "", f"{rest} min" if rest or not hours else "") if part)
