const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("London's repeated local hour has distinct offsets on the event card", () => {
  const nodes = new Map();
  function querySelector(selector) {
    if (!nodes.has(selector)) nodes.set(selector, {});
    return nodes.get(selector);
  }
  querySelector("#coordinates").elements = { timezone: {} };
  for (const selector of ["#location-form", "#site"]) querySelector(selector).addEventListener = () => {};
  querySelector("#event-template").content = { cloneNode: () => ({ querySelector }) };
  querySelector("#events").append = () => {};
  const context = vm.createContext({ document: { querySelector } });
  vm.runInContext(readFileSync(join(__dirname, "../callisto/static/sky.js"), "utf8"), context);
  const first = "2026-10-25T00:30:00Z", second = "2026-10-25T01:30:00Z";
  context.render({
    timezone: "Europe/London", observing_date: "2026-10-24", iss_status: "ready",
    events: [{ target: "Venus", window_start: first, window_end: second, look_time: second,
      azimuth_deg: 0, elevation_deg: 0, look_cloud_factor: null, cloud_factor: null }],
  }, "Greenwich");
  const [start, end] = querySelector(".window").textContent.split(" – ");
  assert.notEqual(start, end);
  assert.ok(querySelector(".look-time").textContent.includes(end));
});
