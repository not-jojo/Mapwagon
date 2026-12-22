"""Rebuild data/places.csv.gz from open data. Needs: pip install duckdb requests

  python scripts/build_places.py --work /some/folder

Fuel, stays and food come from Overture Maps (CDLA Permissive 2.0), fast chargers from
the US Department of Energy's station list (public domain), landmarks from Wikidata (CC0). Raw downloads are kept in --work and reused on the next run.
"""

import argparse
import csv
import gzip
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

import requests

OVERTURE = "s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
CHARGERS = "https://developer.nlr.gov/api/alt-fuel-stations/v1.csv"
SPARQL = "https://query.wikidata.org/sparql"
AGENT = {"User-Agent": "roadtrip-planner/1.0", "Accept": "application/sparql-results+json"}
OUT = Path(__file__).resolve().parent.parent / "data" / "places.csv.gz"
FIELDS = "kind category name brand lat lon address city region country website phone score summary image wiki".split()

OVERTURE_CATEGORIES = {
    "gas_station": ("fuel", "gas"), "fueling_station": ("fuel", "gas"), "truck_gas_station": ("fuel", "gas"),
    "hotel": ("stay", "hotel"), "resort": ("stay", "hotel"), "motel": ("stay", "motel"),
    "inn": ("stay", "inn"), "bed_and_breakfast": ("stay", "inn"), "lodge": ("stay", "inn"),
    "campground": ("stay", "campground"), "rv_park": ("stay", "campground"),
    "cabin": ("stay", "cabin"), "hostel": ("stay", "hostel"),
    "winery": ("sight", "winery"), "brewery": ("sight", "brewery"), "distillery": ("sight", "distillery"),
    "farmers_market": ("sight", "market"),
}  # fmt: skip
MIN_CONFIDENCE = {"gas": 0.75, "hotel": 0.8, "motel": 0.75, "inn": 0.85, "campground": 0.8,
                  "cabin": 0.9, "hostel": 0.8, "winery": 0.95, "brewery": 0.95, "distillery": 0.95, "market": 0.95}  # fmt: skip
NOT_FUEL = re.compile(r"bitcoin|\batm\b|cardlock|petro.?pass|propane|heating|car wash|lubric|petroleum (co|inc)|pipeline", re.I)
NOT_STAY = re.compile(
    r"mason|\ba\.?f\.? ?& ?a\.?m|\belks\b|\bmoose\b|scout|legion|ministr|church|bible|ymca|ywca|summer camp|day camp|"
    r"boot ?camp|management|realty|storage|apartment|senior|retirement|assisted|odd ?fellows|\bfop\b|eagles|lodge (no|#)|"
    r"#\d|corporate|head office|casino employee|sales office|wedding|dog|\bpet\b|veterin",
    re.I,
)

# Landmark type (Wikidata class, with all its subclasses) and the number of
# Wikipedia languages an item needs before it counts as notable for that type.
# Earlier rows win when a place has several types.
LANDMARKS = [
    ("theme_park", "Q194195", 3), ("zoo", "Q43501", 2), ("aquarium", "Q2281788", 2), ("garden", "Q167346", 3),
    ("railway", "Q420962", 3), ("open_air_museum", "Q756102", 2), ("museum", "Q33506", 3), ("ghost_town", "Q74047", 4),
    ("national_park", "Q46169", 1), ("national_park", "Q893775", 1), ("national_park", "Q15836337", 2),
    ("waterfall", "Q34038", 2), ("canyon", "Q150784", 3), ("natural_wonder", "Q954501", 2),
    ("natural_wonder", "Q83471", 3), ("natural_wonder", "Q177380", 3), ("natural_wonder", "Q35509", 3),
    ("natural_wonder", "Q35666", 8), ("beach", "Q40080", 3), ("lake", "Q23397", 10), ("mountain", "Q8502", 14),
    ("lighthouse", "Q39715", 3), ("roadside", "Q14915208", 1), ("roadside", "Q860861", 5),
    ("history", "Q1081138", 3), ("history", "Q839954", 4), ("history", "Q1785071", 3), ("history", "Q4895508", 3),
    ("history", "Q1568567", 3), ("history", "Q1967454", 3), ("landmark", "Q12518", 9), ("landmark", "Q12280", 9),
    ("landmark", "Q12323", 9), ("landmark", "Q570116", 4), ("park", "Q2006279", 2), ("park", "Q473972", 3),
    ("park", "Q22698", 6), ("history", "NHL", 7),
]  # fmt: skip
NOT_SIGHT = re.compile(
    r"\bformer\b|defunct|demolished|proposed|destroyed|\bcity in\b|\bcounty\b in|census|neighbou?rhood|university|"
    r"college|airport|prison|jail|hospital|shopping|\bmall\b|company|organi[sz]ation|headquarters|cemetery|"
    r"military installation|air force base|private (house|residence)|police|law firm|hall of fame inductee|"
    r"research institute|transit|skytrain|skybridge|railway bridge|rail bridge|natural area with restricted|closed (amusement|theme|zoo|museum)|landfill|mine disaster",
    re.I,
)


