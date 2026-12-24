# Mapwagon

A road trip planner. Add your stops, choose what you like, and Mapwagon compares routes and builds a day-by-day plan with sights, places to sleep and fuel.

- **Several destinations**, with nights at each one: drag them into order, or let Mapwagon find the shortest one
- **Route choices** (direct, sightseeing, back roads) ranked by your filters, with a reason for the top pick
- **Classic trips**: well-known drives in both countries, each checked against outside sources, ready to open and change
- **Fuel that makes sense**: gas cars drive until nearly empty, electric cars charge little and often, and side trips count
- **Photo spots**: places by the road where many different people take pictures, with an example photo, fees, best time, crowds and dangers
- **Filters** for interests, pace, detour distance, kinds of stay, gas or electric, range, and avoiding highways, tolls or ferries
- **An editable itinerary**: change the stops and route again, swap hotels, add or remove sights, open a day in Google Maps, print it or share the link
- **A map** in natural colours, with satellite pictures and mountains in 3D
- **An admin area** at `/admin/` with login throttling

Covers Canada and the United States. No API keys are needed.

## Run it locally

Needs Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```sh
uv venv && uv pip install -r pyproject.toml
.venv/bin/python manage.py prepare_release   # create the tables (SQLite)
.venv/bin/python manage.py load_places       # about 310,000 places, 30 seconds
.venv/bin/python manage.py createsuperuser   # for /admin/
.venv/bin/python manage.py runserver
```

Tests: `.venv/bin/python manage.py test --parallel`

## Deploy to Vercel

Vercel detects Django by itself. The project needs two settings: `SECRET_KEY`, and `DATABASE_URL` for a Postgres database. Production builds run the migrations. Load the places once from your own machine:

```sh
vercel env run -e production -- .venv/bin/python manage.py load_places
```

Changes reach `main` through a pull request, which can only be merged once the tests have passed on GitHub Actions. Vercel then puts `main` live by itself, and gives each pull request its own preview. To deploy by hand, run `vercel deploy --prod`.

Visits are counted with Vercel Web Analytics, without cookies. `analytics.js` first removes the places people typed and the private part of a trip's address, and admin pages are not counted.

## How it works

| Part | Where |
|---|---|
| Route options and ranking | `planner/services/options.py` |
| Routing engines | `planner/services/routing.py` |
| Days, stays, fuel, sights, timing | `planner/services/itinerary.py` |
| Photo of the destination on a trip | `planner/services/cover.py` |
| Filter meanings and visit lengths | `planner/services/catalog.py` |
| Classic trips shown on the site | `planner/road_trips.json`, made by `scripts/build_trips.py` |
| Refresh the places dataset | `scripts/build_places.py` |
| Photo spots | `data/photo_spots.json`, made by `scripts/build_photo_spots.py` |
| The landscape drawings in `planner/static/planner/art/` | `scripts/build_art.py` |
| Map colours | `lush` in `planner/static/planner/common.js` |

Stays, fuel and sights come from the project's own database, so a plan only depends on outside services for search, routing and map tiles.

`/api/routes/` answers with plain JSON, or with one JSON object per line and the progress so far when the page asks for `application/x-ndjson`. That progress moves the car on the loading page.

## Design

Park signs meet road signs: titles are set in National Park (after the carved signs in US parks), text in Overpass (after highway signs). In an itinerary, green is a place on the route, brown a sight and blue a service. Nothing on the site moves on a timer: things move when someone scrolls, points or picks something, or when the search makes progress.

## Adding a classic trip

Write the trip in `data/road_trips.toml`, with its `landscape` for the scenery filter, then run `python scripts/build_trips.py --work /some/folder`. A trip is only published when all four checks pass:

1. **Recognised**: it is on the US Department of Transportation's list of America's Byways, or a government or tourism board has a page that names it.
2. **Done**: at least 10 different people have put photos taken there on Wikimedia Commons.
3. **Liked**: its Wikipedia article had at least 5,000 readers in the last year and exists in two or more languages.
4. **Drivable**: the road router can drive it from start to end without long detours, and the trip follows at least a quarter of the byway it is named after. If it doesn't, add stops on the road itself: the router otherwise takes the motorway.

Run it in summer to see every trip. The North Cascades Highway, for one, is closed in winter, so the Cascade Loop fails the last check then.

Good places to find more: the [America's Byways list](https://fhwaapps.fhwa.dot.gov/bywaysp) (184 roads), [Wikivoyage's North American itineraries](https://en.wikivoyage.org/wiki/Category:North_America_itineraries) (written by travellers), [Parks Canada's scenic drives](https://parks.canada.ca/voyage-travel/experiences/panoramique-scenic), and the road trip pages of provincial and state tourism boards.

## Photo spots

Popular means that many ordinary people take photos there. `scripts/build_photo_spots.py` counts the different people with photos on Wikimedia Commons within 300 m of a spot (1 km for a famous place that is larger), so one person with 500 photos counts once. A spot needs at least five people.

- **Famous spots** are written by hand in `data/photo_spots.toml`: where to stand, the best time, fees, crowds and dangers, with quotes from the official pages. The script reads each page again and leaves a spot out when its page no longer says so.
  Spots that take longer than 45 minutes are offered under "More to see" but not planned by themselves.
- **All other spots** are places where many cameras stood, named after a viewpoint or sight on the map. They only show facts the map data has, such as the park they are in or a cliff close by, and the site says that nobody checked the access. City centres are left out: people photograph statues and offices there.

Look at the photos after each run. When one does not show the place, name a better Commons file in `data/photo_spots.toml`: `image` for a famous spot, `[pictures]` for any other.

Run `python scripts/build_photo_spots.py --work /some/folder`, then `manage.py load_places`. The first run takes about an hour, because Wikimedia answers about ten lookups a minute. Answers are kept in the work folder, so a run that stops carries on where it was. Run it again every few months: fees and rules change.

Instagram does not share locations, so it is only a link to the hashtag of each famous spot.

## Data and services

Places: [Overture Maps](https://overturemaps.org) (CDLA Permissive 2.0), [Wikidata](https://www.wikidata.org) (CC0), US Department of Energy station list. Photos: Wikimedia Commons, credited on each photo's page and below each photo spot. Entrance fees of US national parks: National Park Service. Roads and search: OpenStreetMap data through OSRM, Valhalla (FOSSGIS) and Photon (komoot). Map: OpenFreeMap. Satellite pictures: Sentinel-2 cloudless 2016 by EOX. Heights: Terrain Tiles on AWS. These public servers are for light use; set `OSRM_URLS`, `VALHALLA_URL` and `PHOTON_URL` to use your own if the site gets busy.

## Credits

A rebuild of the original [RoadQuest](https://github.com/m1lun/RoadQuest) team project.
