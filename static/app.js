import * as maplibregl from "./vendor/maplibre-gl.mjs";

const WORLD = { center: [-40, 30], zoom: 1.6 };
const METERS_PER_MILE = 1609.344;
const DOT_COLOR = "#a855f7";
const DOT_MIN_ZOOM = 7; // about the size of a state
const DEFAULT_HINT = "See the license plate readers within 10 miles, and the rules that cover them.";
const SUMMARY_WAIT = "Searching the web and summarizing what it finds. This can take a minute or two.";
const CONTRACT_WAIT = "Checking the news for cancelled contracts…";
const NEWS_WAIT = "Finding relevant articles…";
const QUEUE_SECONDS = 8; // between checks while another summary is being written
const FINAL_ERRORS = ["daily_limit", "visitor_limit", "resting", "not_configured"]; // trying again will not help

const $ = (id) => document.getElementById(id);
const number = (value) => value.toLocaleString("en-US");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Create an element with optional text and append it to an optional parent. */
function el(tag, text, parent, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  if (parent) parent.appendChild(node);
  return node;
}

/** Link to an outside page. Only web addresses become clickable. */
function link(text, url, parent) {
  const node = el("a", text, parent);
  if (/^https?:\/\//i.test(url)) {
    node.href = url;
    node.target = "_blank";
    node.rel = "noopener noreferrer";
  }
  return node;
}

/** Fetch JSON. Failed requests throw an error carrying the server's code and message. */
async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw Object.assign(new Error("Could not reach the app's server."), { code: "offline" });
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(body.message || "Something went wrong."), { code: body.error });
  }
  return body;
}

/* ---------- Map ---------- */

let map = null;

/** A circle on the ground as a GeoJSON polygon. */
function circle(lon, lat, miles) {
  const angular = (miles * METERS_PER_MILE) / 6371008.8;
  const phi = (lat * Math.PI) / 180;
  const ring = Array.from({ length: 97 }, (_, step) => {
    const bearing = (step / 96) * 2 * Math.PI;
    const phi2 = Math.asin(Math.sin(phi) * Math.cos(angular) + Math.cos(phi) * Math.sin(angular) * Math.cos(bearing));
    const delta = Math.atan2(
      Math.sin(bearing) * Math.sin(angular) * Math.cos(phi),
      Math.cos(angular) - Math.sin(phi) * Math.sin(phi2),
    );
    return [lon + (delta * 180) / Math.PI, (phi2 * 180) / Math.PI];
  });
  return { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [ring] } };
}

const collection = (features = []) => ({ type: "FeatureCollection", features });

async function loadCameras() {
  for (;;) {
    try {
      return await api("api/cameras");
    } catch (error) {
      if (error.code !== "loading") throw error;
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  }
}

function showCameraPopup(event, cameras) {
  const { i } = event.features[0].properties;
  const content = el("div", "", null, "popup");
  el("strong", cameras.makers[cameras.maker[i]] || "License plate reader", content);
  const operator = cameras.operators[cameras.operator[i]];
  if (operator) el("span", `Operator: ${operator}`, content);
  link("View on OpenStreetMap", `https://www.openstreetmap.org/node/${cameras.id[i]}`, content);
  new maplibregl.Popup().setLngLat([cameras.lon[i], cameras.lat[i]]).setDOMContent(content).addTo(map);
}

/** Show the worldwide total only while the map is too far out to show dots. */
function updateTotal() {
  const zoomedOut = map && map.getZoom() < DOT_MIN_ZOOM;
  $("total").hidden = !zoomedOut || !$("total").textContent || document.body.classList.contains("results");
}

async function startMap() {
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  map = new maplibregl.Map({
    container: "map",
    style: `https://tiles.openfreemap.org/styles/${dark ? "dark" : "positron"}`,
    ...WORLD,
    attributionControl: { compact: true },
  });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
  const [cameras] = await Promise.all([loadCameras(), map.once("load")]);

  map.addSource("radius", { type: "geojson", data: collection() });
  map.addLayer({ id: "radius-fill", type: "fill", source: "radius", paint: { "fill-color": "#3d9bff", "fill-opacity": 0.1 } });
  map.addLayer({ id: "radius-line", type: "line", source: "radius", paint: { "line-color": "#3d9bff", "line-width": 2 } });

  const features = cameras.id.map((_, i) => ({
    type: "Feature",
    properties: { i },
    geometry: { type: "Point", coordinates: [cameras.lon[i], cameras.lat[i]] },
  }));
  map.addSource("cameras", { type: "geojson", data: collection(features) });
  map.addLayer({
    id: "cameras",
    type: "circle",
    source: "cameras",
    minzoom: DOT_MIN_ZOOM,
    paint: {
      "circle-color": DOT_COLOR,
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 7, 2.2, 10, 4, 14, 7],
      "circle-opacity": ["interpolate", ["linear"], ["zoom"], 7, 0.65, 9, 0.85],
      "circle-stroke-color": "#ffffff",
      "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 9, 0, 12, 1],
    },
  });
  map.on("click", "cameras", (event) => showCameraPopup(event, cameras));
  map.on("mouseenter", "cameras", () => (map.getCanvas().style.cursor = "pointer"));
  map.on("mouseleave", "cameras", () => (map.getCanvas().style.cursor = ""));

  $("total").textContent = `${number(cameras.id.length)} mapped cameras worldwide. Zoom in to see them.`;
  map.on("zoom", updateTotal);
  updateTotal();
}

