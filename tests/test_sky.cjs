const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function makeNode() {
  const children = [];
  return {
    children,
    append(...items) { children.push(...items); },
    replaceChildren(...items) { children.length = 0; children.push(...items); },
    set textContent(value) { this._text = value; if (value === "") children.length = 0; },
    get textContent() { return this._text ?? ""; },
  };
}

function setupRender(fetch) {
  const nodes = new Map();
  function querySelector(selector) {
    if (!nodes.has(selector)) nodes.set(selector, makeNode());
    return nodes.get(selector);
  }
  querySelector("#coordinates").elements = { timezone: {} };
  for (const selector of ["#location-form", "#site"]) querySelector(selector).addEventListener = () => {};
  querySelector("#event-template").content = { cloneNode: () => ({ querySelector }) };
  const drawn = [];
  const anchor = { click() { this.clicked = true; } };
  const canvas = {
    getContext: () => ({ fillRect() {}, fillText: (text) => drawn.push(text) }),
    toDataURL: () => "data:image/png;base64,fixture",
  };
  const context = vm.createContext({
    AbortController,
    fetch,
    document: {
      addEventListener() {},
      querySelector,
      createElement: (tag) => {
        if (tag === "canvas") return canvas;
        const node = makeNode();
        if (tag === "a") {
          node.click = function () {
            anchor.download = this.download;
            anchor.clicked = true;
          };
        }
        return node;
      },
    },
  });
  vm.runInContext(readFileSync(join(__dirname, "../callisto/static/sky.js"), "utf8"), context);
  return { render: context.render, loadLocalForecast: context.loadLocalForecast, querySelector, drawn, anchor };
}

test("London's repeated local hour has distinct offsets on the event card", () => {
  const { render, querySelector } = setupRender();
  const first = "2026-10-25T00:30:00Z", second = "2026-10-25T01:30:00Z";
  render({
    timezone: "Europe/London", observing_date: "2026-10-24", iss_status: "ready",
    events: [{ target: "Venus", window_start: first, window_end: second, look_time: second,
      azimuth_deg: 0, elevation_deg: 0, look_cloud_factor: null, cloud_factor: null,
      observability: { score: null, elevation_factor: 0, moonlight_penalty: 0, moon_separation_deg: 90 } }],
  }, "Greenwich");
  const [start, end] = querySelector(".window").textContent.split(" – ");
  assert.notEqual(start, end);
  assert.ok(querySelector(".exact-look-time").textContent.includes(end));
});

test("meteor showers distinguish local windows from upcoming calendar peaks", () => {
  const { render, querySelector } = setupRender();
  const forecast = { timezone: "Europe/London", observing_date: "2026-12-13", iss_status: "ready", events: [] };
  const source_url = "https://www.imo.net/calendar/";
  render({ ...forecast, meteor_showers: [
    { name: "Geminids", peak_night: "2026-12-13", source_url, cloud_factor: 0,
      window_start: "2026-12-13T22:00:00Z", window_end: "2026-12-14T04:00:00Z" },
    { name: "Quadrantids", peak_night: "2027-01-03", source_url },
  ] }, "Greenwich");
  const [tonight, upcoming] = querySelector("#special-event-cards").children;
  assert.match(tonight.children[2].textContent, /Local dark-sky window.*Clouds may make meteors harder to see/);
  assert.match(upcoming.children[2].textContent, /Upcoming peak/);
  assert.equal(upcoming.children[3].href, source_url);
  render(forecast, "Greenwich");
  assert.equal(querySelector("#special-events").hidden, true);
  assert.equal(querySelector("#special-event-cards").children.length, 0);
});

test("lunar eclipse cards report local visibility and omit a peak below the horizon", () => {
  const { render, querySelector } = setupRender();
  render({
    timezone: "Europe/London", observing_date: "2027-02-20", iss_status: "ready", events: [],
    eclipses: [{ name: "Penumbral lunar eclipse", kind: "lunar",
      local_status: "visible", local_phase: "penumbral",
      maximum: "2027-02-20T23:13:00Z", window_start: "2027-02-20T23:30:00Z",
      window_end: "2027-02-21T01:13:00Z", cloud_factor: null,
      source_url: "https://eclipse.gsfc.nasa.gov/OH/OH2027.html" },
    { name: "Annular solar eclipse", kind: "solar", local_status: "not_visible",
      maximum: "2027-02-06T16:00:00Z", source_url: "https://eclipse.gsfc.nasa.gov/solar.html" }],
  }, "Custom location");
  const [card, hiddenEclipse] = querySelector("#special-event-cards").children;
  assert.match(card.children[1].textContent, /Visible from your location/);
  assert.match(card.children[2].textContent, /Cloud conditions aren’t included/);
  assert.doesNotMatch(card.children[2].textContent, /Maximum at/);
  assert.match(hiddenEclipse.children[1].textContent, /Not visible from your location/);
});