def tidy(text, limit):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if text.isupper() and len(text) > 5:
        text = text.title()
    return text[:limit].strip()


def fetch_overture(path, release):
    import duckdb

    db = duckdb.connect()
    db.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2'; SET memory_limit='5GB'")
    wanted = ",".join(f"'{c}'" for c in OVERTURE_CATEGORIES)
    db.execute(f"""COPY (
        SELECT names.primary AS name, taxonomy.primary AS cat, round(bbox.xmin, 5) AS lon, round(bbox.ymin, 5) AS lat,
               confidence AS conf, brand.names.primary AS brand, addresses[1].freeform AS addr,
               addresses[1].locality AS city, addresses[1].region AS region, addresses[1].country AS country,
               websites[1] AS web, phones[1] AS phone, operating_status AS st
        FROM read_parquet('{OVERTURE.format(release=release)}')
        WHERE bbox.xmin BETWEEN -170 AND -52 AND bbox.ymin BETWEEN 18.5 AND 71 AND confidence >= 0.6
          AND taxonomy.primary IN ({wanted}) AND addresses[1].country IN ('US', 'CA')
    ) TO '{path}' (FORMAT parquet)""")


def fetch_chargers(path, key):
    params = {"api_key": key, "fuel_type": "ELEC", "country": "all", "status": "E", "access": "public",
              "ev_charging_level": "dc_fast"}  # fmt: skip
    reply = requests.get(CHARGERS, params=params, headers=AGENT, timeout=90)
    reply.raise_for_status()
    path.write_bytes(reply.content)


def sparql(query):
    for _ in range(5):
        try:
            reply = requests.post(SPARQL, data={"query": query}, headers=AGENT, timeout=65)
            if reply.ok:
                rows = reply.json()["results"]["bindings"]
                return [{key: cell["value"] for key, cell in row.items()} for row in rows]
            time.sleep(min(30, int(reply.headers.get("Retry-After") or 3)))
        except requests.RequestException:
            time.sleep(3)
    raise RuntimeError("Wikidata did not answer after 5 tries")