const mapReady = startMap().catch((error) => {
  console.error(error);
  map = null;
  $("map").replaceChildren(el("p", "The map could not be loaded. Search still works.", null, "map-error"));
});

async function showOnMap(place) {
  await mapReady;
  if (!map) return;
  map.resize();
  if (!place) {
    map.getSource("radius").setData(collection());
    map.flyTo({ ...WORLD, animate: !reducedMotion });
    return;
  }
  const area = circle(place.lon, place.lat, place.radius_miles);
  map.getSource("radius").setData(collection([area]));
  const bounds = new maplibregl.LngLatBounds();
  area.geometry.coordinates[0].forEach((point) => bounds.extend(point));
  map.fitBounds(bounds, { padding: { top: 90, bottom: 20, left: 20, right: 20 }, animate: !reducedMotion });
}

/* ---------- Results ---------- */

let currentSearch = 0; // lets slow replies for an earlier search be ignored

function renderRating({ color, label }) {
  $("badge").className = color;
  $("badge").textContent = label;
}

/** Add numbered links to the sources behind a sentence. */
function addSourceLinks(item, sources, parent) {
  item.sources.forEach((n) => {
    const mark = link(`[${n}]`, sources[n - 1].url, el("sup", "", parent));
    mark.title = sources[n - 1].title;
  });
}

function renderPlace(place) {
  const { city } = place;
  $("num").textContent = number(place.count);
  $("numlbl").textContent = `mapped ALPRs near ${place.label}`;
  $("makers").replaceChildren();
  place.makers.forEach(([maker, count]) => {
    const row = el("li", "", $("makers"));
    el("span", maker, row);
    el("span", number(count), row);
  });
  const updated = new Date(place.updated * 1000).toLocaleDateString("en-US", { dateStyle: "medium" });
  $("basis").textContent = [place.note, `Camera data from ${updated}.`].filter(Boolean).join(" ");

  renderRating(city.rating);
  $("mtitle").textContent = [city.name, city.region].filter(Boolean).join(", ");
  $("rated").textContent = `Rated for ${city.name}: ${number(city.count)} mapped cameras within ${place.radius_miles} miles of the city center.`;
}

function renderSummary({ sections, sources, generated, cancelled, rating }) {
  $("contract").textContent = cancelled ? cancelled.text : "No contract cancelled without a replacement was found, so the rating uses the camera count.";
  if (cancelled) {
    renderRating(rating);
    addSourceLinks(cancelled, sources, $("contract"));
  }
  const body = $("mbody");
  body.replaceChildren();
  sections.forEach((section) => {
    el("h4", section.heading, body);
    const list = el("ul", "", body);
    section.items.forEach((item) => {
      const row = el("li", item.text, list);
      addSourceLinks(item, sources, row);
    });
  });
  el("h4", "Sources", body);
  const list = el("ol", "", body);
  sources.forEach((source) => link(source.title, source.url, el("li", "", list)));
  const time = new Date(generated).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
  el("p", `Written by AI from the sources above on ${time}. Check the sources before relying on it.`, body, "small");
}

function renderSummaryError(error, place, search) {
  $("contract").textContent = "Could not check for cancelled contracts, so the rating uses the camera count only.";
  const notice = el("div", "", null, "notice");
  if (error.code === "not_configured") {
    el("strong", "AI summaries are not set up yet", notice);
    el("div", "The README explains how to turn them on. The map, camera count and rating still work.", notice);
  } else {
    el("strong", "The summary is not available", notice);
    el("div", error.message, notice);
  }
  if (!FINAL_ERRORS.includes(error.code)) {
    const retry = el("button", "Try again", notice);
    retry.type = "button";
    retry.addEventListener("click", () => loadSummary(place, search));
  }
  $("mbody").replaceChildren(notice);
}

