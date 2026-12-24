"""Find the places where many different people take photos and write data/photo_spots.json.

  python scripts/build_photo_spots.py --work /some/folder

Popular means popular with ordinary people: a spot counts as many times as there are different
photographers with a photo taken there on Wikimedia Commons, where anyone can put photos. Awards do
not count. They only help to choose the example picture.

  clusters  where the cameras stood, from Wikimedia's list of the position of every photo
  names     from the closest viewpoint on OpenStreetMap or sight in our own places
  people    how many different photographers, and the best free photo to show
  tips      data/photo_spots.toml, written by hand for the famous spots. Every tip comes from an
            official page, and a spot is only published while that page still says so
  facts     for all other spots: only what the map data knows, such as the park and the cliffs around it

Answers are kept in --work and reused on the next run. Delete the folder to refresh.
Needs: pip install duckdb requests. The first run takes about an hour, because all Wikimedia sites
share one request limit. It can be stopped and started again.
"""

import argparse
import collections
import csv
import datetime
import gzip
import hashlib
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

import requests
from build_trips import AGENT, Store, chunks

ROOT = Path(__file__).resolve().parent.parent
PLACES = ROOT / "data" / "places.csv.gz"
TIPS = ROOT / "data" / "photo_spots.toml"
OUT = ROOT / "data" / "photo_spots.json"
DUMP = "https://dumps.wikimedia.org/commonswiki/{date}/commonswiki-{date}-{file}"
MIRROR = "https://mirror.accum.se/mirror/wikimedia.org/dumps/commonswiki/{date}/commonswiki-{date}-{file}"  # much faster
OVERTURE = "s3://overturemaps-us-west-2/release/{release}/theme=base"
BOX = (18.5, 71, -170, -52)  # south, north, west, east
COMMONS = "https://commons.wikimedia.org/w/api.php"

M_PER_DEG = 111_195
CELL = 0.001  # degrees of latitude, about 110 m
PER_TOWN = 5  # spots in a square of about 11 km
MIN_POSITIONS = 12  # different places where a camera stood, within about 170 m
MIN_PEOPLE = 5  # different photographers
CITY = 200  # positions within about 2 km. Cities have more, and there people photograph statues and offices

# How far from the middle of a sight its photos are taken. Big things are mapped by their middle.
REACH_M = {
    "lake": 2500, "canyon": 1500, "beach": 800, "natural_wonder": 700, "waterfall": 500, "lighthouse": 400,
    "landmark": 400, "roadside": 250, "ghost_town": 500,
}  # fmt: skip
NOT_BESIDE_M = {"theme_park": 1200, "zoo": 500, "museum": 60}  # people there take photos of rides, animals and exhibits


def metres(a, b, c, d):
    return math.hypot(a - c, (b - d) * math.cos(math.radians(a))) * M_PER_DEG


class Near:
    """Finds things close to a point."""

    def __init__(self, rows, size=0.03):
        self.size, self.grid = size, collections.defaultdict(list)
        for row in rows:
            self.grid[self._cell(row["lat"], row["lon"])].append(row)

    def _cell(self, lat, lon):
        return math.floor(lat / self.size), math.floor(lon / self.size)

    def within(self, lat, lon, radius):
        """(metres, row) for each row inside the radius, closest first."""
        up = math.ceil(radius / M_PER_DEG / self.size)
        side = math.ceil(radius / M_PER_DEG / math.cos(math.radians(lat)) / self.size)
        row, col = self._cell(lat, lon)
        found = [
            (metres(lat, lon, thing["lat"], thing["lon"]), thing)
            for r in range(row - up, row + up + 1) for c in range(col - side, col + side + 1)
            for thing in self.grid.get((r, c), ())
        ]  # fmt: skip
        return sorted((pair for pair in found if pair[0] <= radius), key=lambda pair: pair[0])


# --- Raw data ---------------------------------------------------------------


