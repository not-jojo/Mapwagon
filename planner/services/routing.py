"""Road routes from two free engines.

OSRM is quick, has no distance limit and reliably finds the fastest road, but its
public server does not say what the road is like. Valhalla reports highways, tolls
and ferries and can avoid them, but only accepts about 1,500 km per request and now
and then misses the obvious road. So OSRM picks the way, Valhalla is asked to follow
it, and Valhalla only finds its own way when something has to be avoided.
"""

import hashlib
import json
import logging
import threading
import time

from django.conf import settings
from django.core.cache import cache

from .geo import Track, decode, encode, simplify
from .http import NoRoad, ServiceError, request_json

log = logging.getLogger("planner")

NO_ROAD = "No drivable road connects these places. Check for islands and towns without road access."
STOP, VIA, MARK = "stop", "via", "mark"  # asked for, worth passing, only there to hold the line
PIECE_M = 950_000
PIECE_STOPS = 10  # the public Valhalla server refuses more places per request
ACCESS_BATCH = 90  # the public server takes 100 places per question
FOLLOW_M = 120_000
VALHALLA_GAP_S = 1.0  # the public server allows one request per second
VALHALLA_TRIES = 3
KEEP_S = 60 * 60 * 24  # the engines know nothing about traffic, so a route stays right for a day
_turn = threading.Lock()
_next_turn = 0.0


def _wait_for_turn():
    global _next_turn
    with _turn:
        now = time.monotonic()
        start = max(now, _next_turn)
        _next_turn = start + VALHALLA_GAP_S
    time.sleep(start - now)


def _slow_down():
    """The server said it is busy, so nobody asks again for a while."""
    global _next_turn
    with _turn:
        _next_turn = max(_next_turn, time.monotonic() + 2 * VALHALLA_GAP_S)


class Route:
    """A track plus where each requested stop sits on it and what the road is like."""

    def __init__(self, track, stops, highway=0.0, toll=False, ferry=False, engine="osrm"):
        self.track = track
        self.stops = stops  # position in metres of every requested point, in order
        self.highway = highway  # share of the distance on motorways, 0 to 1
        self.toll = toll
        self.ferry = ferry
        self.engine = engine

    def to_json(self):
        return {
            **self.track.to_json(),
            "stops": [round(s) for s in self.stops],
            "highway": round(self.highway, 3),
            "toll": self.toll,
            "ferry": self.ferry,
            "engine": self.engine,
        }

    @classmethod
    def from_json(cls, data):
        return cls(
            Track.from_json(data), data["stops"], data["highway"], data["toll"], data["ferry"], data.get("engine", "osrm")
        )

    def pack(self):
        """Small and exact, unlike `to_json`, so a saved route gives the same trip as a new one."""
        track = self.track
        return encode(track.points, 6), track.marks, self.stops, self.highway, self.toll, self.ferry, self.engine

    @classmethod
    def unpack(cls, data):
        line, marks, *rest = data
        return cls(Track(decode(line, 6), marks), *rest)


# --- Answers from the last day, shared by every instance -------------------
# Only use these from the thread that handles the request: other threads would
# open database connections that nobody closes.


def key_for(*facts):
    # Raise the number when routes are worked out differently, so old ones are not used any more.
    return "road1:" + hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[:40]


def saved(keys):
    """The routes that are known already, by name. `keys` maps names to keys."""
    found = cache.get_many(keys.values())
    return {name: Route.unpack(found[key]) for name, key in keys.items() if key in found}


def save(key, route):
    cache.set(key, route.pack(), KEEP_S)


def guide_for(points):
    """The quickest road through all points, from OSRM."""
    key = key_for("guide", points)
    route = saved({"guide": key}).get("guide")
    if not route:
        route = osrm(points)
        save(key, route)
    return route