def fetch_landmarks(path):
    items = {}

    def ids(job):
        (category, root, least), country = job
        match = "?i wdt:P1435 wd:Q624232." if root == "NHL" else f"?c wdt:P279* wd:{root}. ?i wdt:P31 ?c."
        rows = sparql(
            f'SELECT DISTINCT ?i ?n WHERE {{ hint:Query hint:optimizer "None". {match} ?i wdt:P17 wd:{country}. '
            f"?i wikibase:sitelinks ?n. FILTER(?n >= {least}) }}"
        )
        return category, [(row["i"].rsplit("/", 1)[1], int(row["n"])) for row in rows]

    def details(batch):
        values = " ".join(f"wd:{i}" for i in batch)
        return sparql(
            "SELECT ?i (SAMPLE(?l0) AS ?l) (SAMPLE(?c0) AS ?c) (SAMPLE(?p) AS ?img) (SAMPLE(?d0) AS ?d) "
            "(SAMPLE(?w0) AS ?w) (SAMPLE(?a0) AS ?a) (SAMPLE(?e0) AS ?e) (SAMPLE(?x0) AS ?close) "
            f"WHERE {{ VALUES ?i {{ {values} }} ?i wdt:P625 ?c0; rdfs:label ?l0. FILTER(LANG(?l0) = 'en') "
            "OPTIONAL { ?i wdt:P576 ?e0 } OPTIONAL { ?i wdt:P3999 ?x0 } OPTIONAL { ?i wdt:P18 ?p } "
            "OPTIONAL { ?i wdt:P856 ?w0 } OPTIONAL { ?i schema:description ?d0 FILTER(LANG(?d0) = 'en') } "
            "OPTIONAL { ?a0 schema:about ?i; schema:isPartOf <https://en.wikipedia.org/> } } GROUP BY ?i"
        )

    with ThreadPoolExecutor(4) as pool:
        for category, found in pool.map(ids, [(row, c) for row in LANDMARKS for c in ("Q30", "Q16")]):
            for item, links in found:
                entry = items.setdefault(item, {"n": links, "cats": []})
                if category not in entry["cats"]:
                    entry["cats"].append(category)
        keys = list(items)
        for rows in pool.map(details, [keys[i : i + 400] for i in range(0, len(keys), 400)]):
            for row in rows:
                items[row.pop("i").rsplit("/", 1)[1]].update(row)
    path.write_text(json.dumps(items))


def overture_rows(path):
    import duckdb

    query = f"""SELECT name, cat, brand, lat, lon, addr, city, region, country, web, phone, conf FROM '{path}'
                WHERE name IS NOT NULL AND coalesce(st, 'open') = 'open' ORDER BY (brand IS NOT NULL) DESC, conf DESC"""
    taken = {}
    for name, cat, brand, lat, lon, addr, city, region, country, web, phone, conf in duckdb.sql(query).fetchall():
        if cat not in OVERTURE_CATEGORIES:
            continue
        kind, category = OVERTURE_CATEGORIES[cat]
        name = tidy(name, 120)
        if kind == "stay":
            if NOT_STAY.search(name):
                continue
            for word in ("motel", "hostel"):
                if word in name.lower():
                    category = word
        if kind == "fuel" and NOT_FUEL.search(name):
            continue
        if category == "market" and not re.search(r"market", name, re.I):
            continue
        if conf < MIN_CONFIDENCE[category] or not name:
            continue
        # The same forecourt or hotel is often listed several times: keep the best one.
        step = {"fuel": 0.001, "ev": 0.001, "stay": 0.0015}.get(kind, 0.002)
        row, col = int(lat / step), int(lon / step)
        near = [(kind, row + a, col + b) for a in (-1, 0, 1) for b in (-1, 0, 1)]
        words = set(re.findall(r"[a-z]{3,}", name.lower()))
        if kind in ("fuel", "ev"):
            if any(key in taken for key in near):
                continue
        elif any(words & seen for key in near for seen in taken.get(key, [])):
            continue
        taken.setdefault((kind, row, col), []).append(words)
        score = conf * (0.35 if kind == "sight" else 0.8) + (0.2 if brand and kind != "sight" else 0)
        web = (web or "").split("?")[0]
        yield {
            "kind": kind, "category": category, "name": name, "brand": tidy(brand, 60), "lat": lat, "lon": lon,
            "address": tidy(addr, 140), "city": tidy(city, 80), "region": (region or "").split("-")[-1][:10],
            "country": country, "website": web if web.startswith("http") and len(web) <= 200 else "",
            "phone": (phone or "")[:24], "score": round(score, 3), "summary": "", "image": "", "wiki": "",
        }  # fmt: skip


PLUGS = {"TESLA": "Tesla (NACS)", "J1772COMBO": "CCS", "CHADEMO": "CHAdeMO"}


