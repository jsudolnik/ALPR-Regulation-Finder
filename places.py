"""Turn a search (city, state, ZIP or address) into a point and its nearest city."""

import csv
import json
import math
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

USER_AGENT = "alpr-map-app/2.0"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
REGION_TYPES = {"state", "province", "region", "territory", "country"}
LARGE_CITY = 100_000  # population
SAME_CITY_KM = 80  # how far a point may be from the center of the city it belongs to
EARTH_MILES = 3958.8
KM_PER_MILE = 1.609344


@dataclass(frozen=True)
class City:
    id: str
    name: str
    ascii: str
    lat: float
    lon: float
    country: str
    admin1: str
    population: int
    capital: bool


@dataclass(frozen=True)
class Place:
    label: str
    lat: float
    lon: float
    city: City
    region: str
    country: str
    note: str = ""


def miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles."""
    a1, a2 = math.radians(lat1), math.radians(lat2)
    h = (
        math.sin((a2 - a1) / 2) ** 2
        + math.cos(a1) * math.cos(a2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_MILES * math.asin(min(1, math.sqrt(h)))


def normalize(name):
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"^city of | city$", "", text).strip()


def load_cities(path=Path(__file__).parent / "data" / "cities.tsv"):
    with open(path, encoding="utf-8", newline="") as file:
        rows = csv.reader(file, delimiter="\t", quoting=csv.QUOTE_NONE)
        return [
            City(r[0], r[1], r[2], float(r[3]), float(r[4]), r[5], r[6], int(r[7]), r[8] == "1")
            for r in rows
        ]


CITIES = load_cities()
NAME_COUNTS = Counter((c.country, normalize(c.ascii)) for c in CITIES)


def has_common_name(city):
    """True if another city in the same country shares this name (e.g. Springfield)."""
    return NAME_COUNTS[(city.country, normalize(city.ascii))] > 1


def nearest_city(lat, lon, country, names=()):
    """The city a point belongs to by name, or else the closest one with 15,000+ people."""
    distances = [(miles(lat, lon, c.lat, c.lon), c) for c in CITIES]
    wanted = {normalize(n) for n in names if n} - {""}
    named = [
        (distance, city)
        for distance, city in distances
        if distance * KM_PER_MILE <= SAME_CITY_KM
        and city.country == country
        and wanted & {normalize(city.name), normalize(city.ascii)}
    ]
    same_country = [pair for pair in distances if pair[1].country == country]
    return min(named or same_country or distances, key=lambda pair: pair[0])[1]


def news_alternatives(place, limit=3):
    """Where to look when a city has no news: its state capital, then the nearest large cities."""
    home = place.city
    others = [c for c in CITIES if c.country == home.country and c.id != home.id]
    others.sort(key=lambda c: miles(home.lat, home.lon, c.lat, c.lon))
    capital = [c for c in others if c.capital and c.admin1 == home.admin1][:1]
    large = [c for c in others if c.population >= LARGE_CITY and c not in capital][:limit]
    return [
        replace(place, city=c, region=place.region if c.admin1 == home.admin1 else "")
        for c in capital + large
    ]


def largest_city(result):
    """The most populous city in a state, province or country."""
    address = result["address"]
    country = address.get("country_code", "").upper()
    code = address.get("ISO3166-2-lvl4", "").removeprefix("US-")
    if country == "US" and result["addresstype"] == "state":
        inside = [c for c in CITIES if c.country == "US" and c.admin1 == code]
    elif result["addresstype"] == "country":
        inside = [c for c in CITIES if c.country == country]
    else:
        south, north, west, east = map(float, result["boundingbox"])
        inside = [
            c
            for c in CITIES
            if c.country == country and south <= c.lat <= north and west <= c.lon <= east
        ]
    return max(inside, key=lambda c: c.population, default=None)


_geocode_lock = threading.Lock()
_last_request = 0.0


def _nominatim(**params):
    """Call OpenStreetMap's geocoder, keeping to its limit of one request per second."""
    global _last_request
    query = urllib.parse.urlencode(
        {"format": "jsonv2", "limit": 1, "addressdetails": 1, "accept-language": "en", **params}
    )
    request = urllib.request.Request(f"{NOMINATIM}?{query}", headers={"User-Agent": USER_AGENT})
    with _geocode_lock:
        time.sleep(max(0, _last_request + 1.1 - time.monotonic()))
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.load(response)
        finally:
            _last_request = time.monotonic()


@lru_cache(maxsize=2000)
def find_place(query):
    """Look up a search. Returns None if nothing matches."""
    results = []
    if re.fullmatch(r"\d{5}(-\d{4})?", query):
        results = _nominatim(postalcode=query[:5], countrycodes="us")
    results = results or _nominatim(q=query)
    if results:
        return to_place(results[0])
    # Not every house number is on the map, so fall back to the rest of the address.
    street, _, rest = query.partition(",")
    results = _nominatim(q=rest.strip()) if rest.strip() else []
    if not results:
        return None
    place = to_place(results[0])
    note = f"“{street.strip()}” was not found, so this shows {place.label}."
    return replace(place, note=" ".join(filter(None, [note, place.note])))


def to_place(result):
    address = result.get("address", {})
    lat, lon = float(result["lat"]), float(result["lon"])
    country = address.get("country_code", "").upper()
    region = address.get("state") or address.get("province") or address.get("region") or ""
    country_name = address.get("country", "")

    if result.get("addresstype") in REGION_TYPES:
        city = largest_city(result)
        if city:
            area = result.get("name") or region or country_name
            note = f"{area} covers a large area, so this shows its largest city, {city.name}."
            return Place(city.name, city.lat, city.lon, city, region, country_name, note)

    names = [address.get(k) for k in ("city", "town", "municipality", "village")]
    city = nearest_city(lat, lon, country, names)
    if city.country != country:
        region = country_name = ""  # the address is not in the city's country

    # A search for the city itself uses the city center, so both counts agree.
    if normalize(result.get("name", "")) in {normalize(city.name), normalize(city.ascii)} and (
        result.get("category") in {"boundary", "place"}
    ):
        return Place(city.name, city.lat, city.lon, city, region, country_name)

    label = ", ".join(result["display_name"].split(", ")[:3])
    if address.get("house_number") and address.get("road"):
        label = f"{address['house_number']} {address['road']}"
    return Place(label, lat, lon, city, region, country_name)