def _osrm_get(service, points, params):
    path = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in points)
    error = None
    for base in settings.OSRM_URLS:
        try:
            data = request_json("GET", f"{base}/{service}/v1/driving/{path}", params=params, timeout=25)
            if data.get("code") == "Ok":
                return data
            error = ServiceError("A map service could not complete the request.", data)
        except ServiceError as failure:
            error = failure
        if error.data.get("code") in ("NoRoute", "NoSegment", "NoTrips"):
            raise NoRoad(NO_ROAD)
    raise error


def osrm(points):
    data = _osrm_get("route", points, {"overview": "full", "geometries": "polyline", "steps": "true"})
    route = data["routes"][0]
    marks, stops = [[0.0, 0.0]], [0.0]
    metres = seconds = highway = 0.0
    toll = ferry = False
    for leg in route["legs"]:
        for step in leg["steps"]:
            metres += step["distance"]
            seconds += step["duration"]
            if step["distance"] > 0:
                marks.append([metres, seconds])
            crossings = step.get("intersections", [])
            classes = [c for crossing in crossings for c in crossing.get("classes", [])]
            if crossings and classes.count("motorway") * 2 >= len(crossings):
                highway += step["distance"]
            toll = toll or "toll" in classes
            ferry = ferry or step.get("mode") == "ferry"
        stops.append(metres)
    line = simplify(decode(route["geometry"]), _tolerance(metres))
    return Route(Track(line, marks), stops, highway / max(1, metres), toll, ferry, "osrm")


def best_order(points):
    """Shortest order to visit the middle points, keeping the first and last in place."""
    if len(points) < 4:
        return list(range(len(points)))
    data = _osrm_get(
        "trip", points, {"source": "first", "destination": "last", "roundtrip": "false", "overview": "false"}
    )
    place = [stop["waypoint_index"] for stop in data["waypoints"]]
    return sorted(range(len(points)), key=place.__getitem__)


def detours(points):
    """Driving seconds between every pair of points, and how far each one is from a road."""
    key = key_for("detours", points)
    found = cache.get(key)
    if found is None:
        data = _osrm_get("table", points, {"annotations": "duration"})
        found = data["durations"], [source["distance"] for source in data["sources"]]
        cache.set(key, found, KEEP_S)
    return found


def road_access(near, spots):
    """The closest point on a road that a car can reach, for each (lat, lon) in spots.

    `near` is a place on the trip to drive from. Returns (lat, lon, metres from the spot)
    for each spot, or None where no road leads.
    """
    out = []
    for first in range(0, len(spots), ACCESS_BATCH):
        batch = spots[first : first + ACCESS_BATCH]
        data = _osrm_get("table", [near, *batch], {"sources": "0", "annotations": "duration"})
        for seconds, end in zip(data["durations"][0][1:], data["destinations"][1:]):
            lon, lat = end["location"]
            out.append(None if seconds is None else (round(lat, 5), round(lon, 5), round(end["distance"])))
    return out


