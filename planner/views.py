import json
import logging
import secrets
from urllib.parse import urlencode

from django.core.cache import cache
from django.db import transaction
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST, require_safe

from .forms import PrefsForm, clean_stops, clean_text
from .models import Place, Trip
from .security import MAX_TRIPS, MAX_TRIPS_MB, UNITS_COOKIE, new_owner, owner_of, rate_limited, remember_owner, trips_mb
from .services import catalog, classics, cover, geocode, itinerary, options, places, routing
from .services.geo import haversine
from .services.http import ServiceError
from .templatetags.mapwagon import photo

log = logging.getLogger("planner")
MAX_TRIP_M = 12_000_000
STREAM = "application/x-ndjson"


@require_safe
def home(request):
    if request.GET.get("classic"):  # where these links went before the planner had its own page
        return redirect(f"{reverse('planner')}?{urlencode({'classic': request.GET['classic']})}")
    context = {
        "favourites": classics.favourites(),
        "count": len(classics.listed()),
        "landscapes": classics.LANDSCAPES.items(),
        "units": _units(request),
    }
    return render(request, "planner/home.html", context)


@require_safe
def planner(request):
    classic = classics.find(request.GET.get("classic"))
    editing = None
    if request.GET.get("trip"):
        trip = get_object_or_404(Trip, slug=clean_text(request.GET["trip"]))
        if not _can_edit(request, trip):
            return redirect(trip)
        editing = {
            "slug": trip.slug,
            "url": trip.get_absolute_url(),
            "version": trip.updated_at.isoformat(),  # half-finished changes only fit the trip they were made to
            "stops": trip.prefs["stops"],
            "prefs": {key: trip.prefs[key] for key in PrefsForm.base_fields if key in trip.prefs},
        }
    context = {
        "editing": editing,
        "interests": [(key, label) for key, (label, _) in catalog.INTERESTS.items()],
        "stays": catalog.STAYS.items(),
        "classic": classic and {"name": classic["name"], "stops": classic["stops"]},
        "units": _units(request),
    }
    return render(request, "planner/planner.html", context)


@require_GET
def classic_trips(request):
    country, landscape = request.GET.get("in", ""), request.GET.get("land", "")
    country = country if country in classics.COUNTRIES else ""
    landscape = landscape if landscape in classics.LANDSCAPES else ""
    context = {
        "trips": classics.listed(country, landscape),
        "country": country,
        "countries": classics.COUNTRIES.items(),
        "landscape": landscape,
        "landscapes": classics.LANDSCAPES.items(),
        "checked": classics.checked(),
        "units": _units(request),
    }
    return render(request, "planner/classics.html", context)


def _units(request, saved="km"):
    """The reader's own choice wins over the units a trip was planned in."""
    chosen = request.COOKIES.get(UNITS_COOKIE)
    return chosen if chosen in ("km", "mi") else saved


@require_GET
@rate_limited("search", 400, 600)
def search_places(request):
    try:
        found = geocode.search(request.GET.get("q", ""))
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    response = JsonResponse({"places": found})
    if found:
        response["Cache-Control"] = "public, max-age=3600, s-maxage=86400, stale-while-revalidate=604800"
    else:
        response["Cache-Control"] = f"public, max-age=60, s-maxage={geocode.EMPTY_S}"
    return response


def _body(request):
    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ValueError("The request was not readable. Reload the page and try again.")
    return data


@require_POST
@rate_limited("routes", 40, 3600)
def find_routes(request):
    """Compare routes. Sends progress line by line when the page asks for it."""
    try:
        data = _body(request)
        stops = clean_stops(data.get("stops"))
        prefs = data.get("prefs")
        form = PrefsForm(prefs if isinstance(prefs, dict) else {})
        if not form.is_valid():
            raise ValueError(form.first_error())
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    steps = _find_steps(stops, form.as_prefs(), bool(data.get("best_order")))
    if STREAM in request.headers.get("Accept", ""):
        response = StreamingHttpResponse(_progress_lines(steps), content_type=STREAM)
        response["Cache-Control"] = "no-store"
        response["X-Accel-Buffering"] = "no"
        return response
    try:
        return JsonResponse(options.finish(steps))
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)


def _progress_lines(steps):
    """One JSON object per line: any number of {"progress": 0 to 1}, then "done" or "error"."""

    def line(**content):
        return json.dumps(content) + "\n"

    try:
        while True:
            yield line(progress=round(next(steps), 3))
    except StopIteration as end:
        yield line(done=end.value)
    except (ValueError, ServiceError) as error:
        yield line(error=str(error))
    except Exception:  # the reply has started, so the normal error page is no longer possible
        log.exception("finding routes failed")
        yield line(error="Something went wrong. Try again in a minute.")
    finally:
        steps.close()  # the visitor may have left halfway