test("the card distinguishes a zero viewing score from missing cloud data", () => {
  const { render, querySelector } = setupRender();
  const instant = "2026-10-25T00:30:00Z";
  for (const [score, expected] of [[0, /Probably skip it/], [null, /Check the sky first/]]) {
    render({
      timezone: "Europe/London", observing_date: "2026-10-24", iss_status: "ready",
      events: [{ target: "Venus", window_start: instant, window_end: instant, look_time: instant,
        azimuth_deg: 0, elevation_deg: 30, look_cloud_factor: score, cloud_factor: score,
        observability: { score, interval_cloud_factor: score, elevation_factor: 0.5, moonlight_penalty: 0, moon_separation_deg: 90 } }],
    }, "Greenwich");
    assert.match(querySelector(".verdict").textContent, expected);
  }
});

test("the share card includes the top three windows and their evidence status", () => {
  const { render, querySelector, drawn, anchor } = setupRender();
  const instant = "2026-10-25T00:30:00Z";
  const events = ["Overcast", "Venus", "ISS", "Venus", "Excluded"].map((target) => ({
    target, window_start: instant, window_end: instant, look_time: instant,
    azimuth_deg: 0, elevation_deg: 30, look_cloud_factor: 1, cloud_factor: 1,
    observability: { score: target === "Overcast" ? 0 : 50, data_status: "partial", elevation_factor: 0.5,
      moonlight_penalty: 0, moon_separation_deg: 90, transparency_factor: null, skyglow_factor: null },
  }));
  const result = { timezone: "Europe/London", observing_date: "2026-10-24", iss_status: "ready", events };
  render(result, "Custom location");
  assert.equal(querySelector("#events").children.length, 3);
  assert.equal(querySelector("#more-event-list").children.length, 2);
  const button = querySelector("#download-card");
  assert.equal(button.hidden, false);
  button.onclick();
  assert.deepEqual(drawn.filter((line) => ["Overcast", "Venus", "ISS", "Excluded"].includes(line)),
    ["Venus", "ISS", "Venus"]);
  assert.ok(drawn.some((line) => line.includes("Worth a try if the sky is clear")));
  assert.equal(anchor.download, "callisto-2026-10-24.png");
  assert.ok(anchor.clicked);
  render({ ...result, events: [events[0]] }, "Custom location");
  assert.match(querySelector(".verdict").textContent, /Probably skip it/);
  assert.equal(button.hidden, true);
  assert.equal(button.onclick, null);
});

test("an ISS card can compare sites and show the reachable window", async () => {
  const instant = "2014-01-23T11:18:22Z";
  const event = {
    target: "ISS", window_start: instant, window_end: "2014-01-23T11:21:48Z",
    look_time: "2014-01-23T11:20:00Z", azimuth_deg: 90, elevation_deg: 20,
    look_cloud_factor: 1, cloud_factor: 1,
    observability: { score: 30, interval_cloud_factor: 1, elevation_factor: 0.34,
      moonlight_penalty: 0, moon_separation_deg: 90 },
  };
  const location = { latitude: 40.8939, longitude: -83.8917, timezone: "America/New_York" };
  const { render, querySelector } = setupRender(async (url, options) => {
    assert.equal(url, "/v1/nearby");
    assert.deepEqual(JSON.parse(options.body), { ...location, pass_start: instant });
    return { ok: true, json: async () => ({
      status: "go", site: { name: "Replay site", travel_seconds: 900 },
      score_gain: 19, departure_time: "2014-01-23T11:00:00Z",
      ready_time: "2014-01-23T11:16:00Z", event,
    }) };
  });
  render({ timezone: location.timezone, observing_date: "2014-01-22", iss_status: "ready", nearby_available: true,
    events: [{ ...event, hourly_clouds: [{ time: "2014-01-23T11:00:00Z", cloud_pct: 10, factor: 0.9 }] }] }, "Home", location);
  const button = querySelector(".nearby-button");
  assert.equal(button.hidden, false);
  await button.onclick();
  assert.match(querySelector(".nearby-result").textContent, /Replay site.*better view.*Leave.*look/i);
  assert.match(querySelector(".direction").textContent, /Face east/);
});