def follow(points, guide, *, vias=(), tolls=True, ferries=True, tick=None, check=None):
    """Drive the guide's road, but with Valhalla's times and road details.

    Where the guide uses a toll road or ferry that should be avoided, that piece of
    the trip is routed again without holding it to the guide.
    """
    marks = []
    for start, end in zip(guide.stops, guide.stops[1:]):
        count = int((end - start) // FOLLOW_M)
        for n in range(1, count + 1):
            at = start + (end - start) * n / (count + 1)
            marks.append((*guide.track.point_at(at), at))
    return valhalla(points, guide, vias=vias, marks=marks, tolls=tolls, ferries=ferries, tick=tick, check=check)


def valhalla(points, guide, *, vias=(), marks=(), highways=True, tolls=True, ferries=True, tick=None, check=None):
    """Route that respects what to avoid.

    `guide` is an OSRM route used to cut long trips into pieces.
    `vias` are extra (lat, lon, metres along the guide) places to pass through.
    `marks` are points in the same form that only keep the route on the guide's road.
    `tick` is called after every piece, to show progress. `check` is called before every
    piece and may raise ServiceError to stop.
    """
    auto = {
        # 0.3 leaves the freeway when a side road costs roughly a third more time.
        "use_highways": 1.0 if highways else 0.3,
        "use_tolls": 0.5 if tolls else 0.0,
        "use_ferry": 0.5 if ferries else 0.0,
    }
    line, times, stops = [], [[0.0, 0.0]], [0.0]
    metres = seconds = highway = 0.0
    toll = ferry = False
    for piece in _pieces(points, guide, vias, marks):
        if check:
            check()
        legs = _ask(piece, auto)
        parts = [part for leg in legs for part in leg["maneuvers"]]
        breaks_rule = any(part.get("toll") and not tolls or part.get("ferry") and not ferries for part in parts)
        if breaks_rule and any(node[2] == MARK for node in piece[1:-1]):
            piece = [piece[0], *(node for node in piece[1:-1] if node[2] != MARK), piece[-1]]
            legs = _ask(piece, auto)
        for leg, target in zip(legs, piece[1:]):
            line += decode(leg["shape"], 6)
            for part in leg["maneuvers"]:
                metres += part["length"] * 1000
                seconds += part["time"]
                if part["length"] > 0:
                    times.append([metres, seconds])
                if part.get("highway"):
                    highway += part["length"] * 1000
                toll = toll or bool(part.get("toll"))
                ferry = ferry or bool(part.get("ferry"))
            if target[2] == STOP:
                stops.append(metres)
        if tick:
            tick()
    if len(times) < 2:
        raise NoRoad(NO_ROAD)
    track = Track(simplify(line, _tolerance(metres)), times)
    return Route(track, stops, highway / max(1, metres), toll, ferry, "valhalla")


def _ask(piece, auto):
    body = {
        # The radius lets a point on a divided highway match either side of it.
        "locations": [
            {"lat": lat, "lon": lon, "type": "break"} | ({} if kind == STOP else {"radius": 100})
            for lat, lon, kind in piece
        ],
        "costing": "auto",
        "costing_options": {"auto": auto},
        "directions_type": "maneuvers",
        "units": "kilometers",
    }
    for tries_left in reversed(range(VALHALLA_TRIES)):
        _wait_for_turn()
        try:
            return request_json("POST", settings.VALHALLA_URL, json=body, timeout=30)["trip"]["legs"]
        except KeyError as error:
            raise ServiceError("A map service could not complete the request.") from error
        except ServiceError as error:
            if not error.busy or not tries_left:
                raise
            _slow_down()


def _tolerance(metres):
    """Keep more detail on short trips and fewer points on long ones."""
    return max(20, min(120, metres / 25_000))


def _pieces(points, guide, vias=(), marks=()):
    """Split into requests of a safe length. Each location is (lat, lon, STOP or VIA or MARK)."""
    nodes = [(at, lat, lon, STOP) for at, (lat, lon) in zip(guide.stops, points)]
    nodes += [(at, lat, lon, VIA) for lat, lon, at in vias]
    nodes += [(at, lat, lon, MARK) for lat, lon, at in marks]
    nodes.sort(key=lambda node: node[0])  # stable, so equal positions keep the asked order
    filled = [nodes[0]]
    for node in nodes[1:]:
        start = filled[-1][0]
        cuts = int((node[0] - start) // PIECE_M)
        for n in range(1, cuts + 1):
            at = start + (node[0] - start) * n / (cuts + 1)
            filled.append((at, *guide.track.point_at(at), MARK))
        filled.append(node)
    pieces, current = [], [filled[0]]
    for node in filled[1:]:
        if len(current) > 1 and (node[0] - current[0][0] > PIECE_M or len(current) >= PIECE_STOPS):
            pieces.append(current)
            current = [current[-1]]
        current.append(node)
    pieces.append(current)
    return [[node[1:] for node in piece] for piece in pieces]
