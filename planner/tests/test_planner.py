import datetime
import json
import re
import time
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from planner import security, views
from planner.forms import clean_stops
from planner.models import Hits, Place, Trip
from planner.services import classics, cover, geocode, http, itinerary, options, places, routing
from planner.services.geo import Track, cell_of, cells_around, decode, encode, haversine, simplify
from planner.services.http import ServiceError

KM = 1000


def straight(km=1000, hours=10, lat=50.0, lon=-120.0):
    """A road that runs due east, driven at a steady speed."""
    step = 1 / 71.5  # degrees of longitude per km at 50 degrees north
    points = [(lat, lon + step * at) for at in range(0, km + 1, 5)]
    return Track(points, [[0, 0], [km * KM, hours * 3600]])


def at_km(km, north_km=0.0, lat=50.0, lon=-120.0):
    return {"lat": lat + north_km / 111.2, "lon": lon + km / 71.5}


def make(kind, category, name, km, north_km=0.5, score=0.7, **more):
    return Place.objects.create(kind=kind, category=category, name=name, score=score, **at_km(km, north_km), **more)


def prefs(**changes):
    return {
        "start_date": "2027-07-01", "depart": "09:00", "hours": 6, "pace": 2, "priority": "balanced", "detour_km": 15,
        "interests": ["nature", "water"], "stay": ["hotel"], "avoid": [], "vehicle": "gas", "range_km": 500, "units": "km",
        **changes,
    }  # fmt: skip


def stop(name, km, nights=0):
    return {"name": name, "region": "", "nights": nights, **at_km(km)}


class GeoTests(TestCase):
    def test_line_encoding_survives_a_round_trip(self):
        points = [(49.28273, -123.12074), (50.0, -120.5), (51.04473, -114.07188)]
        self.assertEqual(decode(encode(points)), points)

    def test_known_distance(self):
        self.assertAlmostEqual(haversine(49.28, -123.12, 51.05, -114.07) / KM, 675, delta=5)

    def test_simplify_keeps_corners_and_ends(self):
        points = [(50, -120), (50, -119.5), (50, -119), (50.5, -119), (51, -119)]
        self.assertEqual(simplify(points, 50), [(50, -120), (50, -119), (51, -119)])

    def test_cells_cover_the_radius(self):
        cells = set(cells_around(50, -120, 15_000))
        for north, east in ((14.9, 0), (-14.9, 0), (0, 14.9), (0, -14.9), (10.5, 10.5)):
            self.assertIn(cell_of(50 + north / 111.2, -120 + east / 71.5), cells)

    def test_position_and_time_convert_both_ways(self):
        track = straight()
        self.assertAlmostEqual(track.time_at(500 * KM), 5 * 3600)
        self.assertAlmostEqual(track.pos_at(5 * 3600), 500 * KM)
        self.assertAlmostEqual(track.point_at(500 * KM)[1], -120 + 500 / 71.5, places=1)

    def test_points_and_corners_stay_on_the_line(self):
        track = straight()
        self.assertEqual(track.point_at(-5), (50.0, -120.0))
        self.assertEqual(track.point_at(9e9), track.points[-1])
        (south, west), (north, east) = track.corners(100 * KM, 300 * KM)
        self.assertEqual((south, north), (50.0, 50.0))
        self.assertAlmostEqual(west, track.point_at(100 * KM)[1])
        self.assertAlmostEqual(east, track.point_at(300 * KM)[1])
        self.assertEqual(track.corners(5, 5), (track.point_at(5), track.point_at(5)))  # a day without driving


class PlaceSearchTests(TestCase):
    def test_finds_only_places_near_the_road_with_their_position(self):
        make("sight", "lake", "Near", 300, 4)
        make("sight", "lake", "Far", 300, 40)
        make("fuel", "gas", "Other kind", 300, 1)
        found = places.along(straight(), "sight", 15 * KM)
        self.assertEqual([p["name"] for p in found], ["Near"])
        self.assertAlmostEqual(found[0]["pos"] / KM, 300, delta=4)
        self.assertAlmostEqual(found[0]["off"] / KM, 4, delta=0.3)

    def test_several_parts_at_once_give_the_same_as_one_by_one(self):
        for km in range(10, 1000, 15):
            make("fuel", "gas", f"Fuel {km}", km, km % 7)
        parts = [(0, 200 * KM), (200 * KM, 210 * KM), (600 * KM, 1000 * KM)]
        with self.assertNumQueries(1):
            together = places.along_parts(straight(), "fuel", 5 * KM, parts)
        self.assertEqual(together, [places.along(straight(), "fuel", 5 * KM, start=a, end=b) for a, b in parts])
        self.assertTrue(all(together))