async function loadSummary(place, search) {
  const { city } = place;
  $("news").replaceChildren(el("li", NEWS_WAIT, null, "working"));
  $("contract").textContent = CONTRACT_WAIT;
  $("mbody").replaceChildren(el("p", SUMMARY_WAIT, null, "working"));
  for (;;) {
    try {
      const summary = await api(`api/summary/${city.id}`, { method: "POST" });
      if (search !== currentSearch) return;
      renderSummary(summary);
      renderNews(place, summary.news, summary.news.length ? "" : `No recent ALPR articles found for ${city.name}.`);
      return;
    } catch (error) {
      if (search !== currentSearch) return;
      if (error.code !== "queued") {
        renderSummaryError(error, place, search);
        renderNews(place, [], "Articles are found along with the AI summary, which is not available right now.");
        return;
      }
      $("mbody").replaceChildren(el("p", error.message, null, "working"));
    }
    await new Promise((resolve) => setTimeout(resolve, QUEUE_SECONDS * 1000));
    if (search !== currentSearch) return;
  }
}

function renderArticle(article) {
  const item = el("li", "", $("news"));
  link(article.title, article.url, item);
  const site = new URL(article.url).hostname.replace(/^www\./, "");
  const [year, month, dayOfMonth] = article.date.split("-");
  const format = { year: "numeric", month: "short", day: dayOfMonth && "numeric" };
  const day = article.date && new Date(year, month - 1, dayOfMonth || 1).toLocaleDateString("en-US", format);
  el("span", [site, day].filter(Boolean).join(" · "), item);
  el("p", article.text, item);
}

/** Articles found while writing the summary, those about the city first. */
function renderNews(place, articles, message) {
  const own = articles.filter((article) => !article.nearby);
  const nearby = articles.filter((article) => article.nearby);
  $("news").replaceChildren();
  if (message) el("li", message, $("news"));
  own.forEach(renderArticle);
  if (nearby.length) {
    el("li", own.length ? "From nearby:" : `No recent news found for ${place.city.name}. Here’s recent news from nearby:`, $("news"));
    nearby.forEach(renderArticle);
  }
  const more = el("li", "", $("news"), "more");
  place.news.forEach(({ name, url }) => link(`Search Google News for ${name}`, url, more));
}

function setResultsVisible(visible) {
  document.body.classList.toggle("results", visible);
  ["cols", "foot", "back"].forEach((id) => ($(id).hidden = !visible));
  updateTotal();
}

/* ---------- Search ---------- */

async function search(query) {
  const id = ++currentSearch;
  $("hint").textContent = "Looking up that place…";
  $("go").disabled = true;
  try {
    const place = await api("api/locate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q: query }),
    });
    if (id !== currentSearch) return;
    $("hint").textContent = "";
    renderPlace(place);
    setResultsVisible(true);
    window.scrollTo({ top: 0 });
    showOnMap(place);
    loadSummary(place, id);
  } catch (error) {
    if (id === currentSearch) $("hint").textContent = error.message;
  } finally {
    if (id === currentSearch) $("go").disabled = false;
  }
}

function showWorld() {
  currentSearch += 1;
  setResultsVisible(false);
  $("go").disabled = false;
  $("q").value = "";
  $("hint").textContent = DEFAULT_HINT;
  showOnMap(null);
}

/** The search after "#" in the address bar, which browsers never send to the server. */
function queryFromUrl() {
  try {
    return decodeURIComponent(location.hash.slice(1)).trim();
  } catch {
    return ""; // a mistyped link
  }
}

/** Show whatever the address bar asks for, so results can be linked to and Back works. */
function openFromUrl() {
  const query = queryFromUrl();
  if (!query) return showWorld();
  $("q").value = query;
  return search(query);
}

$("bar").addEventListener("submit", (event) => {
  event.preventDefault();
  const query = $("q").value.trim();
  if (!query) {
    $("hint").textContent = "Enter a city, state, or ZIP code.";
    return;
  }
  history.pushState(null, "", `#${encodeURIComponent(query)}`);
  search(query);
});
$("back").addEventListener("click", () => {
  history.pushState(null, "", location.pathname);
  showWorld();
});
window.addEventListener("popstate", openFromUrl);

$("hint").textContent = DEFAULT_HINT;
if (location.hash) openFromUrl();
