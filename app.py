"""ALPR Regulation Finder: web server."""

import logging
import os

from flask import Flask, Response, jsonify, request

import cameras
import places
import research

app = Flask(__name__, static_folder="static", static_url_path="")
store = cameras.CameraStore()
log = logging.getLogger(__name__)

# Cities that have been searched for. Summaries are only written for these, so the
# summary endpoint cannot be used to send arbitrary text to Claude.
searched = {}


def error(status, code, message):
    return jsonify(error=code, message=message), status


@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/api/cameras")
def all_cameras():
    if not store.payload:
        return error(503, "loading", "Camera data is still loading.")
    response = Response(store.payload, mimetype="application/json")
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.get("/api/locate")
def locate():
    query = " ".join(request.args.get("q", "").split())[:200]
    if not query:
        return error(400, "empty", "Enter a city, state, ZIP code, or address.")
    if not store.rows:
        return error(503, "loading", "Camera data is still loading. Try again in a few seconds.")
    try:
        place = places.find_place(query)
    except OSError:
        log.exception("Address lookup failed")
        return error(502, "lookup_failed", "The address lookup service is unavailable. Try again shortly.")
    if place is None:
        return error(404, "not_found", f"No place found for “{query}”.")

    city = place.city
    searched[city.id] = place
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
        city={
            "id": city.id,
            "name": city.name,
            "region": place.region or place.country,
            "count": city_count,
            "rating": cameras.rate(city_count),
        },
    )


@app.get("/api/news/<city_id>")
def news(city_id):
    if city_id not in searched:
        return error(404, "unknown_city", "Search for this city first.")
    try:
        name, articles = research.find_news(searched[city_id])
        return jsonify(city=name, articles=articles)
    except (OSError, research.ET.ParseError):
        log.exception("News lookup failed")
        return error(502, "news_failed", "News is unavailable right now.")


@app.post("/api/summary/<city_id>")
def summary(city_id):
    if city_id not in searched:
        return error(404, "unknown_city", "Search for this city first.")
    try:
        result = research.summarize(searched[city_id])
        return jsonify(**result, rating=cameras.CANCELLED_RATING if result["cancelled"] else None)
    except research.SummaryError as problem:
        log.warning("Summary for %s: %s", city_id, problem)
        return error(503, problem.code, str(problem))


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    store.start()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), threaded=True)


if __name__ == "__main__":
    main()
