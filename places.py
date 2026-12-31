"""Turn a search (city, state, ZIP or country) into a point and its nearest city.

Everything is looked up in the files under data/, so searches are never sent to another service.
"""

import csv
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

USER_AGENT = "alpr-map-app/2.0"
DATA = Path(__file__).parent / "data"
LARGE_CITY = 100_000  # population
SAME_CITY_MILES = 50  # how far a town may be from the center of the city it is named after
CLOSE_MILES = 2.5  # a city this close to a ZIP code wins over the ZIP code's postal city
EARTH_MILES = 3958.8


class AddressError(ValueError):
    """The search looks like a street address, which the app does not accept."""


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


def simplify(name):
    """Spelling-insensitive form of a place name: "Saint-Denis" and "st denis" match."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", re.sub(r"[.']", "", text)).split())
    for word, short in (("saint", "st"), ("fort", "ft"), ("mount", "mt")):
        text = re.sub(rf"\b{word}\b", short, text)
    text = text.removeprefix("city of ")
    return ALIASES.get(text, text)


ALIASES = {"new york": "new york city", "nyc": "new york city", "washington dc": "washington"}


def _rows(name):
    with open(DATA / name, encoding="utf-8", newline="") as file:
        return list(csv.reader(file, delimiter="\t", quoting=csv.QUOTE_NONE))


CITIES = [
    City(r[0], r[1], r[2], float(r[3]), float(r[4]), r[5], r[6], int(r[7]), r[8] == "1")
    for r in _rows("cities.tsv")
]
CITY_BY_ID = {c.id: c for c in CITIES}
COUNTRIES = dict(_rows("countries.tsv"))  # "US" -> "United States"
REGIONS = dict(_rows("regions.tsv"))  # "US.CO" -> "Colorado"

_cities_by_name = defaultdict(list)
for _city in CITIES:
    for _name in {simplify(_city.name), simplify(_city.ascii)}:
        _cities_by_name[_name].append(_city)

_zips, _towns = {}, defaultdict(list)
for _code, _town, _state, _lat, _lon in _rows("zips.tsv"):
    _zips[_code] = (_town, _state, float(_lat), float(_lon))
    _towns[simplify(_town)].append(_zips[_code])

# Names and codes of states, regions and countries, as (country, region code or None).
_us_states, _areas = {}, defaultdict(list)
for _key, _name in REGIONS.items():
    _country, _, _code = _key.partition(".")
    _areas[simplify(_name)].append((_country, _code))
    if _country == "US":
        _us_states[simplify(_name)] = _us_states[_code.lower()] = ("US", _code)
_us_states["new york"] = ("US", "NY")  # simplify() turns this name into the city's
for _code, _name in COUNTRIES.items():
    _areas[simplify(_name)].insert(0, (_code, None))
    _areas[_code.lower()].append((_code, None))
for _name, _code in (("usa", "US"), ("uk", "GB")):
    _areas[_name].append((_code, None))

NAME_COUNTS = Counter((c.country, simplify(c.ascii)) for c in CITIES)


def has_common_name(city):
    """True if another city in the same country shares this name (e.g. Springfield)."""
    return NAME_COUNTS[(city.country, simplify(city.ascii))] > 1


def city_place(city, label="", lat=None, lon=None, note=""):
    """A Place for a city, or for a point that belongs to it."""
    region = REGIONS.get(f"{city.country}.{city.admin1}", "")
    point = (city.lat, city.lon) if lat is None else (lat, lon)
    return Place(label or city.name, *point, city, region, COUNTRIES.get(city.country, ""), note)


def nearest_city(lat, lon, state, town):
    """The US city a town or ZIP code belongs to."""
    distances = [(miles(lat, lon, c.lat, c.lon), c) for c in CITIES if c.country == "US"]
    in_state = [pair for pair in distances if pair[1].admin1 == state] or distances
    distance, closest = min(in_state, key=lambda pair: pair[0])
    if distance > CLOSE_MILES:
        name = simplify(town)
        named = [p for p in in_state if p[0] <= SAME_CITY_MILES and simplify(p[1].name) == name]
        if named:
            return min(named, key=lambda pair: pair[0])[1]
    return closest


def news_city(city):
    """Where else to look for a smaller city's news: its state capital, or else the nearest large city."""
    if city.population >= LARGE_CITY:
        return None
    others = [c for c in CITIES if c.country == city.country and c.id != city.id]
    pool = [c for c in others if c.capital and c.admin1 == city.admin1]
    pool = pool or [c for c in others if c.population >= LARGE_CITY]
    return min(pool, key=lambda c: miles(city.lat, city.lon, c.lat, c.lon), default=None)


def find_place(query):
    """Look up a search. Returns None if nothing matches."""
    if zip_code := re.fullmatch(r"(\d{5})(-\d{4})?", query):
        found = _zips.get(zip_code[1])
        return _town_place(found, f"{found[0]}, {found[1]} {zip_code[1]}") if found else None

    name, comma, rest = query.partition(",")
    place = _find(simplify(query), []) if not comma else None
    if place is None and comma:
        # "Denver, CO, USA": the last part that names an area settles it, most specific first.
        for part in rest.split(","):
            if areas := _areas_named(part):
                place = _find(simplify(name), areas)
                break
    elif place is None:
        words = query.split()
        for split in range(len(words) - 1, 0, -1):  # "Denver Colorado"
            if areas := _areas_named(" ".join(words[split:])):
                place = _find(simplify(" ".join(words[:split])), areas)
                if place:
                    break
    if place is None and re.match(r"\d+\w?\s+\S", query):
        raise AddressError
    shorter = re.sub(r"\s+(usa|state)$", "", query, flags=re.IGNORECASE)
    return find_place(shorter) if place is None and shorter != query else place


def _areas_named(text):
    key = " ".join(re.sub(r"[^a-z0-9]+", " ", text.replace(".", "").lower()).split())
    state = [_us_states[key]] if key in _us_states else []
    return state + _areas.get(simplify(text), [])


def _find(name, areas):
    """A city, then an area, then a small US town with this name, inside the first area that has one."""
    if not name:
        return None
    if areas:
        for country, region in areas:
            inside = lambda c: c.country == country and region in (None, c.admin1)
            if matches := [c for c in _cities_by_name.get(name, []) if inside(c)]:
                return city_place(max(matches, key=lambda c: c.population))
            towns = [t for t in _towns.get(name, []) if country == "US" and region in (None, t[1])]
            if towns:
                return _town_place(towns[0])
        return None

    cities = _cities_by_name.get(name, [])
    largest = max(cities, key=lambda c: c.population, default=None)
    # "Washington" and "New York" mean the city, but "Delaware" and "Nevada" mean the state.
    if name in _us_states and not (largest and largest.population >= 500_000):
        return _area_place(*_us_states[name])
    for country, region in _areas.get(name, []) if len(name) > 2 else []:
        if region is None or not cities:
            return _area_place(country, region)
    if largest:
        return city_place(largest)
    return _town_place(_towns[name][0]) if name in _towns else None


def _area_place(country, region):
    """A state, region or country is shown by its most populous city."""
    inside = [c for c in CITIES if c.country == country and region in (None, c.admin1)]
    if not inside:
        return None
    city = max(inside, key=lambda c: c.population)
    area = COUNTRIES[country] if region is None else REGIONS[f"{country}.{region}"]
    return city_place(
        city, note=f"{area} covers a large area, so this shows its largest city, {city.name}."
    )


def _town_place(found, label=""):
    town, state, lat, lon = found
    return city_place(nearest_city(lat, lon, state, town), label or f"{town}, {state}", lat, lon)