test("the main card gives a plain-English verdict and hides unsupported nearby trips", () => {
  const { render, querySelector } = setupRender();
  const time = "2026-10-25T00:30:00Z";
  const event = {
    target: "ISS", window_start: time, window_end: time, look_time: time,
    azimuth_deg: 315, elevation_deg: 43, look_cloud_factor: 1, cloud_factor: 1,
    observability: { score: 61, interval_cloud_factor: 1, elevation_factor: 0.68,
      moonlight_penalty: 0, moon_separation_deg: 90, transparency_factor: 1, data_status: "complete" },
  };
  const place = { latitude: 51.4779, longitude: 0, timezone: "Europe/London" };
  querySelector(".nearby-button").hidden = true;
  render({ timezone: place.timezone, observing_date: "2026-10-24", iss_status: "ready",
    nearby_available: false, events: [event] }, "Greenwich", place);
  assert.equal(querySelector(".target").textContent, "International Space Station");
  assert.equal(querySelector(".verdict").textContent, "Worth a look");
  assert.match(querySelector(".direction").textContent, /northwest.*halfway/i);
  assert.equal(querySelector(".nearby-button").hidden, true);
  assert.equal(querySelector(".discover").hidden, false);
  assert.ok(!querySelector(".look-time").textContent.includes("GMT"));
});

test("planet highlights, history stories, and site discovery verification render on cards", async () => {
  const instant = "2026-01-15T20:00:00Z";
  const siteId = "https://www.openstreetmap.org/way/1";
  const location = { latitude: 45.4064, longitude: 11.8768, timezone: "Europe/Rome" };
  const { render, querySelector } = setupRender(async (url) => {
    assert.equal(url, "/v1/sites/discover");
    return {
      ok: true,
      json: async () => ({
        candidates: [{ id: siteId, name: "Prato Park", travel_status: "walkable",
          walking_route: { within_walking_budget: true, seconds: 600 } }],
        iss_scoring: { status: "ranked", sites: [{ id: siteId, status: "needs_verification", score_gain: 15 }] },
        agent_evidence: {
          status: "finished",
          attempts: [{
            candidate_id: siteId,
            check: "event_time_access",
            status: "verified_open",
            verdict: {
              status: "likely_open",
              source_url: "https://parks.example.org/prato",
              summary: "Open until midnight.",
              hours_text: "Open daily until 24:00",
              evidence_quote: "Open daily until 24:00",
            },
          }],
        },
      }),
    };
  });
  render({
    timezone: location.timezone, observing_date: "2026-01-15", iss_status: "ready",
    nearby_available: false,
    highlights: [{
      planet: "Jupiter", companion: "Moon", look_time: instant, azimuth_deg: 150, elevation_deg: 40,
      separation_deg: 2.1, score: 9,
      line: "Look southeast about halfway up the sky; binoculars separate them clearly.",
      observing_tip: "Look southeast about halfway up the sky; binoculars separate them clearly.",
      sources: [{ url: "https://www.nasa.gov/jupiter", title: "NASA" }],
    }],
    planet_stories: [{
      planet: "Jupiter", place: "Padua, Italy", occurred_on: "1610-01-07",
      headline: "Galileo observes Jupiter", fact: "Observed moons.", line: "Three pinpricks of light.",
      source: { url: "https://www.jpl.nasa.gov/galileo", title: "JPL" },
    }],
    events: [
      { target: "Jupiter", window_start: instant, window_end: instant, look_time: instant,
        azimuth_deg: 150, elevation_deg: 40, look_cloud_factor: 1, cloud_factor: 1,
        observability: { score: 80, interval_cloud_factor: 1, elevation_factor: 0.8,
          moonlight_penalty: 0, moon_separation_deg: 90, transparency_factor: 1, data_status: "complete" } },
      { target: "ISS", window_start: instant, window_end: instant, look_time: instant,
        azimuth_deg: 90, elevation_deg: 35, look_cloud_factor: 1, cloud_factor: 1,
        observability: { score: 60, interval_cloud_factor: 1, elevation_factor: 0.6,
          moonlight_penalty: 0, moon_separation_deg: 90, transparency_factor: 1, data_status: "complete" } },
    ],
  }, "Padua, Italy", location);

  assert.equal(querySelector("#planet-highlights").hidden, false);
  assert.equal(querySelector("#highlight-cards").children.length, 1);
  assert.equal(querySelector(".planet-history").hidden, false);
  assert.equal(querySelector(".discover").hidden, false);
  await querySelector(".discover-button").onclick();
  const children = querySelector(".discover-result").children;
  assert.match(children[0].textContent, /Prato Park · 10 min walk/);
  assert.match(children[1].textContent, /AI-verified · Verified likely open/);
  assert.match(children[2].textContent, /Open daily until 24:00/);
  assert.match(children[3].textContent, /Hours: Open daily until 24:00/);
});

