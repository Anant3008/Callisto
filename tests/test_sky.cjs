const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function setupRender() {
  const nodes = new Map();
  function querySelector(selector) {
    if (!nodes.has(selector)) nodes.set(selector, {});
    return nodes.get(selector);
  }
  querySelector("#coordinates").elements = { timezone: {} };
  for (const selector of ["#location-form", "#site"]) querySelector(selector).addEventListener = () => {};
  querySelector("#event-template").content = { cloneNode: () => ({ querySelector }) };
  querySelector("#events").append = () => {};
  const drawn = [];
  const anchor = { click() { this.clicked = true; } };
  const canvas = {
    getContext: () => ({ fillRect() {}, fillText: (text) => drawn.push(text) }),
    toDataURL: () => "data:image/png;base64,fixture",
  };
  const context = vm.createContext({
    document: { querySelector, createElement: (tag) => tag === "canvas" ? canvas : anchor },
  });
  vm.runInContext(readFileSync(join(__dirname, "../callisto/static/sky.js"), "utf8"), context);
  return { render: context.render, querySelector, drawn, anchor };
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
  assert.ok(querySelector(".look-time").textContent.includes(end));
});

test("the card distinguishes a zero viewing score from missing cloud data", () => {
  const { render, querySelector } = setupRender();
  const instant = "2026-10-25T00:30:00Z";
  for (const [score, expected] of [[0, /0\/100/], [null, /incomplete cloud data/i]]) {
    render({
      timezone: "Europe/London", observing_date: "2026-10-24", iss_status: "ready",
      events: [{ target: "Venus", window_start: instant, window_end: instant, look_time: instant,
        azimuth_deg: 0, elevation_deg: 30, look_cloud_factor: score, cloud_factor: score,
        observability: { score, interval_cloud_factor: score, elevation_factor: 0.5, moonlight_penalty: 0, moon_separation_deg: 90 } }],
    }, "Greenwich");
    assert.match(querySelector(".score").textContent, expected);
    assert.equal(querySelector(".score-factors").hidden, score === null);
    if (score !== null) {
      assert.match(querySelector(".score-factors").textContent, /90° away/);
      assert.match(querySelector(".score-factors").textContent, /recommended-interval cloud factor of 0%/);
    }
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
  const button = querySelector("#download-card");
  assert.equal(button.hidden, false);
  button.onclick();
  assert.deepEqual(drawn.filter((line) => ["Overcast", "Venus", "ISS", "Excluded"].includes(line)),
    ["Venus", "ISS", "Venus"]);
  assert.ok(drawn.some((line) => line.includes("Partial data")));
  assert.equal(anchor.download, "callisto-2026-10-24.png");
  assert.ok(anchor.clicked);
  render({ ...result, events: [events[0]] }, "Custom location");
  assert.match(querySelector(".score").textContent, /0\/100/);
  assert.equal(button.hidden, true);
  assert.equal(button.onclick, null);
});