def _find_steps(stops, prefs, best_order):
    yield 0.01
    for stop in stops:
        if "lat" not in stop:
            found = geocode.locate(stop["name"])
            if not found:
                raise ValueError(f"Could not find “{stop['name']}” in Canada or the United States.")
            stop.update(name=found["name"], region=found.get("region", ""), lat=found["lat"], lon=found["lon"])
    for a, b in zip(stops, stops[1:]):
        if haversine(a["lat"], a["lon"], b["lat"], b["lon"]) < 500:
            raise ValueError(f"“{a['name']}” and “{b['name']}” are the same place.")
    if sum(haversine(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in zip(stops, stops[1:])) > MAX_TRIP_M:
        raise ValueError("That trip is too long to plan in one go. Split it into two trips.")
    if best_order and len(stops) > 3:
        order = routing.best_order([(stop["lat"], stop["lon"]) for stop in stops])
        stops = [stops[index] for index in order]
    found, notes = yield from options.compare_steps(stops, prefs)

    token = secrets.token_urlsafe(12)
    cache.set(f"routes:{token}", {"stops": stops, "prefs": prefs, "options": found}, 60 * 60 * 6)
    public = [
        {**{key: value for key, value in option.items() if key not in ("route", "score")}, "line": option["route"]["line"]}
        for option in found
    ]
    return {"token": token, "stops": stops, "options": public, "notes": notes}


@require_POST
@rate_limited("trips", 40, 3600)
@rate_limited("trips-day", 100, 86400)
def save_trip(request):
    """Plan the days along the chosen route, as a new trip or in place of the one being edited."""
    try:
        data = _body(request)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    editing = data.get("trip")
    if editing:
        old = Trip.objects.filter(slug=clean_text(editing)).first()
        if not old:
            return JsonResponse({"error": "That trip was deleted. Save this as a new trip instead."}, status=404)
        if not _can_edit(request, old):
            return JsonResponse({"error": NOT_YOURS}, status=403)
    owner = owner_of(request)
    if not editing and owner and Trip.objects.filter(owner=owner).count() >= MAX_TRIPS:
        message = f"You have {MAX_TRIPS} saved trips, the most one browser can keep. Open one you no longer need and delete it first."
        return JsonResponse({"error": message}, status=409)
    if trips_mb() > MAX_TRIPS_MB:
        log.error("saved trips take more than %s MB, so no more can be saved", MAX_TRIPS_MB)
        return JsonResponse({"error": "Mapwagon has no room for more trips right now. Try again later."}, status=503)
    saved = cache.get(f"routes:{clean_text(data.get('token'))[:40]}")
    option = saved and next((o for o in saved["options"] if o["key"] == data.get("option")), None)
    if not option:
        return JsonResponse({"error": "These routes have expired. Find routes again."}, status=410)
    stops, prefs = saved["stops"], saved["prefs"]
    route = routing.Route.from_json(option["route"])
    plan = itinerary.build(route, stops, prefs, option["via"])
    try:
        itinerary.add_road_access(route.track, plan, prefs)
    except (ServiceError, ValueError):  # the plan is still good; links then keep to the route
        log.warning("road access lookup failed")
    cover.find(cover.destination(stops))  # remembered, so that the trip page need not wait for it
    title = f"{stops[0]['name']} to {stops[-1]['name']}"
    if stops[0]["name"] == stops[-1]["name"]:
        title = f"{stops[0]['name']} round trip"
    content = {
        "title": title[:160],
        "start_date": prefs["start_date"],
        "days": len(plan["days"]),
        "distance_m": option["distance_m"],
        "duration_s": option["duration_s"],
        "prefs": {**prefs, "stops": stops, "option": option["name"]},
        "route": option["route"],
        "plan": plan,
    }
    if editing:
        for name, value in content.items():
            setattr(old, name, value)
        old.save(update_fields=[*content, "updated_at"])
        return JsonResponse({"url": old.get_absolute_url()})
    owner = owner or new_owner()
    trip = Trip.objects.create(owner=owner, **content)
    return remember_owner(request, JsonResponse({"url": trip.get_absolute_url()}), owner)


def _can_edit(request, trip):
    owner = owner_of(request)
    return bool(owner) and secrets.compare_digest(owner, trip.owner) or request.user.is_staff


NOT_YOURS = "Only the person who made this trip can change it."
GOOGLE_STOPS = 9  # Google accepts nine places between the ends


def _google_maps(points, avoid=()):
    query = {"api": 1, "destination": "%.5f,%.5f" % points[-1], "travelmode": "driving"}
    if len(points) > 1:
        query["origin"] = "%.5f,%.5f" % points[0]
    if len(points) > 2:
        query["waypoints"] = "|".join("%.5f,%.5f" % point for point in points[1:-1])
    if avoid:
        query["avoid"] = ",".join(avoid)
    return "https://www.google.com/maps/dir/?" + urlencode(query)


def _day_links(trip, track, day, bed_before):
    """Google Maps links for one day, in parts when there are too many stops for one."""
    plan = trip.plan
    bed = day["stay"] and itinerary.drive_to(track, plan, day["stay"])
    if day["kind"] == "stay":
        if not day["items"]:
            return []
        home = bed or (day["lat"], day["lon"])
        ends = home, home
    else:
        ends = bed_before or track.point_at(day["start"]), bed or track.point_at(day["end"])
    points = [ends[0], *(itinerary.drive_to(track, plan, item) for item in day["items"]), ends[1]]
    avoid = set(trip.prefs.get("avoid", []))
    if trip.prefs.get("option") == "Back roads":
        avoid.add("highways")
    step = GOOGLE_STOPS + 1
    parts = [points[at : at + step + 1] for at in range(0, len(points) - 1, step)]
    return [_google_maps(part, sorted(avoid)) for part in parts]


def _with_directions(track, plan, place):
    return place and {**place, "directions": _google_maps([itinerary.drive_to(track, plan, place)])}


def _trip_context(request, trip):
    track, plan = routing.Route.from_json(trip.route).track, trip.plan
    days, pins, bed = [], [], None
    for day in plan["days"]:
        days.append({
            **day,
            "maps_urls": _day_links(trip, track, day, bed),
            "items": [_with_directions(track, plan, item) for item in day["items"]],
            "stay": _with_directions(track, plan, day["stay"]),
        })  # fmt: skip
        bed = day["stay"] and itinerary.drive_to(track, plan, day["stay"])
        for item in [*day["items"], *([day["stay"]] if day["stay"] and day["kind"] == "drive" else [])]:
            if item["kind"] != "stop":
                pin = {key: item[key] for key in ("id", "kind", "name", "lat", "lon")} | {"day": day["n"], "icon": catalog.icon(item)}
                if item["category"] == places.PHOTO and item["image"]:
                    pin["photo"] = photo(item["image"], 120)
                pins.append(pin)
    data = {
        "line": trip.route["line"],
        "stops": [{key: stop[key] for key in ("name", "lat", "lon")} for stop in trip.prefs["stops"]],
        "pins": pins,
        "days": [
            {"n": day["n"], "line": track.corners(day["start"], day["end"])}  # only used to zoom to the day
            for day in days
            if day["kind"] == "drive"
        ],
    }
    return {
        "trip": trip,
        "days": days,
        "warnings": [*plan["warnings"], *([plan["fuel_note"]] if plan.get("fuel_note") else [])],
        "data": data,
        "units": _units(request, trip.prefs["units"]),
        "can_edit": _can_edit(request, trip),
    }


@require_GET
def trip_detail(request, slug):
    trip = get_object_or_404(Trip, slug=slug)
    context = {**_trip_context(request, trip), "cover": cover.find(cover.destination(trip.prefs["stops"]))}
    return render(request, "planner/trip.html", context)


@require_POST
@rate_limited("edits", 600, 3600)
def edit_trip(request, slug):
    with transaction.atomic():
        trip = get_object_or_404(Trip.objects.select_for_update(), slug=slug)
        if not _can_edit(request, trip):
            return JsonResponse({"error": NOT_YOURS}, status=403)
        try:
            data = _body(request)
            track = routing.Route.from_json(trip.route).track
            itinerary.edit(track, trip.plan, trip.prefs, data.get("action"), int(data.get("day")), int(data.get("place")))
        except (TypeError, ValueError, OverflowError) as error:
            message = str(error) if type(error) is ValueError and "invalid literal" not in str(error) else "That change was not understood."
            return JsonResponse({"error": message}, status=400)
        trip.save(update_fields=["plan", "updated_at"])
    context = _trip_context(request, trip)
    data = {key: value for key, value in context["data"].items() if key != "line"}  # the road stays the same
    return JsonResponse({"html": render_to_string("planner/_days.html", context, request), "data": data})


@require_POST
def delete_trip(request, slug):
    trip = get_object_or_404(Trip, slug=slug)
    if not _can_edit(request, trip):
        raise Http404
    trip.delete()
    return redirect("trips")


@require_GET
def my_trips(request):
    owner = owner_of(request)
    trips = Trip.objects.filter(owner=owner).defer("route", "plan")[:MAX_TRIPS] if owner else []
    return render(request, "planner/trips.html", {"trips": trips, "units": _units(request, "")})


@require_GET
def health(request):
    return JsonResponse({"ok": Place.objects.exists()})


def not_found(request, exception=None):
    context = {"title": "Nothing at this address", "body": "The trip may have been deleted, or the link is missing a piece."}
    return render(request, "planner/error.html", context, status=404)


def server_error(request):
    context = {"title": "Something broke on our side", "body": "The problem has been logged. Try again in a minute."}
    return render(request, "planner/error.html", context, status=500)
