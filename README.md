# ALPR Regulation Finder

Search for a city, state or ZIP code to see the automated license plate readers (ALPRs) within 10 miles, a rating for the nearest city, a cited summary of local rules, and links to recent news. Street addresses are not accepted.

## Run it

You need Python 3.14.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Then open http://127.0.0.1:8000. The app starts with the camera data in `data/cameras.csv.gz` and downloads a newer copy in the background.

### Turn on the AI summaries

The map, counts and ratings work without an account. News articles come with the summaries. If you use Claude Code (including the VS Code extension) on the same computer, summaries work without any setup. They count toward your Claude plan's usage limits, and this is only for testing on your own computer.

For anything other people can reach, use the Claude API, which is billed to your Claude Console account. The app prefers it when it is signed in. Sign in one of these ways before starting the app:

```
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Never put a key in the code or commit it.

| Setting | Default | Purpose |
|---|---|---|
| `SUMMARY_BUDGET_USD` | `8` | Most the app may ever spend on summaries |
| `MAX_SUMMARIES_PER_DAY` | `10` | New summaries a day, for all visitors together |
| `SUMMARY_SOURCE` | `auto` | `api` or `claude-code` allows only that one. Set `api` on a public server. |
| `CLAUDE_MODEL` | `claude-sonnet-5-6`, or `sonnet` with Claude Code | Model that writes the summary |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | none | Storage for summaries and spending totals. Required on Render. |
| `PORT` | `8000` | Local port |

Each summary is reused for a week.

## Put it online

`render.yaml` sets up a free [Render](https://render.com) web service. Render's free plan erases files whenever the app sleeps, so summaries and spending totals are kept in a free [Upstash](https://upstash.com) Redis database. Without one, the app refuses to write paid summaries on Render.

Enter `ANTHROPIC_API_KEY`, `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` in Render's environment settings. For a service made by hand, also set `SUMMARY_SOURCE` to `api`, the build command to `pip install -r requirements.txt` and the start command to `gunicorn app:app`.

## Spending limits

- 3 new summaries an hour for each visitor, 10 a day for everyone, one at a time. Saved summaries are free and do not count.
- $0.75 is set aside before each summary and replaced by its estimated cost afterwards. When less than that is left in the budget, no more are written.
- A city whose summary fails after costing money is not tried again for an hour.
- If the totals cannot be read or saved, nothing is spent.

Costs are estimates from the token counts Claude reports. Turn off auto-reload in the Claude Console so that the prepaid balance is a second, firm limit. To allow more spending later, raise `SUMMARY_BUDGET_USD`.

## How ratings work

The rating counts mapped cameras within 10 miles of the center of the nearest city with at least 15,000 people, even when you search for a smaller town or a ZIP code.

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
- **Cities, states and ZIP codes:** [GeoNames](https://www.geonames.org) (CC BY 4.0), stored in `data/`. Searches are not sent to any other service.
- **Base map:** OpenFreeMap, drawn with MapLibre GL JS
- **News:** articles Claude finds while writing the summary. Titles, links and dates come from its search results. If a city has few, articles from nearby are added and marked. Links to Google News searches are shown below them.
- **Summary:** Claude with web search; the links are the citations returned with its answer, or with Claude Code, links checked against its search results

## Files

- `app.py`: web server
- `places.py`: search and nearest city
- `cameras.py`: camera data and ratings
- `research.py`: summary and news links
- `limits.py`: request limits, budget and storage
- `gunicorn.conf.py`, `render.yaml`: production settings
- `static/`: the page
- `tests/`: run with `python -m unittest discover tests`

`python app.py` starts a development server for your own computer. Use `gunicorn app:app` anywhere else, with one worker, because request limits are kept in memory.
