"""ALPR Regulation Finder: web server."""

import logging
import os
import urllib.parse

from flask import Flask, Response, jsonify, request

import cameras
import limits
import places
import research

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 4096
store = cameras.CameraStore()
log = logging.getLogger(__name__)

# Requests each visitor may make per minute.
PER_MINUTE = {"locate": 10, "summary": 20, "all_cameras": 40}
requests_seen = limits.RateLimiter(60)

CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "connect-src 'self' https://tiles.openfreemap.org",
        "img-src 'self' data: blob: https://tiles.openfreemap.org",
        "worker-src 'self' blob:",
        "style-src 'self' 'unsafe-inline'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)


def error(status, code, message):
    return jsonify(error=code, message=message), status


@app.before_request
def check_request():
    if request.method == "POST":
        # Other websites must not be able to spend the budget through their visitors.
        origin = request.headers.get("Origin")
        other_site = origin and urllib.parse.urlsplit(origin).netloc != request.host
        if other_site or request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return error(403, "forbidden", "This request came from another website.")
    limit = PER_MINUTE.get(request.endpoint)
    if limit and not requests_seen.allow((request.endpoint, limits.visitor(request)), limit):
        return error(429, "too_many", "Too many requests. Wait a minute and try again.")


@app.after_request
def add_headers(response):
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if limits.HOSTED:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/privacy")
def privacy():
    return app.send_static_file("privacy.html")


@app.get("/api/cameras")
def all_cameras():
    if not store.payload:
        return error(503, "loading", "Camera data is still loading.")
    response = Response(store.payload, mimetype="application/json")
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.post("/api/locate")  # POST keeps searches out of server logs
def locate():
    body = request.get_json(silent=True)
    query = body.get("q") if isinstance(body, dict) else None
    query = " ".join(query.split())[:200] if isinstance(query, str) else ""
    if not query:
        return error(400, "empty", "Enter a city, state, or ZIP code.")
    if not store.rows:
        return error(503, "loading", "Camera data is still loading. Try again in a few seconds.")
    try:
        place = places.find_place(query)
    except places.AddressError:
        return error(400, "address", "Street addresses aren’t supported. Enter a city, state, or ZIP code.")
    if place is None:
        return error(404, "not_found", f"No place found for “{query}”. Try a larger city nearby.")

    city = place.city
    nearby = store.near(place.lat, place.lon)
    city_count = len(store.near(city.lat, city.lon))
    return jsonify(
        label=place.label,
        lat=place.lat,
        lon=place.lon,
        note=place.note,
        count=len(nearby),
        makers=cameras.top_makers(nearby),
        radius_miles=cameras.RADIUS_MILES,
        updated=int(store.updated),
        news=research.news_links(place),
        city={
            "id": city.id,
            "name": city.name,
            "region": place.region or place.country,
            "count": city_count,
            "rating": cameras.rate(city_count),
        },
    )


@app.post("/api/summary/<city_id>")
def summary(city_id):
    # Only listed cities are accepted, so no text from visitors ever reaches Claude.
    city = places.CITY_BY_ID.get(city_id)
    if city is None:
        return error(404, "unknown_city", "Search for this city first.")
    try:
        result = research.summarize(places.city_place(city), limits.visitor(request))
        return jsonify(**result, rating=cameras.CANCELLED_RATING if result["cancelled"] else None)
    except research.SummaryError as problem:
        if problem.code != "queued":
            log.warning("Summary failed: %s", problem.__cause__ or problem)
        return error(503, problem.code, str(problem))
    except limits.StoreError as problem:
        log.error("%s", problem)
        return error(503, "failed", "Summaries are unavailable right now.")


def main():
    """Development server for this computer only. On a host, use gunicorn."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    store.start()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), threaded=True)


if __name__ == "__main__":
    main()