test("planet finder computes phone aim across north and rejects magnetic-only orientation", () => {
  const context = vm.createContext({ document: { querySelector() {} } });
  vm.runInContext(readFileSync(join(__dirname, "../callisto/static/planet-finder.js"), "utf8"), context);
  const UPRIGHT = 90;
  const phone = context.phoneDirection({ absolute: true, alpha: 2, beta: UPRIGHT, gamma: 0 });
  const target = { azimuth_deg: 3, elevation_deg: 20 };
  const offset = context.aimOffset(target, phone, { azimuth_deg: 0 });
  assert.equal(offset.turn, 5);
  assert.equal(Math.round(offset.tilt), target.elevation_deg);
  assert.equal(context.phoneDirection({ absolute: false, alpha: 2, beta: UPRIGHT, gamma: 0 }), null);
  const magneticHeading = 90;
  const compassAccuracy = 2;
  assert.equal(context.phoneDirection({
    absolute: false, beta: UPRIGHT, gamma: 0,
    webkitCompassHeading: magneticHeading, webkitCompassAccuracy: compassAccuracy,
  }), null);
});

test("absolute orientation requires calibration and corrects a magnetic bearing", () => {
  const context = vm.createContext({ document: { querySelector() {} } });
  vm.runInContext(readFileSync(join(__dirname, "../callisto/static/planet-finder.js"), "utf8"), context);
  const eastDeclination = 12;
  const target = { azimuth_deg: 90, elevation_deg: 30 };
  const magneticReading = { azimuth_deg: 90, elevation_deg: target.elevation_deg };
  assert.equal(context.aimOffset(target, magneticReading), null);
  const trueNorthReading = { azimuth_deg: -eastDeclination, elevation_deg: 0 };
  assert.equal(context.aimOffset(target, magneticReading, trueNorthReading).turn, -eastDeclination);
  const correctedReading = { ...magneticReading, azimuth_deg: target.azimuth_deg - eastDeclination };
  assert.equal(context.aimOffset(target, correctedReading, trueNorthReading).turn, 0);
});

test("a late ISS retry does not replace a newer location request", async () => {
  const oldPlace = { latitude: 51.4779, longitude: 0, timezone: "Europe/London" };
  const newPlace = { latitude: 28.61, longitude: 77.21, timezone: "Asia/Kolkata" };
  const requests = [];
  let finishRefresh;
  let finishForecast;
  const refresh = new Promise(resolve => { finishRefresh = resolve; });
  const forecast = new Promise(resolve => { finishForecast = resolve; });
  const { render, querySelector, loadLocalForecast } = setupRender((url, options) => {
    requests.push([url, options.body]);
    if (url === "/v1/iss/refresh") return refresh;
    assert.equal(JSON.parse(options.body).latitude, newPlace.latitude);
    return forecast;
  });
  render({ timezone: oldPlace.timezone, observing_date: "2026-12-12", iss_status: "stale", events: [] },
    "Greenwich", oldPlace);
  const retry = querySelector("#iss-refresh");
  const oldRequest = retry.onclick();
  const newRequest = loadLocalForecast(newPlace, "New Delhi", "auto");
  await retry.onclick();
  finishRefresh({ ok: true, json: async () => ({ iss_status: "ready" }) });
  await oldRequest;
  assert.deepEqual(requests.map(([url]) => url), ["/v1/iss/refresh", "/v1/tonight/stream"]);
  assert.equal(retry.disabled, true);
  finishForecast({ ok: false });
  await newRequest;
  assert.equal(retry.disabled, false);
});

test("forecast messages yield the first result while the highlights line is pending", async () => {
  const context = vm.createContext({ TextDecoderStream, document: {
    querySelector: () => ({ elements: { timezone: {} }, addEventListener() {} }),
    addEventListener() {},
  } });
  vm.runInContext(readFileSync(join(__dirname, "../callisto/static/sky.js"), "utf8"), context);
  let stream;
  const body = new ReadableStream({ start(controller) { stream = controller; } });
  const messages = context.forecastMessages(body);
  const encoder = new TextEncoder();
  const forecast = { events: [{ target: "Venus" }] };
  const highlights = { highlights: [] };
  const line = JSON.stringify(forecast);
  stream.enqueue(encoder.encode(line.slice(0, -1)));
  stream.enqueue(encoder.encode(line.slice(-1) + "\n"));
  assert.deepEqual(JSON.stringify((await messages.next()).value), line);
  stream.enqueue(encoder.encode(JSON.stringify(highlights) + "\n"));
  stream.close();
  assert.equal(JSON.stringify((await messages.next()).value), JSON.stringify(highlights));
  assert.equal((await messages.next()).done, true);
});
