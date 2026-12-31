"""Spending and request limits, and the small store that makes them survive restarts."""

import ipaddress
import json
import os
import threading
import time
import urllib.request
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

HOSTED = bool(os.environ.get("RENDER"))
BUDGET_USD = float(os.environ.get("SUMMARY_BUDGET_USD", "8"))  # total, ever
PER_DAY = int(os.environ.get("MAX_SUMMARIES_PER_DAY", "10"))
PER_VISITOR_HOUR = 3
RESERVE_USD = 0.75  # held before each summary, then replaced by its actual cost


class StoreError(OSError):
    """Saved totals cannot be read or written, so nothing may be spent."""


class RedisStore:
    """Upstash Redis over HTTPS. Survives restarts on hosts that wipe their disks."""

    def __init__(self, url, token):
        self.url, self.token = url, token

    def _run(self, *command):
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        request = urllib.request.Request(self.url, json.dumps(command).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.load(response)["result"]
        except (OSError, ValueError, KeyError) as error:
            raise StoreError(f"Storage failed: {error}") from error

    def get(self, key):
        return self._run("GET", key)

    def set(self, key, value, seconds):
        self._run("SET", key, value, "EX", seconds)

    def add(self, key, amount):
        return float(self._run("INCRBYFLOAT", key, amount))


class FileStore:
    """One JSON file, for a computer that keeps its disk."""

    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()

    def _change(self, change=None):
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
                now = time.time()
                data = {k: v for k, v in data.items() if v[1] is None or v[1] > now}
                if change:
                    change(data, now)
                    self.path.parent.mkdir(exist_ok=True)
                    partial = self.path.with_suffix(".tmp")
                    partial.write_text(json.dumps(data), encoding="utf-8")
                    partial.replace(self.path)
                return data
            except (OSError, ValueError) as error:
                raise StoreError(f"Storage failed: {error}") from error

    def get(self, key):
        return self._change().get(key, [None])[0]

    def set(self, key, value, seconds):
        self._change(lambda data, now: data.update({key: [value, now + seconds]}))

    def add(self, key, amount):
        def change(data, now):
            data[key] = [float(data.get(key, [0])[0]) + amount, None]

        return self._change(change)[key][0]


def open_store():
    """The configured store, or None on a host where totals would be lost."""
    url, token = os.environ.get("UPSTASH_REDIS_REST_URL"), os.environ.get("UPSTASH_REDIS_REST_TOKEN")
    if url and token:
        return RedisStore(url.strip(), token.strip())
    return None if HOSTED else FileStore(Path(__file__).parent / "cache" / "store.json")


class RateLimiter:
    """Counts recent requests per visitor, in memory only."""

    def __init__(self, seconds):
        self.seconds, self.seen, self.lock = seconds, defaultdict(deque), threading.Lock()

    def allow(self, key, limit):
        now = time.monotonic()
        with self.lock:
            if len(self.seen) > 10_000:
                for old in [k for k, times in self.seen.items() if times[-1] <= now - self.seconds]:
                    del self.seen[old]
            times = self.seen[key]
            while times and times[0] <= now - self.seconds:
                times.popleft()
            if len(times) >= limit:
                return False
            times.append(now)
            return True


def visitor(request):
    """An address to count requests by."""
    # Render sits behind Cloudflare, which sets this header. X-Forwarded-For can be faked there.
    address = (HOSTED and request.headers.get("CF-Connecting-IP")) or request.remote_addr or ""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "unknown"
    # One home or phone gets a whole IPv6 /64 network, so count it as one visitor.
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)


def reserve(store):
    """Claim a place in today's count and the budget. Returns a reason if there is none."""
    day = f"summaries:{datetime.now(timezone.utc).date()}"
    if store.add(day, 1) > PER_DAY:
        store.add(day, -1)
        return "Today's limit for new summaries has been reached. Try again tomorrow."
    if store.add("spent_usd", RESERVE_USD) > BUDGET_USD:
        store.add("spent_usd", -RESERVE_USD)
        store.add(day, -1)
        return "The budget for new summaries has been used up."
    return None


def settle(store, cost):
    """Replace a reservation with what the summary really cost."""
    store.add("spent_usd", round(cost - RESERVE_USD, 6))
