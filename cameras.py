"""ALPR locations from OpenStreetMap, the open database behind DeFlock's map."""

import csv
import gzip
import io
import json
import logging
import math
import threading
import time
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from pathlib import Path

from places import USER_AGENT, miles

RADIUS_MILES = 10
GOOD_MAX = 10
QUESTIONABLE_MAX = 150
CANCELLED_RATING = {"color": "green", "label": "Good – contract(s) cancelled"}
REFRESH_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 10 * 60
MIN_EXPECTED = 10_000  # a smaller download is treated as a failed one

OVERPASS_SERVERS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
OVERPASS_QUERY = (
    '[out:csv(::id,::lat,::lon,"manufacturer","operator";false;"|")][timeout:120];'
    'node["surveillance:type"="ALPR"];out;'
)

# A copy that ships with the app, so it works at once even if the download servers do not answer.
SNAPSHOT = Path(__file__).parent / "data" / "cameras.csv.gz"

log = logging.getLogger(__name__)


def rate(count):
    """Rate a city by the number of cameras near its center."""
    if count <= GOOD_MAX:
        return {"color": "green", "label": "Good"}
    if count <= QUESTIONABLE_MAX:
        return {"color": "yellow", "label": "Questionable"}
    return {"color": "red", "label": "Unconstitutional"}


def parse(text):
    """Parse the Overpass CSV into (id, lat, lon, manufacturer, operator) rows."""
    rows = []
    for row in csv.reader(io.StringIO(text), delimiter="|"):
        try:
            rows.append((int(row[0]), float(row[1]), float(row[2]), row[3].strip(), row[4].strip()))
        except (ValueError, IndexError):
            continue
    return rows


def pack(text, updated):
    """Compress a download, keeping its date in the gzip header (file dates change when copied)."""
    return gzip.compress(text.encode(), mtime=int(updated))


def unpack(data):
    return gzip.decompress(data).decode(), int.from_bytes(data[4:8], "little")


class CameraStore:
    """Keeps every mapped ALPR in memory, with a copy on disk that is refreshed daily."""

    def __init__(self, path=Path(__file__).parent / "cache" / "cameras.csv.gz"):
        self.path = path
        self.rows = []
        self.payload = b""  # gzipped JSON for the browser
        self.updated = 0

    def start(self):
        for path in (self.path, SNAPSHOT):
            try:
                self._use(*unpack(path.read_bytes()))
                break
            except FileNotFoundError:
                continue
            except (OSError, EOFError, ValueError, zlib.error):
                log.warning("Ignoring an unreadable camera file: %s", path.name)
        threading.Thread(target=self._refresh_forever, daemon=True).start()

    def near(self, lat, lon):
        """Cameras within RADIUS_MILES of a point."""
        lat_span = RADIUS_MILES / 69
        lon_span = lat_span / max(0.01, math.cos(math.radians(lat)))
        return [
            r
            for r in self.rows
            if abs(r[1] - lat) <= lat_span * 1.01
            and min(abs(r[2] - lon), 360 - abs(r[2] - lon)) <= lon_span * 1.01
            and miles(lat, lon, r[1], r[2]) <= RADIUS_MILES
        ]

    def _use(self, text, updated):
        rows = parse(text)
        if len(rows) < max(MIN_EXPECTED, len(self.rows) // 2):
            raise ValueError(f"only {len(rows)} cameras in the download")
        makers, operators = {}, {}
        columns = {
            "id": [r[0] for r in rows],
            "lat": [r[1] for r in rows],
            "lon": [r[2] for r in rows],
            "maker": [makers.setdefault(r[3], len(makers)) for r in rows],
            "operator": [operators.setdefault(r[4], len(operators)) for r in rows],
        }
        columns |= {"makers": list(makers), "operators": list(operators)}
        self.payload = gzip.compress(json.dumps(columns, separators=(",", ":")).encode(), 6)
        self.rows, self.updated = rows, updated

    def _refresh_forever(self):
        while True:
            wait = self.updated + REFRESH_SECONDS - time.time()
            if wait > 0:
                time.sleep(wait)
            if not self._download():
                time.sleep(RETRY_SECONDS)

    def _download(self):
        body = urllib.parse.urlencode({"data": OVERPASS_QUERY}).encode()
        for server in OVERPASS_SERVERS:
            try:
                request = urllib.request.Request(server, body, {"User-Agent": USER_AGENT})
                with urllib.request.urlopen(request, timeout=150) as response:
                    text = response.read().decode()
                self._use(text, time.time())
                self.path.parent.mkdir(exist_ok=True)
                partial = self.path.with_suffix(".tmp")
                partial.write_bytes(pack(text, self.updated))
                partial.replace(self.path)
                log.info("Loaded %d cameras", len(self.rows))
                return True
            except (OSError, ValueError) as error:
                log.warning("Camera download from %s failed: %s", server, error)
        return False


def top_makers(rows, limit=4):
    return Counter(r[3] or "Unknown maker" for r in rows).most_common(limit)
