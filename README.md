# ALPR Regulation Finder

Search for a city, state, ZIP code or address to see the automated license plate readers (ALPRs) within 10 miles, a rating for the nearest city, a cited summary of local rules, and recent news. Nothing is pre-written: every result is looked up when you search.

## Run it

You need Python 3.10 or later.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Then open http://127.0.0.1:8000. The first start takes a few seconds to download the camera data.

### Turn on the AI summaries

The map, counts, ratings and news work without an account. If you use Claude Code (including the VS Code extension) on the same computer, summaries work without any setup. They count toward your Claude plan's usage limits, and this is only for testing on your own computer.

For anything other people can reach, use the Claude API, which is billed to your Claude Console account. The app prefers it when it is signed in. Sign in one of these ways before starting the app:

```
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Never put a key in the code or commit it.

| Setting | Default | Purpose |
|---|---|---|
| `MAX_SUMMARIES_PER_DAY` | `50` | Limits new summaries, and so cost. Resets when the app restarts. |
| `SUMMARY_SOURCE` | `auto` | `api` or `claude-code` allows only that one. Set `api` on a public server. |
| `CLAUDE_MODEL` | `claude-opus-5-6`, or `sonnet` with Claude Code | Model that writes the summary |
| `PORT` | `8000` | Local port |

Each summary is reused for 24 hours.

## How ratings work

The rating counts mapped cameras within 10 miles of the center of the nearest city with at least 15,000 people, even when you search for an address.

| Cameras | Rating |
|---|---|
| 0–10 | Good |
| 11–150 | Questionable |
| More than 150 | Unconstitutional |

There is one exception. If the news found by the AI summary says the city ended its ALPR contracts without replacing them, the rating becomes **Good – contract(s) cancelled**, whatever the count. It must have a source, and it does not apply to proposals, nearby agencies or a switch to another vendor. Without a summary, the rating uses the count alone.

The label is not a court ruling. The radius and limits are at the top of `cameras.py`.

Volunteers map the cameras. Some places are not fully mapped, and cameras that were switched off stay on the map until someone removes them.

## Where the data comes from

- **Cameras:** OpenStreetMap, the open database behind [DeFlock](https://deflock.org), refreshed daily (© OpenStreetMap contributors, ODbL)
- **Address lookup:** OpenStreetMap Nominatim, limited to one request per second
- **Cities:** [GeoNames](https://www.geonames.org) (CC BY 4.0)
- **Base map:** OpenFreeMap, drawn with MapLibre GL JS
- **News:** Google News search feed. If the nearest city has none, it shows the state capital, or else the nearest large city with some.
- **Summary:** Claude with web search; the links are the citations returned with its answer, or with Claude Code, links checked against its search results

## Files

- `app.py`: web server
- `places.py`: search and nearest city
- `cameras.py`: camera data and ratings
- `research.py`: news and summary
- `static/`: the page
- `tests/`: run with `python -m unittest discover tests`

`app.py` starts a development server for your own computer. Use a production server and add per-visitor limits before putting it online.
