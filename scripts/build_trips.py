"""Check data/road_trips.toml against outside sources and write planner/road_trips.json.

  python scripts/build_trips.py --work /some/folder

A trip is only published when all four hold:

  recognised  it is on the US DOT list of America's Byways, or a government or
              tourism board has a page that opens and names the drive
  done        at least MIN_PHOTOGRAPHERS different people have put photos taken
              there on Wikimedia Commons
  liked       its Wikipedia article had MIN_READERS readers in the last year and
              exists in at least two languages
  drivable    the road router can drive it from start to end without long detours,
              and it follows at least MIN_FOLLOWED of the byway it is named after

A road that is closed for the winter fails the last check, so run this in summer to
see every trip.

Answers are kept in --work and reused on the next run. Delete the folder to refresh.
Needs: pip install requests. The first run takes several minutes, because all Wikimedia
sites share one request limit. It can be stopped and started again.
"""

import argparse
import datetime
import html
import json
import math
import re
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "data" / "road_trips.toml"
OUT = ROOT / "planner" / "road_trips.json"  # not in a folder called data: .vercelignore drops those
AGENT = {"User-Agent": "roadtrip-planner/1.0"}
BYWAYS = "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/FHWA_ScenicByways_08042026_gdb/FeatureServer/0/query"
BYWAY_LIST = "https://fhwaapps.fhwa.dot.gov/bywaysp"
MIN_PHOTOGRAPHERS = 10
MIN_READERS = 5_000
MIN_FOLLOWED = 0.25  # the Great River Road runs along both banks, so half is the most there
MAX_DETOUR = 3.5  # times the straight line, for legs over MIN_DETOUR_M
MIN_DETOUR_M = 250_000
MIN_SPEED = 20 / 3.6  # slower than any ferry crossing here: a stop lies on a track
REGIONS = {
    "AB": "Alberta", "BC": "British Columbia", "AK": "Alaska", "AZ": "Arizona", "CA": "California", "CO": "Colorado",
    "FL": "Florida", "IA": "Iowa", "IL": "Illinois", "ME": "Maine", "MN": "Minnesota", "MO": "Missouri", "MS": "Mississippi",
    "MT": "Montana", "NC": "North Carolina", "NH": "New Hampshire", "NM": "New Mexico", "NS": "Nova Scotia", "NV": "Nevada",
    "OK": "Oklahoma", "OR": "Oregon", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VA": "Virginia",
    "WA": "Washington", "WI": "Wisconsin",
}  # fmt: skip


WIKIMEDIA_GAP_S = 1.5
_wikimedia = threading.Lock()  # one request at a time over all of its sites


class Store:
    """JSON answers on disk, one file per question asked."""

    def __init__(self, folder, name):
        self.path = folder / f"{name}.json"
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.session = requests.Session()
        self.session.headers.update(AGENT)

    def get(self, key, url, pick, **params):
        if key not in self.data:
            shared = _wikimedia if "wiki" in url.split("/")[2] else threading.Lock()
            with shared:
                for _ in range(6):
                    reply = self.session.get(url, params=params, timeout=30)
                    time.sleep(WIKIMEDIA_GAP_S)
                    busy = reply.content.startswith(b'{"error"')  # Wikimedia says so with an ordinary status
                    if reply.status_code != 429 and reply.status_code < 500 and not busy:
                        break
                    time.sleep(min(90, int(reply.headers.get("Retry-After") or 5)))
            if reply.status_code != 404:  # an article nobody read has no page of numbers
                reply.raise_for_status()
            if busy:
                raise requests.HTTPError(reply.text[:300])
            self.data[key] = pick(reply)
            self.path.write_text(json.dumps(self.data))
        return self.data[key]


def page_of(stop):
    """The Wikipedia page that says where a stop is, or None when the file gives coordinates."""
    if len(stop) < 4:
        return f"{stop[0]}, {REGIONS[stop[1]]}"
    return None if isinstance(stop[3], list) else stop[3]


def chunks(items, size):
    items = sorted(items)
    return [items[i : i + size] for i in range(0, len(items), size)]


