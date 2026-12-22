# RoadQuest

A road trip planner. Add your stops, choose what you like, and RoadQuest compares routes and builds a day-by-day plan with sights, places to sleep and fuel.

- **Several destinations**, with nights at each one, and an option to put them in the shortest order
- **Route choices** (direct, sightseeing, back roads) ranked by your filters, with a reason for the top pick
- **Filters** for interests, pace, detour distance, kinds of stay, gas or electric, range, and avoiding highways, tolls or ferries
- **An editable itinerary**: swap hotels, add or remove sights, open a day in Google Maps, print it or share the link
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

Every push to `main` goes live by itself: GitHub Actions runs the tests, then a timer on the home server deploys the tested commit. To deploy by hand, run `vercel deploy --prod`.

## How it works

| Part | Where |
|---|---|
| Route options and ranking | `planner/services/options.py` |
| Routing engines | `planner/services/routing.py` |
| Days, stays, fuel, sights, timing | `planner/services/itinerary.py` |
| Filter meanings and visit lengths | `planner/services/catalog.py` |
| Refresh the places dataset | `scripts/build_places.py` |

Stays, fuel and sights come from the project's own database, so a plan only depends on outside services for search, routing and map tiles.

## Data and services

Places: [Overture Maps](https://overturemaps.org) (CDLA Permissive 2.0), [Wikidata](https://www.wikidata.org) (CC0), US Department of Energy station list. Photos: Wikimedia Commons, credited on each photo's page. Roads and search: OpenStreetMap data through OSRM, Valhalla (FOSSGIS) and Photon (komoot). Map: OpenFreeMap. These public servers are for light use; set `OSRM_URLS`, `VALHALLA_URL` and `PHOTON_URL` to use your own if the site gets busy.

## Credits

A rebuild of the original [RoadQuest](https://github.com/m1lun/RoadQuest) team project.