def positions(work, date):
    """Where every photo in the box was taken, as (page number, lat, lon)."""
    import duckdb

    out, raw = work / "positions.parquet", work / "geo_tags.sql.gz"
    if not out.exists():
        if not raw.exists():
            print("Downloading the positions of all photos, 800 MB")
            name = {"date": date, "file": "geo_tags.sql.gz"}
            sums = requests.get(DUMP.format(date=date, file="sha1sums.txt"), headers=AGENT, timeout=30).text
            digest = hashlib.sha1()
            with requests.get(MIRROR.format(**name), headers=AGENT, timeout=60, stream=True) as reply, raw.open("wb") as handle:
                reply.raise_for_status()
                for chunk in reply.iter_content(1 << 20):
                    handle.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() not in sums:
                raw.unlink()
                sys.exit("The download does not match Wikimedia's checksum.")
        # One photo per line: (id, page, 'earth', is the main position, lat, lon, size, type, ...
        line = r"^\((?:\d+),(\d+),''earth'',1,(-?[\d.]+),(-?[\d.]+),[^,]*,(?:''camera''|NULL),"
        duckdb.execute(f"""COPY (
            SELECT CAST(p[1] AS BIGINT) AS page, CAST(p[2] AS DOUBLE) AS lat, CAST(p[3] AS DOUBLE) AS lon FROM (
                SELECT regexp_extract(line, '{line}', ['1', '2', '3']) AS s, [s['1'], s['2'], s['3']] AS p
                FROM read_csv('{raw}', delim='\x01', quote='', escape='', header=false, columns={{'line': 'VARCHAR'}},
                              ignore_errors=true, max_line_size=10000000)
                WHERE line LIKE '(%') WHERE p[1] <> ''
              AND CAST(p[2] AS DOUBLE) BETWEEN {BOX[0]} AND {BOX[1]} AND CAST(p[3] AS DOUBLE) BETWEEN {BOX[2]} AND {BOX[3]}
        ) TO '{out}' (FORMAT parquet)""")
    return duckdb.sql(f"SELECT page, lat, lon FROM '{out}'").fetchall()


def overture(work, release):
    """Viewpoints, cliffs and the outlines of parks from OpenStreetMap, by way of Overture Maps."""
    import duckdb

    source = OVERTURE.format(release=release)
    box = f"bbox.ymin BETWEEN {BOX[0]} AND {BOX[1]} AND bbox.xmin BETWEEN {BOX[2]} AND {BOX[3]}"
    wanted = {
        "viewpoints": f"""SELECT names.primary AS name, round(bbox.ymin, 5) AS lat, round(bbox.xmin, 5) AS lon,
            source_tags['fee'] AS fee, source_tags['access'] AS access, source_tags['direction'] AS direction
            FROM read_parquet('{source}/type=infrastructure/*') WHERE {box} AND class = 'viewpoint'""",
        "cliffs": f"""SELECT bbox.xmin AS x0, bbox.xmax AS x1, bbox.ymin AS y0, bbox.ymax AS y1, ST_Simplify(geometry, 0.0002) AS geometry
            FROM read_parquet('{source}/type=land/*') WHERE {box} AND class = 'cliff'""",
        "parks": f"""SELECT names.primary AS name, subtype, class, bbox.xmin AS x0, bbox.xmax AS x1, bbox.ymin AS y0,
            bbox.ymax AS y1, ST_Simplify(geometry, 0.0005) AS geometry FROM read_parquet('{source}/type=land_use/*')
            WHERE {box} AND subtype IN ('protected', 'park') AND names.primary IS NOT NULL AND bbox.xmax - bbox.xmin > 0.004""",
    }
    db = duckdb.connect()
    for name, query in wanted.items():
        if not (work / f"{name}.parquet").exists():
            print("Downloading", name)
            db.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2'; SET memory_limit='3GB'")
            db.execute(f"COPY ({query}) TO '{work / name}.part' (FORMAT parquet)")
            (work / f"{name}.part").rename(work / f"{name}.parquet")


def viewpoints(work):
    import duckdb

    rows = duckdb.sql(f"SELECT name, lat, lon, fee, access FROM '{work / 'viewpoints.parquet'}' WHERE name IS NOT NULL").fetchall()
    return [dict(zip(("name", "lat", "lon", "fee", "access"), row)) for row in rows]


PROVINCES = {"Alberta", "British Columbia", "Manitoba", "New Brunswick", "Newfoundland and Labrador", "Nova Scotia", "Ontario", "Quebec", "Québec", "Yukon"}