def coordinates(trips, work):
    """Where each stop is, from Wikipedia."""
    store, found = Store(work, "coordinates"), {}
    for batch in chunks({page_of(stop) for trip in trips for stop in trip["stops"]} - {None}, 40):

        def pick(reply):
            query = reply.json()["query"]
            names = {row["to"]: row["from"] for row in query.get("normalized", [])}
            sources = {}
            for row in query.get("redirects", []):
                sources.setdefault(row["to"], []).append(names.get(row["from"], row["from"]))
            out = {}
            for page in query["pages"].values():
                if "coordinates" in page:
                    at = [round(page["coordinates"][0][axis], 5) for axis in ("lat", "lon")]
                    for name in {page["title"], names.get(page["title"], page["title"]), *sources.get(page["title"], [])}:
                        out[name] = at
            return out

        found |= store.get(
            "|".join(batch), "https://en.wikipedia.org/w/api.php", pick,
            action="query", prop="coordinates", colimit=500, redirects=1, titles="|".join(batch), format="json",
        )  # fmt: skip
    return found


def interest(trips, work):
    """Readers in the last twelve months, languages and lead photo of each Wikipedia article."""
    store, found = Store(work, "interest"), {}
    last = datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
    first = (last.replace(day=1) - datetime.timedelta(days=334)).replace(day=1)
    asked = sorted({trip["wiki"] for trip in trips})
    moved = {}  # readers are counted under an article's real name, not under redirects to it
    for batch in chunks(asked, 45):
        moved |= store.get(
            "redirects " + "|".join(batch), "https://en.wikipedia.org/w/api.php",
            lambda reply: {row["from"]: row["to"] for row in reply.json()["query"].get("redirects", [])},
            action="query", redirects=1, titles="|".join(batch), format="json",
        )  # fmt: skip
    titles = sorted({moved.get(title, title) for title in asked})

    def facts(reply):
        return {
            entity["sitelinks"]["enwiki"]["title"]: {
                "languages": sum(site.endswith("wiki") and site != "commonswiki" for site in entity["sitelinks"]),
                "image": next((c["mainsnak"]["datavalue"]["value"] for c in entity["claims"].get("P18", [])), ""),
            }
            for entity in reply.json()["entities"].values() if "sitelinks" in entity
        }  # fmt: skip

    known = {}
    for batch in chunks(titles, 45):
        known |= store.get(
            "|".join(batch), "https://www.wikidata.org/w/api.php", facts,
            action="wbgetentities", sites="enwiki", titles="|".join(batch), props="sitelinks|claims", format="json",
        )  # fmt: skip
    for title in titles:
        name = quote(title.replace(" ", "_"), safe="")
        readers = store.get(
            f"readers {title}",
            "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
            f"{name}/monthly/{first:%Y%m%d}00/{last:%Y%m%d}00",
            lambda reply: sum(row["views"] for row in reply.json().get("items", [])),
        )
        found[title] = {**known.get(title, {"languages": 0, "image": ""}), "readers": readers, "article": title}
    return {title: found[moved.get(title, title)] for title in asked}


def photographers(trips, work):
    """How many different people uploaded photos to the Commons category and the ones inside it."""
    store, found = Store(work, "photographers"), {}
    for category in sorted({trip["commons"] for trip in trips}):

        def pick(reply):
            pages = reply.json().get("query", {}).get("pages", {}).values()
            people = {page["imageinfo"][0]["user"] for page in pages if page.get("imageinfo") and "user" in page["imageinfo"][0]}
            return sum(not re.search(r"bot\b", person, re.I) for person in people)

        found[category] = store.get(
            category, "https://commons.wikimedia.org/w/api.php", pick, action="query", generator="search",
            gsrsearch=f'deepcat:"{category}" filetype:bitmap', gsrnamespace=6, gsrlimit=500, prop="imageinfo", iiprop="user", format="json",
        )  # fmt: skip
    return found


def itineraries(trips, work):
    """Which Wikivoyage itineraries exist, and how many people wrote them."""
    store = Store(work, "itineraries")
    return {
        title: store.get(
            title, "https://en.wikivoyage.org/w/api.php",
            lambda reply: next(
                len(page.get("contributors", [])) + page.get("anoncontributors", 0) for page in reply.json()["query"]["pages"].values()
            ),
            action="query", prop="contributors", pclimit=500, titles=title, format="json",
        )
        for title in sorted({trip["voyage"] for trip in trips if "voyage" in trip})
    }  # fmt: skip


