"""Work out a few different ways to drive the trip and say which suits the filters best."""

import logging
import math
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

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
PATIENCE_S = 150  # then go with the routes that are ready, long before the host stops the request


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
    guide = routing.guide_for(points)
    yield 0.14
    categories = catalog.sight_categories(prefs["interests"])
    vias = _pick_vias(points, guide, categories, prefs["detour_km"] * 1000) if categories else []
    avoid = set(prefs["avoid"])
    rules = {"tolls": "tolls" not in avoid, "ferries": "ferries" not in avoid}
    keep_off = "highways" in avoid
    pieces_done = []
    stopped = threading.Event()
    give_up = time.monotonic() + PATIENCE_S

    def check():
        if stopped.is_set() or time.monotonic() > give_up:
            raise ServiceError("Comparing roads took too long.")

    watch = {"tick": lambda: pieces_done.append(1), "check": check}
    yield 0.22

    def fastest(via=()):
        """The quickest road past `via` that keeps to the avoid rules."""
        if keep_off:
            return routing.valhalla(points, guide, vias=via, highways=False, **watch, **rules)
        if not via:
            return routing.follow(points, guide, **watch, **rules)
        order = sorted([(at, p, True) for at, p in zip(guide.stops, points)] + [(at, (lat, lon), False) for lat, lon, at in via])
        path = routing.osrm([p for _, p, _ in order])
        passed = [(*p, at) for at, (_, p, real) in zip(path.stops, order) if not real]
        path.stops = [at for at, (_, _, real) in zip(path.stops, order) if real]
        return routing.follow(points, path, vias=passed, **watch, **rules)

    jobs = {"direct": fastest}
    keys = {"direct": routing.key_for("fastest", points, [], keep_off, rules)}
    if vias:
        past = [(via["lat"], via["lon"], via["pos"]) for via in vias]
        jobs["sights"] = lambda: fastest(past)
        keys["sights"] = routing.key_for("fastest", points, past, keep_off, rules)
    if not keep_off:
        jobs["backroads"] = lambda: routing.valhalla(points, guide, highways=False, **watch, **rules)
        keys["backroads"] = routing.key_for("backroads", points, rules)

    routes, notes, options = routing.saved(keys), [], {}

    def describe_next():
        """Describe one route that is ready. They are judged against the direct one, so that goes first."""
        direct = routes.get("direct")
        for key in jobs if direct else ():
            if key in routes and key not in options:
                if key != "direct" and _not_worth_showing(routes[key], direct):
                    del routes[key]
                    continue
                options[key] = _describe(key, routes[key], vias if key == "sights" else [], categories, prefs)
                return True
        return False

    missing = [key for key in jobs if key not in routes]
    expected = max(1, len(missing) * math.ceil(guide.track.length / routing.PIECE_M))
    with ThreadPoolExecutor(3) as pool:
        try:
            waiting = {pool.submit(jobs[key]): key for key in missing}
            while waiting:
                # The map services are slow, so use the time to describe what is there.
                busy = describe_next()
                for future in wait(waiting, timeout=0 if busy else 0.3, return_when=FIRST_COMPLETED).done:
                    key = waiting.pop(future)
                    try:
                        routes[key] = future.result()
                        routing.save(keys[key], routes[key])
                    except (ServiceError, NoRoad) as error:
                        log.warning("option %s failed: %s", key, error)
                yield 0.22 + 0.66 * min(1, len(pieces_done) / expected)
        finally:
            stopped.set()  # also when the visitor cancels, so that nobody else has to wait for this trip
    if "direct" not in routes:
        # Never mix engines: their time estimates differ too much to compare.
        routes = {"direct": guide}
        if avoid:
            notes.append("The service that avoids highways, tolls and ferries is not answering, so this route may use them.")
    else:
        for name, flag in (("tolls", "toll"), ("ferries", "ferry")):
            if name in avoid and getattr(routes["direct"], flag):
                notes.append(f"Some {name} could not be avoided on this trip.")

    yield 0.88
    while describe_next():
        yield 0.88 + 0.12 * len(options) / len(jobs)
    options = [options[key] for key in jobs if key in options]
    _rank(options, prefs)
    return options, notes


def _not_worth_showing(route, direct):
    """More than twice as long as the direct way, or practically the same road."""
    return (
        route.track.duration > direct.track.duration * 2
        or abs(route.track.length - direct.track.length) < direct.track.length * 0.01
    )


def _pick_vias(points, guide, categories, reach):
    """Well-known sights worth bending the route for, too far off to visit from the direct road."""
    hours = guide.track.duration / 3600
    wanted = max(1, min(8, round(hours / 3)))
    nearby = places.along(
        guide.track, "sight", REACH_M, categories=[c for c in categories if c not in NOT_A_VIA], fields=(*places.BRIEF, "name", "photo")
    )
    margin = min(20_000, guide.track.length * 0.05)
    nearby = [
        p for p in nearby
        if p["score"] >= 0.55 and p["off"] > max(3000, reach * 0.6) and margin < p["pos"] < guide.track.length - margin
        and places.quick(p) and not (p["photo"] or {}).get("park")  # closed to cars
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
    sights = places.along(route.track, "sight", radius, categories=categories, fields=places.BRIEF) if categories else []
    good = [
        p for p in sights
        if (p["score"] >= 0.4 or p["category"] in (*catalog.INTERESTS["food"][1], places.PHOTO)) and places.worth_leaving_for(p)
    ]  # fmt: skip
    photos = sum(p["category"] == places.PHOTO for p in good)
    days = max(1, round(route.track.duration / 3600 / prefs["hours"]))
    seen, quality = {}, 0.0
    for place in sorted(good, key=lambda p: -places.sight_value(p, radius))[: days * max(1, prefs["pace"]) * 2]:
        quality += max(0, places.sight_value(place, radius, seen))
        seen[place["category"]] = seen.get(place["category"], 0) + 1
    _, gaps = itinerary.fuel_stops(route.track, prefs, fields=places.BRIEF)
    names = {"direct": "Direct", "sights": "Sightseeing", "backroads": "Back roads"}
    return {
        "key": key,
        "name": names[key],
        "distance_m": round(route.track.length),
        "duration_s": round(route.track.duration),
        "highway": round(route.highway, 2),
        "toll": route.toll,
        "ferry": route.ferry,
        "sights": len(good) - photos,
        "photos": photos,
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