def charger_rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        for raw in csv.DictReader(handle):
            count = int(raw["EV DC Fast Count"] or 0)
            if not count or not raw["Latitude"]:
                continue
            plugs = [PLUGS[p] for p in (raw["EV Connector Types"] or "").split() if p in PLUGS]
            network = raw["EV Network"].replace(" Network", "").replace("Non-Networked", "")
            text = f"{count} fast charger{'s' if count > 1 else ''}" + (f": {', '.join(plugs)}" if plugs else "")
            yield {
                "kind": "ev", "category": "charger", "name": tidy(raw["Station Name"], 120), "brand": tidy(network, 60),
                "lat": round(float(raw["Latitude"]), 5), "lon": round(float(raw["Longitude"]), 5),
                "address": tidy(raw["Street Address"], 140), "city": tidy(raw["City"], 80), "region": raw["State"][:10],
                "country": raw["Country"][:2], "website": "", "phone": raw["Station Phone"][:24],
                "score": round(min(1, 0.4 + 0.15 * math.log2(count)), 3), "summary": text[:200], "image": "", "wiki": "",
            }  # fmt: skip


def landmark_rows(path):
    order = list(dict.fromkeys(row[0] for row in LANDMARKS))
    for item in json.loads(path.read_text()).values():
        if "c" not in item or "e" in item or "close" in item:
            continue
        category = min(("history" if c == "nhl" else c for c in item["cats"]), key=order.index)
        about = item.get("d", "")
        if NOT_SIGHT.search(about) or NOT_SIGHT.search(item["l"]):
            continue
        lon, lat = map(float, re.findall(r"-?\d+\.?\d*(?:E-?\d+)?", item["c"])[:2])
        if not (18.5 < lat < 71 and -170 < lon < -52):
            continue
        score = math.log(item["n"] + 1) / math.log(60)
        score += {"national_park": 0.2, "waterfall": 0.08, "canyon": 0.08, "natural_wonder": 0.08}.get(category, 0)
        score -= 0 if "img" in item else 0.15
        score -= 0.3 if category == "landmark" and item["l"].endswith("Bridge") else 0  # most are just a crossing
        image = unquote(item.get("img", "").rsplit("/", 1)[-1])
        web = item.get("w", "")
        yield {
            "kind": "sight", "category": category, "name": tidy(item["l"], 120), "brand": "",
            "lat": round(lat, 5), "lon": round(lon, 5), "address": "", "city": "", "region": "", "country": "",
            "website": web if web.startswith("http") and len(web) <= 200 else "", "phone": "",
            "score": round(max(0.05, min(1, score)), 3), "summary": tidy(about[:1].upper() + about[1:], 200),
            "image": image if len(image) <= 240 else "",
            "wiki": unquote(item.get("a", "").rsplit("/wiki/", 1)[-1])[:240],
        }  # fmt: skip


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True, help="folder for raw downloads")
    parser.add_argument("--release", default="2026-12-16.0", help="Overture Maps release")
    parser.add_argument("--nlr-key", default="DEMO_KEY", help="free key from developer.nlr.gov")
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    places, landmarks = args.work / "places_raw.parquet", args.work / "sights_raw.json"
    chargers = args.work / "chargers_raw.csv"
    if not places.exists():
        fetch_overture(places, args.release)
    if not chargers.exists():
        fetch_chargers(chargers, args.nlr_key)
    if not landmarks.exists():
        fetch_landmarks(landmarks)

    counts = {}
    OUT.parent.mkdir(exist_ok=True)
    with gzip.open(OUT, "wt", newline="", encoding="utf-8", compresslevel=9) as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        for source in (landmark_rows(landmarks), charger_rows(chargers), overture_rows(places)):
            for row in source:
                writer.writerow(row)
                key = f"{row['kind']}/{row['category']}"
                counts[key] = counts.get(key, 0) + 1
    print(sum(counts.values()), "places,", OUT.stat().st_size // 1024, "KB")
    print(dict(sorted(counts.items())))


if __name__ == "__main__":
    main()
