import json
import logging
import secrets
from urllib.parse import urlencode

from django.core.cache import cache
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.views.decorators.http import require_GET, require_POST

from .forms import PrefsForm, clean_stops
from .models import Place, Trip
from .security import new_owner, owner_of, rate_limited, remember_owner
from .services import catalog, geocode, itinerary, options, routing
from .services.geo import haversine
from .services.http import ServiceError

log = logging.getLogger("planner")
MAX_TRIP_M = 12_000_000


def planner(request):
    context = {
        "interests": [(key, label) for key, (label, _) in catalog.INTERESTS.items()],
        "stays": catalog.STAYS.items(),
    }
    return render(request, "planner/planner.html", context)


@require_GET
@rate_limited("search", 400, 600)
def search_places(request):
    try:
        found = geocode.search(request.GET.get("q", ""))
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    response = JsonResponse({"places": found})
    response["Cache-Control"] = "public, max-age=3600, s-maxage=86400"
    return response


def _body(request):
    try:
        data = json.loads(request.body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError("The request was not readable. Reload the page and try again.")
    return data


@require_POST
@rate_limited("routes", 40, 3600)
def find_routes(request):
    try:
        data = _body(request)
        stops = clean_stops(data.get("stops"))
        prefs = data.get("prefs")
        form = PrefsForm(prefs if isinstance(prefs, dict) else {})
        if not form.is_valid():
            raise ValueError(form.first_error())
        prefs = form.as_prefs()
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
        if data.get("best_order") and len(stops) > 3:
            order = routing.best_order([(stop["lat"], stop["lon"]) for stop in stops])
            stops = [stops[index] for index in order]
        found, notes = options.compare(stops, prefs)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)

    token = secrets.token_urlsafe(12)
    cache.set(f"routes:{token}", {"stops": stops, "prefs": prefs, "options": found}, 60 * 60 * 6)
    public = [
        {**{key: value for key, value in option.items() if key not in ("route", "score")}, "line": option["route"]["line"]}
        for option in found
    ]
    return JsonResponse({"token": token, "stops": stops, "options": public, "notes": notes})


@require_POST
@rate_limited("trips", 40, 3600)
def create_trip(request):
    try:
        data = _body(request)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    saved = cache.get(f"routes:{str(data.get('token'))[:40]}")
    option = saved and next((o for o in saved["options"] if o["key"] == data.get("option")), None)
    if not option:
        return JsonResponse({"error": "These routes have expired. Find routes again."}, status=410)
    stops, prefs = saved["stops"], saved["prefs"]
    route = routing.Route.from_json(option["route"])
    plan = itinerary.build(route, stops, prefs, option["via"])
    owner = owner_of(request) or new_owner()
    title = f"{stops[0]['name']} to {stops[-1]['name']}"
    if stops[0]["name"] == stops[-1]["name"]:
        title = f"{stops[0]['name']} round trip"
    trip = Trip.objects.create(
        owner=owner,
        title=title[:160],
        start_date=prefs["start_date"],
        days=len(plan["days"]),
        distance_m=option["distance_m"],
        duration_s=option["duration_s"],
        prefs={**prefs, "stops": stops, "option": option["name"]},
        route=option["route"],
        plan=plan,
    )
    return remember_owner(request, JsonResponse({"url": trip.get_absolute_url()}), owner)


def _can_edit(request, trip):
    owner = owner_of(request)
    return bool(owner) and secrets.compare_digest(owner, trip.owner) or request.user.is_staff


def _google_maps(day, track):
    """Directions for one day. Google accepts nine places between the ends."""
    ends = [track.point_at(day["start"]), track.point_at(day["end"])]
    if day["stay"]:
        ends[1] = (day["stay"]["lat"], day["stay"]["lon"])
    points = [(item["lat"], item["lon"]) for item in day["items"]][:9]
    query = {"api": 1, "origin": "%.5f,%.5f" % ends[0], "destination": "%.5f,%.5f" % ends[1], "travelmode": "driving"}
    if points:
        query["waypoints"] = "|".join("%.5f,%.5f" % point for point in points)
    return "https://www.google.com/maps/dir/?" + urlencode(query)


def _trip_context(request, trip):
    route = routing.Route.from_json(trip.route)
    days, pins = [], []
    for day in trip.plan["days"]:
        days.append({**day, "maps_url": _google_maps(day, route.track) if day["kind"] == "drive" else ""})
        for item in [*day["items"], *([day["stay"]] if day["stay"] and day["kind"] == "drive" else [])]:
            if item["kind"] != "stop":
                pins.append({key: item[key] for key in ("id", "kind", "name", "lat", "lon")} | {"day": day["n"], "icon": catalog.icon(item)})
    data = {
        "line": trip.route["line"],
        "stops": [{key: stop[key] for key in ("name", "lat", "lon")} for stop in trip.prefs["stops"]],
        "pins": pins,
        "days": [
            {"n": day["n"], "line": [p[:2] for p in route.track.samples(4000, day["start"], day["end"])]}
            for day in days
            if day["kind"] == "drive"
        ],
    }
    return {
        "trip": trip,
        "days": days,
        "warnings": trip.plan["warnings"],
        "data": data,
        "units": trip.prefs["units"],
        "can_edit": _can_edit(request, trip),
    }


@require_GET
def trip_detail(request, slug):
    trip = get_object_or_404(Trip, slug=slug)
    return render(request, "planner/trip.html", _trip_context(request, trip))


@require_POST
@rate_limited("edits", 600, 3600)
def edit_trip(request, slug):
    with transaction.atomic():
        trip = get_object_or_404(Trip.objects.select_for_update(), slug=slug)
        if not _can_edit(request, trip):
            return JsonResponse({"error": "Only the person who made this trip can change it."}, status=403)
        try:
            data = _body(request)
            track = routing.Route.from_json(trip.route).track
            itinerary.edit(track, trip.plan, trip.prefs, data.get("action"), int(data.get("day")), int(data.get("place")))
        except (TypeError, ValueError) as error:
            message = str(error) if type(error) is ValueError and "invalid literal" not in str(error) else "That change was not understood."
            return JsonResponse({"error": message}, status=400)
        trip.save(update_fields=["plan", "updated_at"])
    context = _trip_context(request, trip)
    return JsonResponse({"html": render_to_string("planner/_days.html", context, request), "data": context["data"]})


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
    trips = Trip.objects.filter(owner=owner).defer("route", "plan")[:100] if owner else []
    return render(request, "planner/trips.html", {"trips": trips})


@require_GET
def health(request):
    return JsonResponse({"ok": Place.objects.exists()})


def not_found(request, exception=None):
    context = {"title": "Nothing at this address", "body": "The trip may have been deleted, or the link is missing a piece."}
    return render(request, "planner/error.html", context, status=404)


def server_error(request):
    context = {"title": "Something broke on our side", "body": "The problem has been logged. Try again in a minute."}
    return render(request, "planner/error.html", context, status=500)
