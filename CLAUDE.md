# Mapwagon

Called RoadQuest until 2026-12-23. The Neon database keeps the old name, and `~/diy-projects/RoadQuest` is only a link to this folder.

Django 6.1 road trip planner on Vercel (Hobby, region `pdx1`) with Neon Postgres. No API keys. Live at https://mapwagon.vercel.app.

- Two separate databases: the live site uses Neon. Running it on this computer uses the file `db.sqlite3` (not in git), so local trips and changes never reach the live site.
- Run: `.venv/bin/python manage.py runserver`. Tests: `.venv/bin/python manage.py test --parallel 6` (about 2 s, no network).
- Dependencies live in `pyproject.toml` only. Install with `uv pip install --python .venv/bin/python -r pyproject.toml`.
- `manage.py prepare_release` runs migrations and creates the cache table. Vercel runs it on production builds only.
- `manage.py load_places` replaces all of `planner_place` from `data/places.csv.gz`. Trips keep their own copy of each place, so reloading never breaks a saved trip.
- Photo spots: edit `data/photo_spots.toml`, run `scripts/build_photo_spots.py`, then `load_places`; never edit `photo_spots.json` by hand.
- `data/` is excluded from the deployment by `.vercelignore`.
- **`main` goes live by itself**: Vercel is connected to the GitHub repo (since 2026-12-24) and deploys every merge. The ruleset "GUH" blocks direct pushes, so open a pull request; it can be merged once the `test` check passes on an up-to-date branch, no approval needed. By hand: `vercel deploy --prod --yes`. The old `mapwagon-deploy.timer` on the home server is off; turning it on would deploy everything twice.

## Things that are easy to break
- Keep the old address `roadquest-eight.vercel.app` on the Vercel project. It sends visitors to the same page on the new one (`planner/moving.py`). Never put who someone is in that link: it did so until 2026-12-24, and it let a stranger share their identity with whoever opened it.
- Road results are kept in the cache for a day under `road1:` keys. Raise that number in `routing.key_for` when routes are worked out differently, or old ones keep showing up.
- In `options.compare_steps`, only the main thread may use the database or cache. The worker threads would open connections that nobody closes.
- Rate limits are counted in the table `planner_hits` with one SQL statement (`security.hit`), not in the cache, so requests at the same moment all count.
- The job in `.github/workflows/test.yml` must stay named `test`: the ruleset on `main` waits for a check with that name, so nothing could be merged without it.
- Time estimates from OSRM and Valhalla differ by about 15%, so never compare routes from different engines. OSRM picks the fast road, Valhalla follows it (`routing.follow`). Left alone, Valhalla sometimes misses the obvious road (Vancouver to Banff came out 2 h too long).
- Valhalla's public server: 1 request per second, about 1,500 km per request (`PIECE_M`).
- Do not use the public Overpass servers for live requests: all four failed at once when tested on 2026-12-22.
- The Content Security Policy in `settings.py` lists every outside host the browser may use. New image or tile hosts must be added there. No inline scripts or styles, so do not paste in Vercel's analytics snippet: `analytics.js` replaces it, and removes typed places and trip links before a visit is counted.
- Static files use Django's manifest storage: `static import` between scripts would not be rewritten, so the map library is loaded with `import()` from a URL in the page.
- Design: colours follow road signs (green directions, brown sights, blue services, yellow centre line). Typeface is Overpass, self-hosted.