def own_places():
    """Our sights that have a Wikipedia page, and one town for every place, to tell where a spot is."""
    sights, towns = [], {}
    with gzip.open(PLACES, "rt", newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            row["lat"], row["lon"], row["score"] = float(row["lat"]), float(row["lon"]), float(row["score"])
            if row["kind"] == "sight" and row["wiki"]:
                sights.append(row)
            elif row["country"] and row["region"]:
                key = round(row["lat"], 2), round(row["lon"], 2)
                if row["city"] and row["city"] not in PROVINCES:
                    towns.setdefault(key, {key: row[key] for key in ("lat", "lon", "city", "region", "country")})
    return sights, list(towns.values())


# --- Where the cameras stood -------------------------------------------------


def clusters(photos):
    """The middle of every place where cameras stood in many different positions, busiest first."""
    spots = collections.defaultdict(set)
    for _, lat, lon in photos:
        if round(lat, 2) == lat or round(lon, 2) == lon:
            continue  # the middle of a town, not where someone stood
        # Many photos with exactly one position are one person's or one archive's.
        spots[math.floor(lat / CELL), math.floor(lon * math.cos(math.radians(round(lat))) / CELL)].add((round(lat, 4), round(lon, 4)))

    def block(row, col, reach):
        return [(row + r, col + c) for r in range(-reach, reach + 1) for c in range(-reach, reach + 1)]

    busy = {cell: sum(len(spots.get(other, ())) for other in block(*cell, 1)) for cell in spots}
    found = []
    for cell, count in busy.items():
        if count < MIN_POSITIONS or any((busy.get(other, 0), other) > (count, cell) for other in block(*cell, 2)):
            continue
        members = [point for other in block(*cell, 1) for point in spots.get(other, ())]
        lat, lon = (sorted(point[axis] for point in members)[len(members) // 2] for axis in (0, 1))
        around = sum(len(spots.get(other, ())) for other in block(*cell, 18))  # about 2 km each way
        found.append({"lat": lat, "lon": lon, "positions": count, "around": around})
    return sorted(found, key=lambda spot: -spot["positions"])


GENERIC = re.compile(  # names that say nothing without the place they belong to
    r"^(the )?(scenic |observation |photo |view ?|look ?)*(view ?points?|points?|pull ?-?outs?|pull ?-?offs?|look ?-?outs?|over ?looks?|outlooks?|"
    r"turn ?-?outs?|belvedere|belvédère|mirador|vista( point)?|view|deck|platform|tower|terrace|area|photo (spot|op)|selfie \w+|rest area|parking)?( ?#?\d+)?$", re.I)


def tidy(name):
    """'Peyto Lake - Viewpoint' is Peyto Lake."""
    name = re.sub(r"^\d+\.? +(?=[A-Z])", "", name.strip())  # the number on a map
    name = re.sub(r"\s*[-–,(]\s*(scenic |photo )?(view ?point|look ?out|over ?look|view|pull ?-?out)\)?$", "", name, flags=re.I)
    return name[:1].upper() + name[1:]


def name_of(spot, views, sights):
    """What people photograph here, or None. Viewpoints are named after the place to stand, so they win."""
    best = None
    if any(off <= NOT_BESIDE_M.get(sight["category"], -1) for off, sight in sights.within(spot["lat"], spot["lon"], max(NOT_BESIDE_M.values()))):
        return None
    for off, sight in sights.within(spot["lat"], spot["lon"], max(REACH_M.values())):
        reach = REACH_M.get(sight["category"])
        if reach and off <= reach:
            value = sight["score"] - 0.5 * off / reach
            if not best or value > best[0]:
                best = value, sight
    sight = best and best[1]
    for _, view in views.within(spot["lat"], spot["lon"], 200):
        if view["access"] not in ("private", "no") and not GENERIC.match(tidy(view["name"])) and re.search(r"[A-Za-zÀ-ÿ]{4}", view["name"]) and len(view["name"]) <= 60:
            return {"name": tidy(view["name"]), "view": True, "fee": view["fee"], "sight": sight}
    return sight and {"name": sight["name"], "view": False, "fee": None, "sight": sight}


def candidates(spots, views, sights, towns, famous, skip):
    """Named spots in Canada and the US. The busiest few of each town, and each name once."""
    kept, blocks = [], collections.Counter()
    names, words = {name.casefold() for name in skip["names"]}, [word.casefold() for word in skip["words"]]
    known_famous = Near(famous)
    known = Near([])
    for spot in spots:  # busiest first
        named = name_of(spot, views, sights)
        town = named and next(iter(towns.within(spot["lat"], spot["lon"], 60_000)), None)
        block = math.floor(spot["lat"] * 10), math.floor(spot["lon"] * 7)
        if not town or blocks[block] >= PER_TOWN:
            continue
        name = named["name"].casefold()
        if name in names or any(word in name for word in words):
            continue
        if any(off < 1000 or other["name"].casefold() == name for off, other in known_famous.within(spot["lat"], spot["lon"], 5000)):
            continue
        same = [other for _, other in known.within(spot["lat"], spot["lon"], 40_000) if other["name"] == named["name"]]
        if same or known.within(spot["lat"], spot["lon"], 250):
            continue
        blocks[block] += 1
        spot |= named | {key: town[1][key] for key in ("city", "region", "country")}
        kept.append(spot)
        known.grid[known._cell(spot["lat"], spot["lon"])].append(spot)
    return kept


# --- People and pictures -----------------------------------------------------

FREE = re.compile(r"^(cc0|public domain|pd|cc by(-sa)? \d)", re.I)
# Pictures of something at the spot instead of the view, by title and by Commons category.
NOT_A_VIEW = re.compile(
    r"\b(birds?|squirrels?|marmots?|pikas?|bears?|elk|moose|deer|bison|goats?|sheep|coyotes?|foxe?s?|seals?|gulls?|geese|goose|ducks?|ravens?|"
    r"jays?|butterfl\w+|insects?|spiders?|lizards?|(rattle)?snakes?|gophers?|finch(es)?|chipmunks?|condors?|mountain lions?|frogs?|fish|flowers?|flora|fauna|fung\w+|mushrooms?|lichens?|moss|leaf|leaves|plants?|"
    r"wildflowers?|cact\w+|trees? bark|dogs?|cats?|horses?|locomotives?|trains?|railcars?|bus|buses|cars?|trucks?|motorcycles?|aircraft|airplanes?|"
    r"helicopters?|ships?|ferr(y|ies)|boats?|interiors?|inside|signs?|signage|plaques?|markers?|maps?|diagrams?|logos?|menus?|food|restrooms?|toilets?|"
    r"visitor cent(er|re)|gift shop|parking|portraits?|selfies?|wedding|people|persons?|men|women|child(ren)?|crowds?|tourists?|visitors|president|volunteers?|rangers?|librar(y|ies)|"
    r"soldiers?|ceremony|concert|festival|parade|protest|marathon|race|game|stadium|construction|demolition|accident|fire|smoke|"
    r"aerial|drone|from (the )?air|satellite|astronaut|iss|panoramio.*map|geolog\w+ map|close-?ups?|macro|details?|bark|skeletons?|fossils?|"
    r"stereo\w*|postcards?|engravings?|paintings?|drawings?|lithograph\w*|negatives?|glass plate|hdr test|360|equirectangular|infrared|nude\w*)\b", re.I)
TAGS = re.compile(r"<[^>]+>")


def plain(value):
    return re.sub(r"\s+", " ", html.unescape(TAGS.sub(" ", str(value or "")))).strip()


def author(info, meta):
    """Who took a photo. Not who uploaded it: holiday photos from Flickr are often put there by one helper."""
    name = plain(meta.get("Artist", {}).get("value")) or info.get("user", "")
    return re.split(r" from | \(|, ", name, maxsplit=1)[0].strip()[:80] or info.get("user", "")


def year_of(meta):
    found = re.search(r"\b(1[89]\d\d|20\d\d)\b", plain(meta.get("DateTimeOriginal", {}).get("value")))
    return int(found[0]) if found else None


def picture(page, spot, words):
    """How good a photo shows the spot, or None when it cannot be used."""
    info = page["imageinfo"][0]
    meta = info.get("extmetadata", {})
    licence = plain(meta.get("LicenseShortName", {}).get("value"))
    wide, high = info.get("width") or 0, info.get("height") or 1
    title = re.sub(r"\.\w+$", "", page["title"].split(":", 1)[1])
    subjects = plain(meta.get("Categories", {}).get("value"))
    about = plain(meta.get("ImageDescription", {}).get("value"))
    if not FREE.match(licence) or meta.get("Restrictions", {}).get("value") or len(page["title"]) > 200:
        return None
    # Bear Lake has no bear in it, and the Hollywood Sign is what people come for.
    rest = re.sub("|".join(map(re.escape, spot["name"].split())) or "$", " ", f"{title} | {subjects}", flags=re.I)
    if NOT_A_VIEW.search(rest) or wide < 1000 or (year_of(meta) or 2010) < 2000:
        return None
    shape = wide / high
    if not 1.15 <= shape <= 2.4:
        return None
    awards = meta.get("Assessments", {}).get("value", "")
    text = f"{title} {about} {subjects}".casefold()
    where = (page.get("coordinates") or [{}])[0]
    off = metres(spot["lat"], spot["lon"], where["lat"], where["lon"]) if "lat" in where else 300
    points = (
        2.5 * ("featured" in awards or "potd" in awards) + 1.8 * ("quality" in awards) + 0.8 * ("valued" in awards)
        + 1.5 * sum(word in text for word in words) / max(1, len(words)) + 0.8 * any(word in title.casefold() for word in words)
        + 0.6 * (wide >= 2400) + 0.4 * (1.3 <= shape <= 1.8) - 0.8 * off / 300
        - 1.0 * bool(re.search(r"\b(night|fog|foggy|black and white|monochrome|winter|snow)\b", text))
    )  # fmt: skip
    return {
        "points": round(points, 2), "file": page["title"].split(":", 1)[1], "by": author(info, meta), "license": licence,
        "license_url": meta.get("LicenseUrl", {}).get("value", ""), "about": about[:200], "year": year_of(meta),
    }  # fmt: skip


def chosen(spots, work):
    """The pictures picked by hand."""
    store, found = Store(work, "chosen"), {}

    def pick(reply):
        query = reply.json()["query"]
        asked = {row["to"]: row["from"] for row in query.get("normalized", [])}
        return {asked.get(page["title"], page["title"]).split(":", 1)[1]: page.get("imageinfo", [None])[0] for page in query["pages"]}

    for batch in chunks({spot["image"] for spot in spots if "image" in spot}, 25):
        found |= store.get(
            "|".join(batch), COMMONS, pick, action="query", format="json", formatversion=2, titles="|".join(f"File:{file}" for file in batch),
            prop="imageinfo", iiprop="user|size|extmetadata", iiextmetadatafilter="Artist|LicenseShortName|LicenseUrl|Restrictions",
        )  # fmt: skip
    for spot in spots:
        if "image" in spot:
            meta = found.get(spot["image"]) or sys.exit(f"There is no file called {spot['image']}")
            facts = meta["extmetadata"]
            licence = plain(facts.get("LicenseShortName", {}).get("value"))
            if not FREE.match(licence):
                sys.exit(f"{spot['image']} is not free to use: {licence}")
            url = facts.get("LicenseUrl", {}).get("value", "")
            spot["pictures"] = [{"file": spot["image"], "by": author(meta, facts), "license": licence, "license_url": url}]


def people(spots, work):
    """How many different people took photos at each spot since 2000, and the best pictures to show."""
    store = Store(work, "people")
    for number, spot in enumerate(spots):
        words = [word for word in re.findall(r"[a-zà-ÿ]{4,}", spot["name"].casefold()) if word not in ("view", "viewpoint", "point", "lookout", "overlook", "scenic")]

        def pick(reply):
            found = [page for page in reply.json().get("query", {}).get("pages", []) if page.get("imageinfo")]
            recent = [page for page in found if (year_of(page["imageinfo"][0].get("extmetadata", {})) or 2010) >= 2000]
            who = {author(page["imageinfo"][0], page["imageinfo"][0].get("extmetadata", {})).casefold() for page in recent}
            usable = sorted(filter(None, (picture(page, spot, words) for page in recent)), key=lambda pic: -pic["points"])
            return {"people": len(who), "photos": len(recent), "pictures": usable[:4]}

        # Some famous places are too large for the first circle.
        for key, radius in (("", 300), (",1000", 1000)):
            spot |= store.get(
                f"{spot['lat']:.4f},{spot['lon']:.4f}{key}", COMMONS, pick, action="query", format="json", formatversion=2, generator="search",
                gsrsearch=f"nearcoord:{radius}m,{spot['lat']:.5f},{spot['lon']:.5f} filetype:bitmap", gsrnamespace=6, gsrlimit=200,
                prop="imageinfo|coordinates", colimit=500, iiprop="user|size|extmetadata",
                iiextmetadatafilter="Artist|LicenseShortName|LicenseUrl|Assessments|Categories|ImageDescription|DateTimeOriginal|Restrictions",
            )  # fmt: skip
            if not spot.get("famous") or spot["people"] >= MIN_PEOPLE and spot["pictures"]:
                break
        if number % 100 == 99:
            print(f"{number + 1} of {len(spots)} spots looked up", flush=True)


# --- Tips and facts ------------------------------------------------------------

FOREIGN = "must pay an additional $100 per person fee"
NO_FEE = "entrance pass is not required to access"
FEES = "https://www.nps.gov/{code}/planyourvisit/fees.htm"
FAR_FROM_ROAD_M = 400
CLIFF_M = 60


def famous_spots(tips):
    """The hand-written spots, each with the tips of its area filled in."""
    out = []
    for area in tips["area"]:
        shared = {key: value for key, value in area.items() if key != "spot"}
        more = tips["more"].get(area.get("who"), {})
        for spot in area["spot"]:
            row = {**shared, **spot, "lat": spot["at"][0], "lon": spot["at"][1], "famous": True}
            row["proof"] = spot.get("proof", []) + ([] if "proof" in spot and "in" in spot else area["proof"])
            if more and "in" in shared and "in" not in spot:
                row["in"] = f"{shared['in']} {more['in']}"
                row["proof"] = row["proof"] + more["proof"]
            out.append(row)
    return out


def said(quotes, work):
    """Whether each (page, words) still holds. Left out when the page gave no answer."""
    file = work / "quotes.json"
    known = json.loads(file.read_text()) if file.exists() else {}
    sites = collections.defaultdict(lambda: collections.defaultdict(list))
    for url, words in sorted(quotes):
        if f"{url} {words}" not in known:
            sites[url.split("/")[2]][url].append(words)

    def simple(text):
        return re.sub(r"[\s\u2010-\u2015-]+", " ", plain(re.sub(r"<(script|style).*?</\1>", " ", text, flags=re.S | re.I))).casefold()

    def read(site):  # one page at a time: some of these sites are slow
        for url, wanted in site.items():
            try:
                reply = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (compatible; roadtrip-planner/1.0)", "Accept-Language": "en"})
            except requests.RequestException:
                continue
            if reply.ok:
                text = simple(reply.content.decode("utf-8", "replace"))
                with lock:
                    known.update({f"{url} {words}": simple(words) in text for words in wanted})
                    file.write_text(json.dumps(known))

    lock = threading.Lock()
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(read, sites.values()))
    return known


def parks_by_code(work):
    """The entrance fees of all US national parks, from the National Park Service."""
    file = work / "nps_parks.json"
    if not file.exists():
        reply = requests.get("https://developer.nps.gov/api/v1/parks", params={"limit": 500, "api_key": "DEMO_KEY"}, headers=AGENT, timeout=60)
        reply.raise_for_status()
        file.write_text(reply.text)
    return {park["parkCode"]: park for park in json.loads(file.read_text())["data"]}


def park_key(name):
    name = re.sub(r"[^a-z ]", "", name.casefold().replace("&", "and"))
    return re.sub(r"( and)?( national)? preserve$", "", name).strip()


def us_fee(park, opens):
    """What a car pays at a US national park, in a sentence. Empty when the park does not say."""
    page = FEES.format(code=park["parkCode"])
    prices = [float(fee["cost"]) for fee in park["entranceFees"] if "Private Vehicle" in fee["title"]]
    if prices:
        extra = " Visitors from outside the US also pay US$100 each from age 16, unless they have a yearly pass."
        return f"US${max(prices):g} a car, valid for up to 7 days." + extra * bool(opens.get(f"{page} {FOREIGN}"))
    return "No entrance fee." * bool(opens.get(f"{page} {NO_FEE}"))


def surroundings(spots, work):
    """The park each spot lies in, and how far the closest cliff is."""
    import duckdb

    db = duckdb.connect()
    db.execute("INSTALL spatial; LOAD spatial; CREATE TABLE spot (id INT, lat DOUBLE, lon DOUBLE)")
    db.executemany("INSERT INTO spot VALUES (?, ?, ?)", [(n, spot["lat"], spot["lon"]) for n, spot in enumerate(spots)])
    inside = collections.defaultdict(list)
    for n, name, kind in db.execute(f"""SELECT id, name, class FROM spot JOIN '{work / "parks.parquet"}' p
            ON lon BETWEEN x0 AND x1 AND lat BETWEEN y0 AND y1 AND ST_Contains(p.geometry, ST_Point(lon, lat))""").fetchall():  # fmt: skip
        inside[n].append((name, kind))
    # Degrees are stretched to equal lengths before measuring.
    cliffs = dict(db.execute(f"""SELECT id, min(ST_Distance(ST_Affine(c.geometry, cos(radians(lat)), 0, 0, 1, 0, 0),
            ST_Point(lon * cos(radians(lat)), lat))) * {M_PER_DEG} FROM spot JOIN '{work / "cliffs.parquet"}' c
            ON lon BETWEEN x0 - 0.002 AND x1 + 0.002 AND lat BETWEEN y0 - 0.001 AND y1 + 0.001 GROUP BY id""").fetchall())  # fmt: skip
    for n, spot in enumerate(spots):
        spot["parks"], spot["cliff_m"] = inside[n], cliffs.get(n)


def from_road(spots, work):
    """How far each spot is from a road, in metres. None when no road leads there."""
    store = Store(work, "roads")
    todo = [spot for spot in spots if f"{spot['lat']},{spot['lon']}" not in store.data]
    for first in range(0, len(todo), 90):
        batch = todo[first : first + 90]
        path = ";".join(f"{spot['lon']},{spot['lat']}" for spot in batch)
        reply = store.session.get(f"https://router.project-osrm.org/table/v1/driving/{path}", params={"sources": 0, "annotations": "duration"}, timeout=60)
        reply.raise_for_status()
        store.data |= {f"{spot['lat']},{spot['lon']}": round(end["distance"]) for spot, end in zip(batch, reply.json()["destinations"])}
        store.path.write_text(json.dumps(store.data))
        time.sleep(1.5)
    return {id(spot): store.data[f"{spot['lat']},{spot['lon']}"] for spot in spots}


PLAIN_WORDS = set("""view viewpoint point lookout overlook scenic beach state park falls lake bridge lighthouse light island national
    observation tower vista trail natural canyon creek river mountain north south east west upper lower harbor pier head with from""".split())


def shows(pic, spot):
    """Whether the text with a photo names the spot. If not, it is often about something else close by."""
    text = f"{pic['file']} {pic['about']}".casefold()
    words = re.findall(r"[a-zà-ÿ]{4,}", spot["name"].casefold())
    own = [word for word in words if word not in PLAIN_WORDS]
    return any(word in text for word in own) if own else all(word in text for word in words)


def share(count, least, most=60):
    """0 at the least number of people that counts, 1 at `most`."""
    return min(1, math.log(max(count, least) / least) / math.log(most / least))


def article(spot, sights):
    """Our own sight with the same name close by: it knows the Wikipedia page."""
    name = spot["name"].casefold()
    for _, sight in sights.within(spot["lat"], spot["lon"], 3000):
        other = sight["name"].casefold()
        if other in name or name in other:
            return sight["wiki"]
    return ""


def automatic(spot, national, own_areas, opens):
    """The facts that map data knows about a spot nobody wrote tips for."""
    facts, known = {}, {park_key(park["fullName"]): park for park in national.values()}
    known |= {f"{name} national park": national["seki"] for name in ("sequoia", "kings canyon")}
    where = None
    for name, kind in sorted(spot["parks"], key=lambda park: park[1] not in ("national_park", "natural_monument")):
        park, area = known.get(park_key(name)), own_areas.get(name)
        if park or area:
            url = FEES.format(code=park["parkCode"]) if park else area["proof"][0][0]
            text = us_fee(park, opens) if park else area["in"]
            if text:
                facts = {"in": text, "source": {"name": "US National Park Service" if park else area["who"], "url": url}}
            where = name
            break
        if kind in ("national_park", "state_park") and not where:
            where = name
    if not facts and spot.get("fee") == "yes":
        facts["in"] = "There is a fee, says OpenStreetMap."
    if spot["cliff_m"] is not None and spot["cliff_m"] <= CLIFF_M:
        facts["care"] = "The map shows a cliff right here."
    sight = spot["sight"]
    about = sight["summary"] if sight and not spot["view"] else ""
    if not about:
        about = f"Viewpoint in {where}." if where else f"Viewpoint near {spot['city']}."
    return facts, about[:1].upper() + about[1:], sight["wiki"] if sight and not spot["view"] else ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True, help="folder for raw answers")
    parser.add_argument("--dump", default="20261201", help="date of Wikimedia's list of positions")
    parser.add_argument("--overture", default="2026-12-16.0", help="release of Overture Maps")
    args = parser.parse_args()
    work = args.work
    work.mkdir(parents=True, exist_ok=True)

    tips = tomllib.loads(TIPS.read_text())
    famous = famous_spots(tips)
    national = parks_by_code(work)
    overture(work, args.overture)
    sights, towns = own_places()
    sights, towns = Near(sights), Near(towns, 0.2)
    found = candidates(clusters(positions(work, args.dump)), Near(viewpoints(work)), sights, towns, famous, tips["skip"])
    surroundings(found, work)
    found = [spot for spot in found if spot["around"] <= CITY or any("National Park" in name for name, _ in spot["parks"])]
    roads = from_road(found, work)
    found = [spot for spot in found if roads[id(spot)] <= FAR_FROM_ROAD_M]
    print(f"{len(famous)} famous spots and {len(found)} others to look up", flush=True)

    codes = {area["nps"] for area in tips["area"] if "nps" in area}
    by_key = {park_key(park["fullName"]): code for code, park in national.items()}
    codes |= {by_key[park_key(name)] for spot in found for name, _ in spot["parks"] if park_key(name) in by_key}
    quotes = {tuple(quote) for spot in famous for quote in spot["proof"]}
    quotes |= {(FEES.format(code=code), words) for code in codes for words in (FOREIGN, NO_FEE)}
    opens = said(quotes, work)

    people(famous + found, work)
    for spot in found:
        if spot["name"] in tips["pictures"]:
            spot["image"] = tips["pictures"][spot["name"]]
    chosen(famous + found, work)

    checked, kept, used = datetime.date.today().isoformat(), [], set()
    own_areas = {area["park"]: area for area in tips["area"] if "park" in area and "in" in area}
    for spot in famous + found:
        by_hand = spot.get("famous") or "image" in spot
        fits = [pic for pic in spot["pictures"] if pic["file"] not in used and (by_hand or shows(pic, spot))]
        picture_ = fits[0] if fits else None
        problems = [
            f"no answer from {url}, so run this again" if f"{url} {words}" not in opens else f"{url} no longer says '{words}'"
            for url, words in spot.get("proof", []) if not opens.get(f"{url} {words}")
        ]  # fmt: skip
        if spot["people"] < MIN_PEOPLE:
            problems.append(f"only {spot['people']} people")
        if not picture_:
            problems.append("no good free photo")
        if problems:
            if spot.get("famous"):
                print(f"NO  {spot['name']}: {'; '.join(problems)}")
            continue
        used.add(picture_["file"])
        photo = {key: picture_[key] for key in ("by", "license", "license_url")} | {"people": spot["people"]}
        if spot.get("famous"):
            town = towns.within(spot["lat"], spot["lon"], 150_000)[0][1]
            spot |= {key: town[key] for key in ("city", "region", "country")}
            if "nps" in spot and "in" not in spot:
                spot["in"] = f"{us_fee(national[spot['nps']], opens)} {spot.get('in_more', '')}".strip()
            photo |= {key: spot[key] for key in ("minutes", "in", "when", "crowds", "care", "park_name") if spot.get(key)}
            photo |= {"park": spot["park_at"]} if "park_at" in spot else {}
            photo["tag"] = spot.get("tag") or re.sub(r"[^a-z0-9]", "", spot["name"].casefold())
            photo["source"] = {"name": spot.get("who", "US National Park Service"), "url": spot["proof"][0][0]}
            photo["checked"] = checked
            score, about, wiki = 0.6 + 0.35 * share(spot["people"], MIN_PEOPLE), spot["see"], article(spot, sights)
        else:
            facts, about, wiki = automatic(spot, national, own_areas, opens)
            photo |= facts | {"auto": True} | ({"checked": checked} if "source" in facts else {})
            score = 0.3 + 0.24 * share(spot["people"], MIN_PEOPLE)
        kept.append({
            "kind": "sight", "category": "photo_spot", "name": spot["name"], "lat": round(spot["lat"], 5), "lon": round(spot["lon"], 5),
            "city": spot["city"], "region": spot["region"], "country": spot["country"], "score": round(score, 3), "summary": about,
            "image": picture_["file"], "wiki": wiki, "photo": photo,
        })  # fmt: skip
    OUT.write_text(json.dumps({"checked": checked, "spots": kept}, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(kept)} spots written, {sum('auto' not in spot['photo'] for spot in kept)} of them famous, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