def pages(trips, work):
    """Which official and guide pages open and contain the words they are quoted for."""
    store = Store(work, "sources")
    store.session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; roadtrip-planner/1.0)", "Accept-Language": "en"})
    asked = {(trip[key][1], trip[key][2]) for trip in trips for key in ("official", "guide") if key in trip}

    def plain(text):
        text = re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", text, flags=re.S | re.I)
        return re.sub(r"[\s\u2010-\u2015-]+", " ", html.unescape(text)).casefold()

    def check(page):
        url, words = page
        try:
            reply = store.session.get(url, timeout=20)
            return f"{url} {words}", reply.ok and plain(words) in plain(reply.text)
        except requests.RequestException:
            return f"{url} {words}", False

    with ThreadPoolExecutor(8) as pool:  # different sites, so these can overlap
        store.data |= dict(pool.map(check, sorted(page for page in asked if not store.data.get(" ".join(page)))))
    store.path.write_text(json.dumps(store.data))
    return store.data


def byways(trips, work):
    """Name, designation and points along each byway a trip claims to follow."""
    store = Store(work, "byways")

    def pick(reply):
        rows = reply.json()["features"]
        points = [(lat, lon) for row in rows for path in row["geometry"]["paths"] for lon, lat in path]
        best = "All-American Road" if any(row["attributes"]["Current_Desig"] == "AAR" for row in rows) else "National Scenic Byway"
        return {"name": rows[0]["attributes"]["NAME"], "title": best, "points": points}

    return {
        number: store.get(
            str(number), BYWAYS, pick, where=f"BywayID LIKE '{number}\\_%' ESCAPE '\\'", outFields="NAME,Current_Desig",
            outSR=4326, maxAllowableOffset=0.003, geometryPrecision=4, f="json",
        )
        for number in sorted({trip["byway"] for trip in trips if "byway" in trip})
    }  # fmt: skip


def drives(trips, work):
    store = Store(work, "routes")
    out = {}
    for trip in trips:
        path = ";".join(f"{lon},{lat}" for lat, lon in (stop[-1] for stop in trip["stops"]))

        def pick(reply):
            data = reply.json()
            if data.get("code") != "Ok":
                return {"error": data.get("code")}
            route = data["routes"][0]
            snapped = max(point["distance"] for point in data["waypoints"])
            legs = [[round(leg["distance"]), round(leg["duration"])] for leg in route["legs"]]
            return {"legs": legs, "m": round(route["distance"]), "s": round(route["duration"]), "snap": round(snapped),
                    "line": [[round(lat, 4), round(lon, 4)] for lon, lat in route["geometry"]["coordinates"]]}  # fmt: skip

        out[trip["slug"]] = store.get(
            path, f"https://router.project-osrm.org/route/v1/driving/{path}", pick, overview="full", geometries="geojson"
        )
    return out


def followed(byway, line, near_m=1500):
    """Share of the byway's points that the drive passes."""
    size = 0.02
    grid = {}
    for a, b in zip(line, line[1:]):
        steps = max(1, int(max(abs(b[0] - a[0]), abs(b[1] - a[1])) / 0.01))
        for n in range(steps):
            lat, lon = a[0] + (b[0] - a[0]) * n / steps, a[1] + (b[1] - a[1]) * n / steps
            grid.setdefault((math.floor(lat / size), math.floor(lon / size)), []).append((lat, lon))
    hits = 0
    for lat, lon in byway:
        row, col = math.floor(lat / size), math.floor(lon / size)
        k = math.cos(math.radians(lat))
        hits += any(
            math.hypot(lat - y, (lon - x) * k) * 111_195 <= near_m
            for r in range(row - 1, row + 2) for c in range(col - 2, col + 3) for y, x in grid.get((r, c), ())
        )  # fmt: skip
    return hits / max(1, len(byway))