class ItineraryTests(TestCase):
    def setUp(self):
        self.track = straight()
        for km in (320, 330, 335, 480, 500, 510, 660, 670):
            make("stay", "hotel", f"Hotel {km}", km, city=f"Town {km}")
        for km in range(50, 1000, 50):
            make("fuel", "gas", f"Fuel {km}", km)
        for km in (120, 210, 400, 620, 760, 850):
            make("sight", "lake" if km % 20 else "waterfall", f"Sight {km}", km, 3)

    def build(self, stops=None, **changes):
        stops = stops or [stop("Start", 0), stop("End", 1000)]
        positions = [0, *[(s["lon"] + 120) * 71.5 * KM for s in stops[1:]]]
        return itinerary.build(routing.Route(self.track, positions), stops, prefs(**changes))

    def test_days_join_up_and_respect_the_driving_limit(self):
        days = self.build()["days"]
        self.assertEqual(len(days), 2)
        self.assertEqual(days[0]["start"], 0)
        self.assertEqual(days[-1]["end"], 1000 * KM)
        for a, b in zip(days, days[1:]):
            self.assertEqual(a["end"], b["start"])
            self.assertIsNotNone(a["stay"])
        self.assertTrue(all(day["drive_s"] <= 6 * 3600 * 1.15 for day in days))
        self.assertEqual([day["date"] for day in days], ["2027-07-01", "2027-07-02"])

    def test_never_runs_out_of_fuel(self):
        for tank in (200, 350, 500):
            with self.subTest(range=tank):
                plan = self.build(range_km=tank)
                fills = [i["pos"] for day in plan["days"] for i in day["items"] if i["kind"] == "fuel"]
                stretches = [b - a for a, b in zip([0, *fills], [*fills, 1000 * KM])]
                self.assertLess(max(stretches), tank * KM)
                self.assertEqual(plan["warnings"], [])

    def test_warns_when_there_is_no_fuel(self):
        Place.objects.filter(kind="fuel").delete()
        warning = self.build(range_km=400)["warnings"][0]
        self.assertIn("without a gas station", warning["text"])
        self.assertAlmostEqual(warning["metres"][0], 1000 * KM, delta=50 * KM)  # with the side trips
        self.assertEqual(warning["metres"][1], 400 * KM)

    def test_gas_cars_drive_until_nearly_empty(self):
        for tank, expected in ((300, 3), (500, 2), (550, 1), (1100, 0)):
            with self.subTest(range=tank):
                stations, gaps = itinerary.fuel_stops(self.track, prefs(range_km=tank))
                at = [0, *(p["pos"] for p in stations)]
                self.assertEqual((len(stations), gaps), (expected, []))
                self.assertTrue(all(b - a >= 0.7 * tank * KM for a, b in zip(at, at[1:])), at)

    def test_electric_cars_charge_little_and_often(self):
        for km in range(20, 1000, 20):
            make("ev", "charger", f"Charger {km}", km)
        charges, _ = itinerary.fuel_stops(self.track, prefs(vehicle="ev", range_km=400))
        fills, _ = itinerary.fuel_stops(self.track, prefs(range_km=400))
        self.assertGreater(len(charges), len(fills))
        at = [p["pos"] for p in charges]
        self.assertTrue(all(b - a <= 0.75 * 400 * KM for a, b in zip(at, at[1:])), at)

    def test_never_stops_twice_in_a_row_before_an_empty_stretch(self):
        Place.objects.filter(kind="fuel").delete()
        for km in (400, 412, 860):
            make("fuel", "gas", f"Fuel {km}", km)
        stations, gaps = itinerary.fuel_stops(self.track, prefs(range_km=500))
        self.assertEqual([p["name"] for p in stations], ["Fuel 412", "Fuel 860"])
        self.assertEqual(gaps, [])

    def test_side_trips_use_up_range(self):
        stations, _ = itinerary.fuel_stops(self.track, prefs(range_km=550))
        self.assertGreaterEqual(stations[0]["pos"], 450 * KM)
        stations, _ = itinerary.fuel_stops(self.track, prefs(range_km=550), [(100 * KM, 100 * KM)])
        self.assertLessEqual(stations[0]["pos"], 455 * KM)

    def test_an_edit_that_leaves_too_little_fuel_is_mentioned(self):
        plan = self.build(range_km=550)
        day, fill = next((d, i) for d in plan["days"] for i in d["items"] if i["kind"] == "fuel")
        self.assertNotIn("fuel_note", plan)
        itinerary.edit(self.track, plan, prefs(range_km=550), "remove", day["n"], fill["id"])
        self.assertIn("without a gas station", plan["fuel_note"]["text"])
        self.assertEqual(plan["fuel_note"]["metres"][1], 550 * KM)

    def test_fills_up_early_when_the_road_ahead_is_empty(self):
        Place.objects.filter(kind="fuel").delete()
        for km in (60, 420, 700):
            make("fuel", "gas", f"Lonely {km}", km)
        stations, gaps = itinerary.fuel_stops(self.track, prefs(range_km=400))
        self.assertEqual([p["name"] for p in stations], ["Lonely 60", "Lonely 420", "Lonely 700"])
        self.assertEqual(gaps, [])

    def test_a_gap_longer_than_the_range_is_reported(self):
        Place.objects.filter(kind="fuel", name__in=[f"Fuel {km}" for km in range(300, 800, 50)]).delete()
        stations, gaps = itinerary.fuel_stops(self.track, prefs(range_km=400))
        self.assertEqual(len(gaps), 1)
        self.assertGreater(gaps[0]["length"], 400 * KM)
        self.assertGreaterEqual(stations[-1]["pos"], 790 * KM)

    def reach(self, plan, answer):
        """Run the road access step with `answer(lat, lon)` in place of the map service."""
        with patch.object(routing, "road_access", side_effect=lambda near, spots: [answer(*spot) for spot in spots]):
            itinerary.add_road_access(self.track, plan, prefs())

    def test_directions_lead_to_a_road_not_into_the_lake(self):
        make("sight", "mountain", "Peak", 300, 12, score=0.99)
        plan = self.build(pace=4)
        self.reach(plan, lambda lat, lon: (lat - 0.01, lon, 1100))
        places_seen = [i for d in plan["days"] for i in d["items"]]
        lake = next(i for i in places_seen if i["category"] == "lake")
        self.assertEqual(itinerary.drive_to(self.track, plan, lake), (lake["lat"] - 0.01, lake["lon"]))
        peak = next(i for i in places_seen if i["name"] == "Peak")
        self.assertAlmostEqual(itinerary.drive_to(self.track, plan, peak)[0], 50.0, places=3)  # seen from the road
        self.reach(plan, lambda lat, lon: (lat, lon, 8000))
        self.assertAlmostEqual(itinerary.drive_to(self.track, plan, lake)[0], 50.0, places=3)

    def test_sights_without_a_road_are_left_out(self):
        plan = self.build()
        gone = next(i for d in plan["days"] for i in d["items"] if i["kind"] == "sight")
        self.reach(plan, lambda lat, lon: None if (lat, lon) == (gone["lat"], gone["lon"]) else (lat, lon, 5))
        self.assertNotIn(gone["id"], [i["id"] for d in plan["days"] for i in [*d["items"], *d["extras"]]])

    def test_trips_from_before_the_road_lookup_still_get_directions(self):
        plan = self.build()
        lake = next(i for d in plan["days"] for i in d["items"] if i["category"] == "lake")
        self.assertAlmostEqual(itinerary.drive_to(self.track, plan, lake)[0], 50.0, places=3)
        bed = plan["days"][0]["stay"]
        self.assertEqual(itinerary.drive_to(self.track, plan, bed), (bed["lat"], bed["lon"]))

    def test_electric_cars_get_chargers(self):
        for km in range(100, 1000, 100):
            make("ev", "charger", f"Charger {km}", km)
        kinds = {i["kind"] for day in self.build(vehicle="ev")["days"] for i in day["items"]}
        self.assertIn("ev", kinds)
        self.assertNotIn("fuel", kinds)

    def test_sights_follow_interests_and_pace(self):
        plan = self.build(pace=1)
        for day in plan["days"]:
            self.assertLessEqual(sum(i["kind"] == "sight" for i in day["items"]), 1)
        self.assertEqual([i for d in self.build(interests=[])["days"] for i in d["items"] if i["kind"] == "sight"], [])
        self.assertEqual([i for d in self.build(pace=0)["days"] for i in d["items"] if i["kind"] == "sight"], [])

    def test_no_sight_appears_twice(self):
        plan = self.build()
        ids = [i["id"] for d in plan["days"] for i in [*d["items"], *d["extras"]]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_nights_at_a_destination_add_days_there(self):
        plan = self.build([stop("Start", 0), stop("Lake", 500, nights=3), stop("End", 1000)])
        kinds = [day["kind"] for day in plan["days"]]
        self.assertEqual(kinds, ["drive", "stay", "stay", "drive"])
        self.assertEqual(plan["days"][0]["to"], "Lake")

    def test_places_to_pass_by_stay_in_order(self):
        plan = self.build([stop("Start", 0), stop("Cafe", 100), stop("End", 1000)])
        self.assertIn("Cafe", [i["name"] for i in plan["days"][0]["items"]])

    def test_falls_back_to_other_beds_and_says_so(self):
        plan = self.build(stay=["campground"])
        self.assertIsNotNone(plan["days"][0]["stay"])
        self.assertTrue(any("kinds of stay" in text for text in plan["warnings"]))

    def test_no_beds_at_all_still_makes_a_plan(self):
        Place.objects.filter(kind="stay").delete()
        plan = self.build()
        self.assertEqual(plan["days"][-1]["end"], 1000 * KM)
        self.assertTrue(any("no place to stay" in text for text in plan["warnings"]))

    def test_arrival_times_only_move_forward(self):
        for day in self.build()["days"]:
            times = [day["leave_at"], *[i["arrive"] for i in day["items"]], day["arrive_at"]]
            self.assertEqual(times, sorted(times))

    def test_edits(self):
        plan = self.build()
        day = plan["days"][0]
        sight = next(i for i in day["items"] if i["kind"] == "sight")
        before = day["arrive_at"]
        itinerary.edit(self.track, plan, prefs(), "remove", 1, sight["id"])
        self.assertNotIn(sight["id"], [i["id"] for i in day["items"]])
        self.assertLess(day["arrive_at"], before)
        itinerary.edit(self.track, plan, prefs(), "add", 1, sight["id"])
        self.assertEqual(day["arrive_at"], before)
        other = day["stay_options"][0]
        itinerary.edit(self.track, plan, prefs(), "stay", 1, other["id"])
        self.assertEqual(day["stay"]["id"], other["id"])
        self.assertEqual(plan["days"][1]["start"], day["end"])
        for bad in (("remove", 1, 10**9), ("remove", 99, sight["id"]), ("remove", 0, sight["id"]), ("nope", 1, 1)):
            with self.assertRaises(ValueError):
                itinerary.edit(self.track, plan, prefs(), *bad)


class PhotoSpotTests(TestCase):
    """Quick stops for a picture, on top of the sights."""

    def setUp(self):
        self.track = straight()
        for km in (320, 330, 480, 500, 660, 670):
            make("stay", "hotel", f"Hotel {km}", km, city=f"Town {km}")
        for km in range(50, 1000, 50):
            make("fuel", "gas", f"Fuel {km}", km)

    def build(self, **changes):
        changes = {"interests": ["photos", "water"], **changes}
        stops = [stop("Start", 0), stop("End", 1000)]
        return itinerary.build(routing.Route(self.track, [0, 1000 * KM]), stops, prefs(**changes))

    def spot(self, name, km, north_km=1, score=0.7, **photo):
        return make("sight", "photo_spot", name, km, north_km, score, photo={"by": "Someone", "license": "CC0", **photo})

    def names(self, plan, where="items"):
        return [[item["name"] for item in day[where] if item["kind"] == "sight"] for day in plan["days"]]

    def test_every_spot_in_the_data_file_is_complete(self):
        spots = json.loads((settings.BASE_DIR / "data" / "photo_spots.json").read_text(encoding="utf-8"))["spots"]
        self.assertGreater(len(spots), 300)

        def complete(spot):
            photo, source = spot["photo"], spot["photo"].get("source")
            return (
                all(spot[key] for key in ("name", "image", "summary", "city", "region"))
                and (spot["kind"], spot["category"]) == ("sight", "photo_spot")
                and photo["by"] and photo["license"]
                and 18 < spot["lat"] < 72 and -180 < spot["lon"] < -52
                # Only a spot with checked tips may bend a route.
                and (spot["score"] >= places.FAMOUS) == ("auto" not in photo)
                and ("auto" in photo or source)
                and (not source or source["name"] and source["url"].startswith("https://") and photo["checked"])
            )  # fmt: skip

        self.assertEqual([spot["name"] for spot in spots if not complete(spot)], [])
        for field in Place._meta.fields:  # Postgres refuses longer text, SQLite does not
            if field.max_length:
                self.assertLessEqual(max(len(spot.get(field.name, "")) for spot in spots), field.max_length, field.name)
        self.assertEqual(len({spot["image"] for spot in spots}), len(spots))

    def test_photo_stops_come_on_top_of_the_sights(self):
        for km in range(60, 960, 30):
            self.spot(f"Spot {km}", km)
            make("sight", "lake", f"Lake {km}", km + 15, 3)
        for names in self.names(self.build(pace=2)):
            self.assertLessEqual(sum(name.startswith("Spot") for name in names), itinerary.PHOTO_STOPS)
            self.assertLessEqual(sum(name.startswith("Lake") for name in names), 2)
        self.assertEqual(max(len(names) for names in self.names(self.build(pace=2))), itinerary.PHOTO_STOPS + 2)
        self.assertEqual(self.names(self.build(pace=0)), [[] for _ in self.build(pace=0)["days"]])
        self.assertFalse(any(name.startswith("Spot") for names in self.names(self.build(interests=["water"])) for name in names))

    def test_the_slider_still_counts_when_only_photos_are_chosen(self):
        for km in range(60, 960, 15):
            self.spot(f"Spot {km}", km)
        self.assertEqual(max(len(names) for names in self.names(self.build(pace=5, interests=["photos"]))), 5)

    def test_a_photo_stop_is_short_unless_the_spot_says_otherwise(self):
        self.spot("Roadside", 200)
        self.spot("Short walk", 700, minutes=40)
        found = {item["name"]: item["minutes"] for day in self.build()["days"] for item in day["items"] if item["kind"] == "sight"}
        self.assertEqual(found, {"Roadside": 15, "Short walk": 40})

    def test_a_long_walk_is_offered_but_not_planned(self):
        self.spot("Two hours on foot", 200, score=0.9, minutes=120)
        self.spot("Roadside", 220, score=0.6)
        plan = self.build()
        self.assertEqual([name for names in self.names(plan) for name in names], ["Roadside"])
        extras = {item["name"]: item["minutes"] for day in plan["days"] for item in day["extras"]}
        self.assertEqual(extras, {"Two hours on foot": 120})

    def test_the_lake_in_the_photo_is_not_a_second_stop(self):
        self.spot("Lake view", 200)
        make("sight", "lake", "The lake", 200, 1.7)
        make("sight", "waterfall", "Falls next door", 200, 1.7)
        plan = self.build(pace=6)
        shown = [name for where in ("items", "extras") for names in self.names(plan, where) for name in names]
        self.assertEqual(sorted(shown), ["Falls next door", "Lake view"])

    def test_the_same_name_a_few_kilometres_away_is_the_same_place(self):
        self.spot("Blue Bay", 200)
        make("sight", "park", "Blue Bay State Park", 206)
        make("sight", "lake", "Blue Bay", 207)
        make("sight", "waterfall", "Blue Bay Falls", 205)
        make("sight", "lake", "Blue Bay", 260)  # another one, too far away to be the same
        plan = self.build(pace=6, interests=["photos", "water", "nature"])
        shown = [name for where in ("items", "extras") for names in self.names(plan, where) for name in names]
        self.assertEqual(sorted(shown), ["Blue Bay", "Blue Bay", "Blue Bay Falls"])

    def test_a_place_is_not_shown_again_on_a_later_day(self):
        self.spot("Lake view", 640)
        make("sight", "lake", "The lake", 640, 1.2)
        stops = [stop("Start", 0), stop("Middle", 645, nights=2), stop("End", 1000)]
        route = routing.Route(self.track, [0, 645 * KM, 1000 * KM])
        plan = itinerary.build(route, stops, prefs(pace=6, interests=["photos", "water"]))
        shown = [name for where in ("items", "extras") for names in self.names(plan, where) for name in names]
        self.assertEqual(shown, ["Lake view"])
        # The same goes for places that are only offered.
        self.spot("Lake from the east", 640, 1.2, 0.6, minutes=120)
        Place.objects.filter(name="Lake view").update(photo={"by": "Someone", "license": "CC0", "minutes": 120})
        plan = itinerary.build(route, stops, prefs(pace=6, interests=["photos"]))
        self.assertEqual([name for names in self.names(plan, "extras") for name in names], ["Lake view"])

    def test_only_famous_spots_are_worth_a_long_detour(self):
        self.spot("Famous", 200, 12, 0.8)
        self.spot("Found by itself", 400, 12, 0.45)
        self.spot("By the road", 600, 2, 0.45)
        shown = [name for where in ("items", "extras") for names in self.names(self.build(), where) for name in names]
        self.assertEqual(sorted(shown), ["By the road", "Famous"])

    def test_directions_go_to_the_shuttle_where_cars_are_not_allowed(self):
        self.spot("Closed road", 200, 3, park=[50.01, -117.3], park_name="Park and Ride")
        plan = self.build()
        with patch.object(routing, "road_access", side_effect=lambda near, spots: [(*spot, 5) for spot in spots]) as lookup:
            itinerary.add_road_access(self.track, plan, prefs())
        place = next(item for day in plan["days"] for item in day["items"] if item["name"] == "Closed road")
        self.assertNotIn((place["lat"], place["lon"]), lookup.call_args.args[1])
        self.assertEqual(itinerary.drive_to(self.track, plan, place), (50.01, -117.3))

    def test_routes_are_not_led_down_a_closed_road(self):
        self.spot("Closed road", 500, 30, 0.9, park=[50.01, -113.0])
        guide = routing.Route(self.track, [0, 1000 * KM])
        with patch.object(routing, "detours", side_effect=AssertionError("nothing to look up")):
            self.assertEqual(options._pick_vias([(50, -120), (50, -106)], guide, ["photo_spot"], 15_000), [])


class RoutingTests(TestCase):
    def test_long_trips_are_cut_into_allowed_pieces(self):
        guide = routing.Route(straight(4000, 40, lon=-120), [0, 4000 * KM])
        pieces = routing._pieces([(50, -120), (50, -64)], guide)
        self.assertGreater(len(pieces), 3)
        for a, b in zip(pieces, pieces[1:]):
            self.assertEqual(a[-1], b[0])
        for piece in pieces:
            self.assertLessEqual(haversine(*piece[0][:2], *piece[-1][:2]), routing.PIECE_M * 1.05)
        self.assertEqual([node[2] for piece in pieces for node in piece].count(routing.STOP), 2)

    def test_no_request_has_more_places_than_the_server_takes(self):
        guide = routing.Route(straight(900, 9), [0, 900 * KM])
        vias = [(50, -120 + n / 3, n * 20 * KM) for n in range(1, 30)]
        pieces = routing._pieces([(50, -120), (50, -107.4)], guide, vias)
        self.assertLessEqual(max(len(piece) for piece in pieces), 10)
        self.assertEqual(sum(len(piece) - 1 for piece in pieces), 30)

    def test_only_the_piece_with_a_toll_is_routed_again(self):
        guide = routing.Route(straight(1800, 18), [0, 1800 * KM])
        asked = []

        def answer(piece, auto):
            asked.append(len(piece))
            toll = len(asked) == 1
            part = {"length": 100, "time": 3600, "toll": toll}
            return [{"shape": encode([a[:2], b[:2]], 6), "maneuvers": [part]} for a, b in zip(piece, piece[1:])]

        with patch.object(routing, "_ask", side_effect=answer):
            route = routing.follow([(50, -120), (50, -94.8)], guide, tolls=False)
        self.assertEqual(asked[1], 2)  # the first piece again, without the guide's marks
        self.assertEqual(len(asked), 3)
        self.assertFalse(route.toll)
        self.assertEqual(len(route.stops), 2)

    def test_no_road_is_a_clear_answer(self):
        down = ServiceError("x", {"code": "NoRoute"})
        with patch.object(routing, "request_json", side_effect=down), self.assertRaisesMessage(ValueError, "No drivable road"):
            routing.osrm([(21.3, -157.8), (47.6, -122.3)])

    def test_road_access_asks_in_batches_and_spots_dead_ends(self):
        def table(service, points, params):
            ends = [{"location": [lon, lat], "distance": 7.4} for lat, lon in points]
            return {"durations": [[0, None, *[60] * (len(points) - 2)]], "destinations": ends}

        with patch.object(routing, "_osrm_get", side_effect=table) as asked:
            found = routing.road_access((50, -120), [(50 + n / 100, -119) for n in range(100)])
        self.assertEqual(asked.call_count, 2)
        self.assertEqual([len(found), found[0], found[1]], [100, None, (50.01, -119, 7)])

    def test_falls_back_to_one_engine_and_warns(self):
        guide = routing.Route(straight(), [0, 1000 * KM])
        with (
            patch.object(routing, "osrm", return_value=guide),
            patch.object(routing, "valhalla", side_effect=ServiceError("down")),
        ):
            found, notes = options.compare([stop("A", 0), stop("B", 1000)], prefs(avoid=["tolls"]))
        self.assertEqual([o["key"] for o in found], ["direct"])
        self.assertTrue(found[0]["recommended"])
        self.assertEqual(len(notes), 1)

    def test_priority_changes_the_recommendation(self):
        def option(key, seconds, quality, highway):
            return {"key": key, "duration_s": seconds, "quality": quality, "highway": highway, "sights": 5, "via": [], "gap_m": 0}

        for priority, best in (("quick", "direct"), ("scenic", "backroads")):
            found = [option("direct", 36000, 3, 0.95), option("backroads", 46000, 9, 0.2)]
            options._rank(found, prefs(priority=priority))
            self.assertEqual(found[0]["key"], best)
        found = [option("direct", 36000, 9, 0.2), option("backroads", 46000, 3, 0.9)]
        found[0]["gap_m"] = 500_000
        options._rank(found, prefs(priority="quick"))
        self.assertEqual(found[0]["key"], "backroads")


class PatienceTests(TestCase):
    """What happens when the map services are slow, busy or already gave the answer."""

    def setUp(self):
        cache.clear()
        self.guide = routing.Route(straight(), [0, 1000 * KM])
        self.legs = [{"shape": encode([(50, -120), (50, -106)], 6), "maneuvers": [{"length": 1000, "time": 36000}]}]

    def ask(self, *replies):
        with (
            patch.object(routing, "request_json", side_effect=replies) as asked,
            patch.object(routing, "_wait_for_turn"),
            patch.object(routing, "_slow_down") as slowed,
        ):
            try:
                return routing._ask([(50, -120, routing.STOP), (50, -106, routing.STOP)], {}), asked.call_count, slowed.call_count
            except ServiceError:
                return None, asked.call_count, slowed.call_count

    def test_a_busy_server_is_asked_again(self):
        busy, answer = ServiceError("busy", busy=True), {"trip": {"legs": self.legs}}
        self.assertEqual(self.ask(busy, answer), (self.legs, 2, 1))
        self.assertEqual(self.ask(busy, busy, busy, answer), (None, 3, 2))
        self.assertEqual(self.ask(ServiceError("no such road"), answer), (None, 1, 0))
        self.assertEqual(self.ask({"odd": 1}), (None, 1, 0))

    def test_a_route_survives_being_saved_exactly(self):
        route = routing.Route(Track(decode(encode([(50.123456, -120.1), (50.2, -119.7)], 6), 6), [[0, 0], [31234.56, 1801.7]]), [0, 31234.56], 0.31, True)
        again = routing.Route.unpack(route.pack())
        self.assertEqual((again.track.points, again.track.dist, again.track.marks), (route.track.points, route.track.dist, route.track.marks))
        self.assertEqual(again.to_json(), route.to_json())

    def compare(self, legs=None, **changes):
        with (
            patch.object(routing, "osrm", return_value=self.guide) as osrm,
            patch.object(routing, "_ask", side_effect=legs or (lambda piece, auto: self.legs * (len(piece) - 1))) as ask,
        ):
            found, notes = options.compare([stop("A", 0), stop("B", 1000)], prefs(**changes))
        return found, notes, osrm.call_count + ask.call_count

    def test_the_same_roads_are_only_looked_up_once(self):
        first, _, calls = self.compare()
        self.assertGreater(calls, 2)
        again, _, calls = self.compare()
        self.assertEqual((again, calls), (first, 0))
        self.assertEqual(self.compare(interests=["history"], hours=4)[2], 0)
        self.assertGreater(self.compare(avoid=["tolls"])[2], 0)

    def test_a_failed_lookup_is_not_remembered(self):
        found, _, _ = self.compare(Mock(side_effect=ServiceError("down")))
        self.assertEqual([o["key"] for o in found], ["direct"])
        self.assertGreater(self.compare()[2], 0)

    def test_after_too_long_it_goes_with_what_there_is(self):
        with patch.object(options, "PATIENCE_S", -1):
            found, _, calls = self.compare()
        self.assertEqual(([o["key"] for o in found], calls), (["direct"], 1))

    def test_a_cancelled_search_stops_asking(self):
        def slow(piece, auto):
            time.sleep(0.05)
            return self.legs * (len(piece) - 1)

        self.guide = routing.Route(straight(9000, 90, lon=-170), [0, 9000 * KM])
        with patch.object(routing, "osrm", return_value=self.guide), patch.object(routing, "_ask", side_effect=slow) as ask:
            steps = options.compare_steps([stop("A", 0), stop("B", 1000)], prefs(interests=[]))
            for _ in range(4):
                next(steps)
            steps.close()
            asked = ask.call_count
            time.sleep(0.2)
        self.assertLess(asked, 20)  # the whole trip takes 20 or more
        self.assertEqual(ask.call_count, asked)


class ConnectionTests(SimpleTestCase):
    def send(self, *replies):
        with patch.object(http.session, "request", side_effect=replies) as sent:
            try:
                return http.request_json("GET", "https://maps.example/"), sent.call_count
            except ServiceError as error:
                return error, sent.call_count

    def reply(self, status, data):
        return Mock(status_code=status, ok=status < 400, json=Mock(side_effect=data if isinstance(data, Exception) else None, return_value=data))

    def test_a_dropped_connection_is_tried_once_more(self):
        fine = self.reply(200, {"ok": 1})
        self.assertEqual(self.send(requests.ConnectionError(), fine), ({"ok": 1}, 2))
        with self.assertLogs("planner", "WARNING"):
            self.assertEqual(self.send(requests.ConnectionError(), requests.ConnectionError(), fine)[1], 2)
            for slow in (requests.ConnectTimeout(), requests.ReadTimeout()):
                self.assertEqual(self.send(slow, fine)[1], 1)  # waiting twice helps nobody

    def test_busy_is_told_apart_from_refused(self):
        with self.assertLogs("planner", "WARNING"):
            self.assertTrue(self.send(self.reply(429, {"error": "slow down"}))[0].busy)
            self.assertTrue(self.send(self.reply(502, ValueError("not JSON")))[0].busy)
            refused, _ = self.send(self.reply(400, {"code": "NoRoute"}))
        self.assertEqual((refused.busy, refused.data), (False, {"code": "NoRoute"}))


class LimitTests(TestCase):
    def test_every_use_counts_and_old_counts_are_cleaned_up(self):
        with self.assertNumQueries(1), patch.object(security.secrets, "randbelow", return_value=1):
            self.assertTrue(security.hit("x", "me", 2, 60))
        self.assertEqual([security.hit("x", who, 2, 60) for who in ("me", "me", "you")], [True, False, True])
        self.assertEqual([security.used_up("x", who, 2, 60) for who in ("me", "you", "new")], [True, False, False])
        Hits.objects.update(ends=1)
        with patch.object(security.secrets, "randbelow", return_value=0):
            security.hit("x", "new", 2, 60)
        self.assertEqual(Hits.objects.count(), 1)


class GeocodeTests(TestCase):
    def test_finding_nothing_is_soon_tried_again(self):
        cache.clear()
        place = {"properties": {"name": "Banff", "countrycode": "CA"}, "geometry": {"coordinates": [-115.5, 51.2]}}
        with patch.object(geocode, "request_json", return_value={"features": []}), patch.object(geocode, "EMPTY_S", 0):
            self.assertNotIn("86400", self.client.get("/api/places/?q=banff")["Cache-Control"])
        with patch.object(geocode, "request_json", return_value={"features": [place]}):
            self.assertIn("86400", self.client.get("/api/places/?q=banff")["Cache-Control"])

    def test_cities_win_and_other_countries_are_dropped(self):
        def feature(name, kind, country="CA", lat=49.3, lon=-123.1):
            info = {"name": name, "osm_value": kind, "countrycode": country, "state": "British Columbia", "country": "Canada"}
            return {"properties": info, "geometry": {"coordinates": [lon, lat]}}

        reply = {"features": [feature("Vancouver Island", "island"), feature("Vancouver", "city"), feature("Vancouver", "city", "FR")]}
        cache.clear()
        with patch.object(geocode, "request_json", return_value=reply):
            found = geocode.search("vancouver")
        self.assertEqual([p["name"] for p in found], ["Vancouver", "Vancouver Island"])
        self.assertEqual(found[0]["region"], "BC")

    def test_quebec_city_is_the_city(self):
        def feature(name, kind):
            info = {"name": name, "osm_value": kind, "countrycode": "CA", "state": "Quebec", "country": "Canada"}
            return {"properties": info, "geometry": {"coordinates": [-71.2, 46.8]}}

        cache.clear()
        replies = [{"features": [feature("Québec City Airport", "aerodrome")]}, {"features": [feature("Quebec", "state"), feature("Québec", "city")]}]
        with patch.object(geocode, "request_json", side_effect=replies):
            self.assertEqual(geocode.search("Quebec City")[0]["name"], "Québec")


class StopTests(TestCase):
    def test_bad_input_is_explained(self):
        for raw in (None, "x", [], [{"name": "A"}], [1, 2], [{"name": "A"}] * 13, [{"name": "A", "lat": 10, "lon": 10}, {"name": "B"}],
                    [{"name": "A", "lat": "x", "lon": 1}, {"name": "B"}], [{"name": "A"}, {"name": "B", "nights": "z"}]):  # fmt: skip
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                clean_stops(raw)

    def test_blank_rows_are_ignored(self):
        self.assertEqual(len(clean_stops([{"name": "A"}, {"name": " "}, {"name": "\x00"}, {"name": "B", "nights": 40}])), 2)

    def test_names_keep_their_letters_but_nothing_invisible(self):
        names = ["Trois-Rivières", " ᐃᖃᓗᐃᑦ\u00a0 NU ", "Ban\x00ff\ud800"]
        self.assertEqual([s["name"] for s in clean_stops([{"name": name} for name in names])], ["Trois-Rivières", "ᐃᖃᓗᐃᑦ NU", "Banff"])


def wiki_page(title, lat, lon, file, width=4000, height=3000):
    source = f"https://upload.wikimedia.org/wikipedia/commons/{file}?utm_source=x"
    return {"title": title, "coordinates": {"lat": lat, "lon": lon}, "originalimage": {"source": source, "width": width, "height": height}}


class CoverTests(TestCase):
    """The photo of where a trip ends."""

    def setUp(self):
        cache.clear()
        self.town = {"name": "Moab", "region": "UT", **at_km(500)}

    def find(self, *replies):
        with patch.object(cover, "request_json", side_effect=replies) as asked:
            found = cover.find(self.town)
        self.asked = [call.args[1].rsplit("/", 1)[1] for call in asked.call_args_list]
        return found

    def page(self, title="Moab, Utah", file="7/70/Moab%2C_Utah_downtown.jpg", km=503, **more):
        return wiki_page(title, *at_km(km).values(), file, **more)

    def test_the_town_comes_first(self):
        make("sight", "landmark", "Arch", 501, image="Arch.jpg", score=1)
        self.assertEqual(self.find(self.page()), {"image": "Moab, Utah downtown.jpg", "of": "Moab, Utah"})
        self.assertEqual(self.asked, ["Moab%2C_Utah"])
        cache.clear()
        resized = self.page(file="thumb/7/70/Moab_downtown.jpg/3840px-Moab_downtown.jpg")
        self.assertEqual(self.find(resized)["image"], "Moab downtown.jpg")

    def test_a_namesake_elsewhere_is_not_shown(self):
        self.assertEqual(self.find(None, self.page("Moab", km=900), {"type": "disambiguation"}), {})
        self.assertEqual(self.asked, ["Moab%2C_Utah", "Moab", "Moab_City"])

    def test_maps_flags_and_tall_pictures_give_way_to_a_sight_nearby(self):
        make("sight", "landmark", "Arch", 501, image="Arch.jpg", score=0.6)
        make("sight", "landmark", "Unseen", 501, score=1)
        make("sight", "landmark", "Too far", 600, image="Far.jpg", score=1)
        for page in (
            self.page(file="1/12/Map_of_Utah.jpg"), self.page(file="1/12/Flag.svg"), self.page(file="1/12/Moab_montage.jpg"),
            self.page(file="4/4e/Moab%2C_UT_-_municipal_building.jpg"),
            self.page(width=2000, height=3000), {**self.page(), "originalimage": {"source": "https://upload.wikimedia.org/wikipedia/en/1/12/A.jpg", "width": 9, "height": 5}},
        ):  # fmt: skip
            cache.clear()
            self.assertEqual(self.find(page), {"image": "Arch.jpg", "of": "Arch"})

    def test_when_wikipedia_is_busy_a_sight_stands_in_for_a_while(self):
        make("sight", "landmark", "Arch", 501, image="Arch.jpg", score=0.6)
        with patch.object(cache, "set", wraps=cache.set) as kept:
            self.assertEqual(self.find(ServiceError("busy"))["of"], "Arch")
        self.assertEqual(kept.call_args.args[2], cover.RETRY_S)

    def test_a_round_trip_shows_its_furthest_stop(self):
        a, b, c = stop("A", 0), stop("B", 700), stop("C", 300)
        self.assertEqual(cover.destination([a, b, c])["name"], "C")
        self.assertEqual(cover.destination([a, c, b, stop("A", 0)])["name"], "B")


class SiteTests(TestCase):
    def setUp(self):
        cache.clear()
        for km in (480, 500):
            make("stay", "hotel", f"Hotel {km}", km, city="Town")
        for km in range(50, 1000, 50):
            make("fuel", "gas", f"Fuel {km}", km)
        make("sight", "lake", "<b>Lake</b>", 200, 3)
        make("sight", "lake", "Other lake", 220, 3)
        self.route = routing.Route(straight(), [0, 1000 * KM], 0.9, engine="valhalla")
        wikipedia = patch.object(cover, "request_json", return_value=None)
        self.wikipedia = wikipedia.start()
        self.addCleanup(wikipedia.stop)

    def post(self, url, body, **more):
        return self.client.post(url, json.dumps(body), content_type="application/json", **more)

    def find(self, **changes):
        wanted = prefs(start_date=datetime.date.today().isoformat(), **changes)
        with patch.object(routing, "osrm", return_value=self.route), patch.object(routing, "valhalla", return_value=self.route):
            return self.post("/api/routes/", {"stops": [stop("A", 0), stop("B", 1000)], "prefs": wanted})

    def make_trip(self, **changes):
        token = self.find(**changes).json()["token"]
        with patch.object(routing, "road_access", side_effect=lambda near, spots: [(*spot, 5) for spot in spots]):
            reply = self.post("/api/trips/", {"token": token, "option": "direct"})
        self.assertEqual(reply.status_code, 200, reply.content)
        return Trip.objects.get(), reply.json()["url"]

    def test_plan_save_open_edit_delete(self):
        trip, url = self.make_trip()
        page = self.client.get(url)
        self.assertContains(page, "&lt;b&gt;Lake&lt;/b&gt;")
        self.assertNotContains(page, "<b>Lake</b>")
        self.assertContains(self.client.get("/trips/"), "A to B")
        self.assertContains(self.client.get("/trips/"), 'class="sketch"')
        day = next(d for d in trip.plan["days"] if any(i["kind"] == "sight" for i in d["items"]))
        sight = next(i for i in day["items"] if i["kind"] == "sight")
        change = {"action": "remove", "day": str(day["n"]), "place": str(sight["id"])}
        reply = self.post(url + "edit/", change)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(set(reply.json()["data"]), {"stops", "pins", "days"})
        self.assertEqual(self.post(url + "edit/", change).status_code, 400)
        self.assertEqual(self.post(url + "edit/", {"action": "remove"}).status_code, 400)
        self.assertRedirects(self.client.post(url + "delete/"), "/trips/")
        self.assertEqual(self.client.get(url).status_code, 404)

    def replan(self, trip, **changes):
        wanted = prefs(start_date=datetime.date.today().isoformat(), **changes)
        with patch.object(routing, "osrm", return_value=self.route), patch.object(routing, "valhalla", return_value=self.route):
            found = self.post("/api/routes/", {"stops": [stop("C", 0), stop("B", 1000)], "prefs": wanted}).json()
        with patch.object(routing, "road_access", side_effect=lambda near, spots: [(*spot, 5) for spot in spots]):
            return self.post("/api/trips/", {"token": found["token"], "option": "direct", "trip": trip})

    def test_a_saved_trip_can_be_edited_and_keeps_its_link(self):
        trip, url = self.make_trip(avoid=["tolls"], pace=4)
        page = self.client.get(url)
        self.assertContains(page, f"/plan/?trip={trip.slug}")
        page = self.client.get("/plan/", {"trip": trip.slug})
        self.assertContains(page, "Update my trip")
        editing = page.context["editing"]
        self.assertEqual([s["name"] for s in editing["stops"]], ["A", "B"])
        self.assertEqual((editing["prefs"]["avoid"], editing["prefs"]["pace"]), (["tolls"], 4))
        self.assertNotIn("option", editing["prefs"])  # only what the form has a field for
        self.assertEqual(self.replan(trip.slug).json()["url"], url)
        new = Trip.objects.get()
        self.assertEqual((new.title, new.owner, new.prefs["avoid"]), ("C to B", trip.owner, []))
        self.assertGreater(new.updated_at, trip.updated_at)
        self.assertNotEqual(self.replan(None).json()["url"], url)
        self.assertEqual(Trip.objects.count(), 2)

    def test_only_the_owner_can_edit_a_route(self):
        trip, url = self.make_trip()
        self.client.cookies.clear()
        self.assertNotContains(self.client.get(url), "/plan/?trip=")
        self.assertRedirects(self.client.get("/plan/", {"trip": trip.slug}), url)
        self.assertEqual(self.client.get("/plan/", {"trip": "nope"}).status_code, 404)
        self.assertEqual(self.replan(trip.slug).status_code, 403)
        self.assertEqual(self.replan("nope").status_code, 404)
        self.assertEqual(Trip.objects.get().title, "A to B")

    def test_the_panel_shows_where_the_trip_ends(self):
        _, url = self.make_trip()
        self.assertNotContains(self.client.get(url), 'class="arrival"')  # nothing known: the drawn landscape stays
        cache.clear()
        end = at_km(1000)
        self.wikipedia.side_effect = [None, wiki_page("B <town>", end["lat"], end["lon"], "7/70/B%2C_the_town.jpg")]
        page = self.client.get(url)
        self.assertContains(page, "Special:FilePath/B%2C%20the%20town.jpg?width=960")
        self.assertContains(page, "B &lt;town&gt;")
        self.wikipedia.side_effect = AssertionError("remembered")
        self.assertContains(self.client.get(url), 'class="arrival"')

    def test_website_links_do_not_say_where_the_visitor_came_from(self):
        # Marriott's firewall refused the first visit from our pages, and let the second one in
        Place.objects.filter(kind="stay").update(website="https://hotel.example/")
        Place.objects.filter(kind="sight").update(website="https://lake.example/")
        _, url = self.make_trip()
        links = re.findall(r'<a [^>]*aria-label="Website of [^>]*>', self.client.get(url).content.decode())
        for site in ("https://hotel.example/", "https://lake.example/"):
            self.assertTrue(any(site in link for link in links), site)
        for link in links:
            self.assertIn("noreferrer", link)

    def test_a_photo_spot_shows_its_picture_credit_and_tips(self):
        make(
            "sight", "photo_spot", "Lake <view>", 300, 1, 0.8, image="A lake.jpg",
            photo={
                "by": "<i>Ann</i>", "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0",
                "people": 36, "in": "Shuttle <b>only</b>", "care": "Steep drop", "tag": "lakeview", "checked": "2026-12-24",
                "source": {"name": "Parks", "url": "https://parks.example/lake"},
            },
        )  # fmt: skip
        options = self.find(interests=["photos"]).json()["options"]
        self.assertEqual((options[0]["photos"], options[0]["sights"]), (1, 0))
        trip, url = self.make_trip(interests=["photos"])
        page = self.client.get(url)
        for text in (
            "Lake &lt;view&gt;", "Photo: &lt;i&gt;Ann&lt;/i&gt;", "https://creativecommons.org/licenses/by/4.0", "Shuttle &lt;b&gt;only&lt;/b&gt;",
            "Steep drop", "https://www.instagram.com/explore/tags/lakeview/", "https://parks.example/lake", "checked December 2026", "36 people",
        ):  # fmt: skip
            self.assertContains(page, text)
        self.assertNotContains(page, "Best time")  # nothing is said about what we do not know
        self.assertNotContains(page, "We have not checked access")
        self.assertIn("A%20lake.jpg?width=120", next(pin["photo"] for pin in page.context["data"]["pins"] if "photo" in pin))
        self.assertNotIn("instagram.com", page["Content-Security-Policy"])  # only a link, nothing is loaded from there

    def test_trips_saved_before_photo_spots_still_open_and_change(self):
        trip, url = self.make_trip()
        for day in trip.plan["days"]:
            for place in [*day["items"], *day["extras"], *day["stay_options"], *([day["stay"]] if day["stay"] else [])]:
                place.pop("photo", None)
        trip.save()
        self.assertEqual(self.client.get(url).status_code, 200)
        day = next(d for d in trip.plan["days"] if any(i["kind"] == "sight" for i in d["items"]))
        sight = next(i for i in day["items"] if i["kind"] == "sight")
        for action in ("remove", "add"):
            self.assertEqual(self.post(url + "edit/", {"action": action, "day": day["n"], "place": sight["id"]}).status_code, 200)

    def test_a_failed_road_lookup_does_not_lose_the_trip(self):
        token = self.find().json()["token"]
        with patch.object(routing, "road_access", side_effect=ServiceError("down")):
            reply = self.post("/api/trips/", {"token": token, "option": "direct"})
        self.assertContains(self.client.get(reply.json()["url"]), "google.com/maps/dir")

    def stream(self, **patches):
        body = {"stops": [stop("A", 0), stop("B", 1000)], "prefs": prefs(start_date=datetime.date.today().isoformat())}
        with patch.object(routing, "osrm", **patches), patch.object(routing, "valhalla", return_value=self.route):
            reply = self.post("/api/routes/", body, headers={"accept": "application/x-ndjson, application/json"})
            return [json.loads(line) for line in reply.streaming_content]

    def test_progress_is_streamed_and_ends_with_the_routes(self):
        *steps, last = self.stream(return_value=self.route)
        shares = [step["progress"] for step in steps]
        self.assertGreater(len(shares), 4)
        self.assertEqual(shares, sorted(shares))
        self.assertLessEqual(shares[-1], 1)
        self.assertEqual(last["done"]["options"][0]["key"], "direct")
        self.assertIn("token", last["done"])

    def test_problems_while_streaming_are_explained(self):
        self.assertEqual(self.stream(side_effect=routing.NoRoad("No road."))[-1], {"error": "No road."})
        self.assertEqual(self.stream(side_effect=ServiceError("Down."))[-1], {"error": "Down."})
        with self.assertLogs("planner", "ERROR"):
            self.assertIn("went wrong", self.stream(side_effect=RuntimeError("secret detail"))[-1]["error"])

    def test_google_links_keep_the_rules_of_the_trip(self):
        _, url = self.make_trip(avoid=["tolls", "ferries"])
        page = self.client.get(url).content.decode()
        self.assertIn("avoid=ferries%2Ctolls", page)
        self.assertIn("Whole day in Google Maps", page)

    def test_a_day_with_many_stops_gets_several_google_links(self):
        trip, url = self.make_trip()
        day = trip.plan["days"][0]
        item = day["items"][0]
        day["items"] = [{**item, "id": 1000 + n, "lat": 50 + n / 1000} for n in range(12)]
        trip.save()
        links = [link for link in views._trip_context(self.client.get(url).wsgi_request, trip)["days"][0]["maps_urls"]]
        self.assertEqual([link.count("%7C") + 1 for link in links], [9, 2])
        self.assertContains(self.client.get(url), "part 1")

    def test_the_units_switch_wins_over_the_saved_units(self):
        _, url = self.make_trip(range_km=150)
        self.assertContains(self.client.get(url), "1,000 km")
        self.client.cookies["rq_units"] = "mi"
        for page in (url, "/trips/"):
            self.assertContains(self.client.get(page), '<data class="distance" value="1000000">621 mi</data>')
        self.client.cookies["rq_units"] = "<script>"
        self.assertContains(self.client.get(url), "1,000 km")

    def test_strangers_can_read_but_not_change(self):
        _, url = self.make_trip()
        self.client.cookies.clear()
        self.assertNotContains(self.client.get(url), "data-action")
        self.assertEqual(self.post(url + "edit/", {"action": "remove", "day": 1, "place": 1}).status_code, 403)
        self.assertEqual(self.client.post(url + "delete/").status_code, 404)
        self.assertEqual(Trip.objects.count(), 1)

    def test_forged_owner_cookie_is_rejected(self):
        trip, url = self.make_trip()
        self.client.cookies["rq_owner"] = trip.owner
        self.assertEqual(self.post(url + "edit/", {"action": "remove", "day": 1, "place": 1}).status_code, 403)

    def test_the_old_address_leads_to_the_new_one_without_saying_who_someone_is(self):
        old = {"HTTP_HOST": "old.example"}
        with self.settings(OLD_HOSTS=["old.example"], SITE_HOST="new.example", ALLOWED_HOSTS=["old.example", "testserver"]):
            self.make_trip()  # so there is a cookie that must stay behind
            for path in ("/", "/trips/?x=1", "/plan/?a=1&b=2"):
                reply = self.client.get(path, **old)
                self.assertEqual((reply.status_code, reply["Location"]), (302, f"https://new.example{path}"))
                self.assertNotIn("rq_owner", reply.cookies)
            self.assertTrue(self.client.get("//elsewhere.example/", **old)["Location"].startswith("https://new.example/"))
            self.assertEqual(self.client.get("/api/places/?q=", **old).status_code, 200)
        self.assertEqual(self.client.get("/moving/?pass=x").status_code, 404)

    def test_one_browser_can_keep_a_limited_number_of_trips(self):
        trip, _ = self.make_trip()
        with patch.object(views, "MAX_TRIPS", 1):
            token = self.find().json()["token"]
            full = self.post("/api/trips/", {"token": token, "option": "direct"})
            self.assertContains(full, "delete it first", status_code=409)
            self.assertEqual(self.replan(trip.slug).status_code, 200)  # changing one still works
            self.client.cookies.clear()
            self.assertEqual(self.post("/api/trips/", {"token": token, "option": "direct"}).status_code, 200)
        self.assertEqual(Trip.objects.count(), 2)

    def test_nothing_is_saved_once_the_room_for_trips_is_used_up(self):
        token = self.find().json()["token"]
        with patch.object(views, "trips_mb", return_value=views.MAX_TRIPS_MB + 1), self.assertLogs("planner", "ERROR"):
            reply = self.post("/api/trips/", {"token": token, "option": "direct"})
        self.assertContains(reply, "no room", status_code=503)
        self.assertEqual(Trip.objects.count(), 0)

    def test_saving_is_limited_by_the_day_too(self):
        now = time.time() // 86400 * 86400
        with patch.object(security.time, "time") as clock:
            for hour, expected in ((0, {410}), (1, {410}), (2, {410, 429}), (24, {410})):
                clock.return_value = now + hour * 3600
                replies = [self.post("/api/trips/", {"token": "old"}) for _ in range(40)]
                self.assertEqual({reply.status_code for reply in replies}, expected, hour)
                if 429 in expected:
                    self.assertContains(replies[-1], "tomorrow", status_code=429)

    def test_odd_input_gets_an_answer_instead_of_an_error_page(self):
        endless = '{"stops": [{"name": "A", "lat": 50, "lon": -120}, {"name": "B", "lat": 51, "lon": -120, "nights": %s}]}'
        for body in (endless % "Infinity", endless % "1e999", endless % "NaN", "[" * 100_000):
            with self.subTest(body=body[-20:]):
                self.assertEqual(self.client.post("/api/routes/", body, content_type="application/json").status_code, 400)
        _, url = self.make_trip()
        self.assertEqual(self.client.post(url + "edit/", '{"day": Infinity, "place": 1}', content_type="application/json").status_code, 400)
        # Postgres refuses these characters, so they must never get that far.
        with patch.object(views.cache, "get", return_value=None) as get:
            self.assertEqual(self.post("/api/trips/", {"token": "a\x00\ud800b"}).status_code, 410)
        get.assert_called_once_with("routes:ab")
        with patch.object(views, "get_object_or_404", side_effect=views.Http404) as find:
            self.assertEqual(self.client.get("/plan/?trip=a%00b").status_code, 404)
        self.assertEqual(find.call_args.kwargs, {"slug": "ab"})

    def test_bad_requests(self):
        self.assertEqual(self.client.post("/api/routes/", "nope", content_type="application/json").status_code, 400)
        self.assertEqual(self.post("/api/routes/", {"stops": [stop("A", 0), stop("B", 9)], "prefs": {}}).status_code, 400)
        self.assertEqual(self.find(stay=[]).status_code, 400)
        self.assertEqual(self.find(hours=99).status_code, 400)
        self.assertEqual(self.post("/api/trips/", {"token": "old", "option": "direct"}).status_code, 410)
        self.assertEqual(self.client.get("/api/routes/").status_code, 405)

    def test_requests_are_limited(self):
        with patch("planner.services.geocode.search", return_value=[]):
            codes = {self.client.get("/api/places/?q=ab").status_code for _ in range(401)}
        self.assertEqual(codes, {200, 429})

    def test_security_headers(self):
        reply = self.client.get("/")
        self.assertIn("default-src 'self'", reply["Content-Security-Policy"])
        self.assertEqual(reply["X-Frame-Options"], "DENY")

    def test_scripts_are_files_and_admin_visits_are_not_counted(self):
        counter = "/_vercel/insights/script.js"
        for path in ("/", "/plan/", "/classics/", "/trips/", "/admin/login/"):
            with self.subTest(path=path):
                page = self.client.get(path).content.decode()
                for tag in re.findall(r"<script\b[^>]*>", page):
                    self.assertTrue("src=" in tag or "application/json" in tag, tag)  # the browser blocks inline scripts
                self.assertEqual(counter in page, not path.startswith("/admin/"))
                if counter in page:  # the part that removes private details has to run first
                    self.assertLess(page.index("planner/analytics"), page.index(counter))


class ClassicTripTests(TestCase):
    def test_every_trip_can_be_planned(self):
        trips = classics.listed()
        self.assertGreater(len(trips), 30)
        self.assertEqual(len({trip["slug"] for trip in trips}), len(trips))
        for trip in trips:
            with self.subTest(trip=trip["slug"]):
                self.assertEqual(len(clean_stops(trip["stops"])), len(trip["stops"]))
                self.assertTrue(any(proof["kind"] == "official" for proof in trip["proof"]))
                self.assertTrue(all(proof["url"].startswith("https://") for proof in trip["proof"]))
                for a, b in zip(trip["stops"], trip["stops"][1:]):
                    self.assertGreater(haversine(a["lat"], a["lon"], b["lat"], b["lon"]), 500)

    def test_the_list_can_be_narrowed_to_a_country(self):
        everything, canada, usa = (len(classics.listed(key)) for key in ("", "canada", "usa"))
        self.assertTrue(0 < canada < everything and 0 < usa < everything)
        self.assertGreater(canada + usa, everything)  # some cross the border
        self.assertContains(self.client.get("/classics/?in=canada"), "Cabot Trail")
        self.assertNotContains(self.client.get("/classics/?in=canada"), "Natchez Trace")
        self.assertEqual(self.client.get("/classics/?in=<script>").status_code, 200)

    def test_a_trip_opens_in_the_planner(self):
        self.assertContains(self.client.get("/plan/?classic=cabot-trail"), "Baddeck")
        self.assertNotContains(self.client.get("/plan/?classic=nowhere"), "classic-trip")
        self.assertRedirects(self.client.get("/?classic=cabot-trail"), "/plan/?classic=cabot-trail")  # links from before

    def test_the_list_can_be_narrowed_to_a_landscape(self):
        for trip in classics.listed():
            with self.subTest(trip=trip["slug"]):
                self.assertTrue(trip["landscape"])
                self.assertLessEqual(set(trip["landscape"]), set(classics.LANDSCAPES))
        self.assertContains(self.client.get("/classics/?land=desert"), "Mighty 5")
        self.assertNotContains(self.client.get("/classics/?land=desert"), "Cabot Trail")
        self.assertContains(self.client.get("/classics/?land=desert&in=canada"), "No classic trip fits")

    def test_the_homepage_shows_its_favourites(self):
        self.assertEqual(len(classics.favourites()), len(classics.FAVOURITES))
        self.assertEqual(self.client.head("/").status_code, 200)  # uptime checks ask this way
        page = self.client.get("/")
        for trip in classics.favourites():
            self.assertContains(page, f"/plan/?classic={trip['slug']}")


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])  # quick, for tests only
class AdminTests(TestCase):
    def setUp(self):
        cache.clear()
        get_user_model().objects.create_superuser("boss", password="a-long-Password-1")

    def login(self, password):
        return self.client.post("/admin/login/?next=/admin/", {"username": "boss", "password": password, "next": "/admin/"})

    def test_admin_needs_a_login_and_shows_the_overview(self):
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        self.assertRedirects(self.login("a-long-Password-1"), "/admin/")
        self.assertContains(self.client.get("/admin/"), "Trips this week")
        for page in ("planner/trip/", "planner/place/", "planner/place/add/", "auth/user/"):
            self.assertEqual(self.client.get(f"/admin/{page}").status_code, 200, page)

    def test_repeated_failures_lock_the_login(self):
        for _ in range(10):
            self.assertContains(self.login("wrong"), "correct username and password")
        self.assertContains(self.login("a-long-Password-1"), "Too many failed logins")