def oddities(stops, legs):
    """Legs that go a long way round, or crawl because a stop is on a track."""
    for a, b, (metres, seconds) in zip(stops, stops[1:], legs):
        lat = math.radians((a[-1][0] + b[-1][0]) / 2)
        straight = math.hypot(a[-1][0] - b[-1][0], (a[-1][1] - b[-1][1]) * math.cos(lat)) * 111_195
        if metres > MIN_DETOUR_M and metres > MAX_DETOUR * straight:
            yield f"{metres / 1000:.0f} km from {a[0]} to {b[0]}, {straight / 1000:.0f} km apart"
        elif metres < MIN_SPEED * seconds:
            yield f"{seconds / 3600:.1f} h for {metres / 1000:.0f} km from {a[0]} to {b[0]}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True, help="folder for raw answers")
    work = parser.parse_args().work
    work.mkdir(parents=True, exist_ok=True)
    trips = tomllib.loads(SOURCE.read_text())["trip"]

    with ThreadPoolExecutor(6) as pool:
        jobs = {job.__name__: pool.submit(job, trips, work) for job in (interest, photographers, itineraries, pages, byways)}
        where = coordinates(trips, work)
        for stop in (stop for trip in trips for stop in trip["stops"]):
            page = page_of(stop)
            stop.append(where.get(page) if page else stop[3])
        lost = sorted({f"{stop[0]}, {stop[1]}" for trip in trips for stop in trip["stops"] if not stop[-1]})
        if lost:
            sys.exit(f"No coordinates on Wikipedia for: {'; '.join(lost)}")
        driven = drives(trips, work)
        found = {name: job.result() for name, job in jobs.items()}

    kept = []
    for trip in trips:
        fame, drive = found["interest"][trip["wiki"]], driven[trip["slug"]]
        people = found["photographers"][trip["commons"]]
        byway = found["byways"].get(trip.get("byway"))
        opens = {key: found["pages"][" ".join(trip[key][1:])] for key in ("official", "guide") if key in trip}
        share = followed(byway["points"], drive["line"]) if byway and "line" in drive else None
        problems = []
        if not byway and not opens.get("official"):
            problems.append("nobody official recognises it")
        if people < MIN_PHOTOGRAPHERS:
            problems.append(f"only {people} photographers")
        if fame["readers"] < MIN_READERS or fame["languages"] < 2:
            problems.append(f"{fame['readers']} readers in {fame['languages']} languages")
        if "line" not in drive:
            problems.append(f"no road: {drive['error']}")
        problems += oddities(trip["stops"], drive.get("legs", []))
        if share is not None and share < MIN_FOLLOWED:
            problems.append("misses most of its byway")
        print(
            f"{'ok ' if not problems else 'NO '} {trip['slug']:22} {fame['readers']:>8,} readers {fame['languages']:>3} lang "
            f"{people:>4} photographers {drive.get('m', 0) / 1000:>6,.0f} km {drive.get('s', 0) / 3600:>5.1f} h snap {drive.get('snap', 0):>5} m"
            + (f"  follows {share:.0%} of {byway['name']}" if byway else "")
            + (f"  DEAD LINK {[key for key, fine in opens.items() if not fine]}" if not all(opens.values()) else "")
            + (f"  -> {'; '.join(problems)}" if problems else "")
        )
        if problems:
            continue
        proof = []
        if byway:
            proof.append({"kind": "official", "name": f"US DOT: {byway['title']}", "url": BYWAY_LIST})
        for key in ("official", "guide"):
            if opens.get(key):
                proof.append({"kind": key, "name": trip[key][0], "url": trip[key][1]})
        if found["itineraries"].get(trip.get("voyage")):
            page = quote(trip["voyage"].replace(" ", "_"))
            proof.append({"kind": "guide", "name": "Wikivoyage", "url": f"https://en.wikivoyage.org/wiki/{page}"})
        kept.append({
            **{key: trip[key] for key in ("slug", "name", "area", "summary", "season", "landscape")},
            "stops": [
                {"name": stop[0], "region": stop[1], "nights": stop[2], "lat": stop[-1][0], "lon": stop[-1][1]}
                for stop in trip["stops"]
            ],
            "distance_m": drive["m"], "duration_s": drive["s"], "image": trip.get("image") or fame["image"],
            "wiki": fame["article"], "readers": fame["readers"], "languages": fame["languages"],
            "commons": trip["commons"], "photographers": people, "proof": proof,
        })  # fmt: skip
    checked = datetime.date.today().isoformat()
    OUT.write_text(json.dumps({"checked": checked, "trips": kept}, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(kept)} of {len(trips)} trips written, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
