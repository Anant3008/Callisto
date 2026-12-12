const compass = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"];
const form = document.querySelector("#location-form");
const fields = document.querySelector("#coordinates");
const submit = document.querySelector("#submit");
const status = document.querySelector("#status");
const list = document.querySelector("#events");
const issNote = document.querySelector("#iss-note");
const issRefresh = document.querySelector("#iss-refresh");
const downloadCard = document.querySelector("#download-card");
const downloadError = document.querySelector("#download-error");
const moreEvents = document.querySelector("#more-events");
const moreList = document.querySelector("#more-event-list");
const template = document.querySelector("#event-template");
let locationRequest = 0;
let forecastRequest = 0;
let forecastController;
let hasForecast = false;

fields.elements.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

const locate = document.querySelector("#locate");
const locationHelp = document.querySelector("#location-help");
function cancelLocationLookup() {
  locationRequest++;
  locate.disabled = false;
  locationHelp.hidden = true;
}
form.addEventListener("change", cancelLocationLookup);
locate.onclick = () => {
  if (!globalThis.isSecureContext || !navigator.geolocation) {
    locationHelp.hidden = false;
    locationHelp.textContent = "Phone location is unavailable. Search for a city or enter coordinates.";
    return;
  }
  const request = ++locationRequest;
  locate.disabled = true;
  locationHelp.hidden = false;
  locationHelp.textContent = "Finding your location…";
  navigator.geolocation.getCurrentPosition(({ coords }) => {
    if (request !== locationRequest) return;
    locate.disabled = false;
    locationHelp.hidden = true;
    loadLocalForecast({
      latitude: coords.latitude,
      longitude: coords.longitude,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    }, "Near you", "auto");
  }, () => {
    if (request !== locationRequest) return;
    locate.disabled = false;
    locationHelp.textContent = "We couldn’t get your location. Search for a city or enter coordinates.";
  }, { timeout: 10_000, maximumAge: 120_000 });
};

form.addEventListener("submit", (event) => {
  event.preventDefault();
  cancelLocationLookup();
  loadLocalForecast({
    latitude: fields.elements.latitude.valueAsNumber,
    longitude: fields.elements.longitude.valueAsNumber,
    timezone: fields.elements.timezone.value.trim(),
  }, "Custom location", form.elements.night.value);
});

async function loadLocalForecast(location, label, night) {
  const request = ++forecastRequest;
  forecastController?.abort();
  const controller = new AbortController();
  forecastController = controller;
  const feedback = document.querySelector("#forecast-feedback");
  const retry = document.querySelector("#forecast-retry");
  const cancel = document.querySelector("#forecast-cancel");
  const heading = document.querySelector("#forecast-title");
  let rendered = false;
  document.querySelector("#local-forecast").hidden = false;
  submit.disabled = true;
  issRefresh.disabled = true;
  retry.hidden = true;
  retry.onclick = () => loadLocalForecast(location, label, night);
  cancel.hidden = false;
  cancel.onclick = () => controller.abort();
  feedback.hidden = false;
  feedback.textContent = hasForecast ? "Updating forecast. Previous results are shown below."
    : `Checking the sky for ${label === "Near you" ? "your location" : label}…`;

  try {
    const response = await fetch("/v1/tonight/stream", {
      signal: controller.signal,
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...location, night, include_additional_planets: true, include_highlights: true,
      }),
    });
    if (request !== forecastRequest) return;
    if (response.status === 422) {
      feedback.textContent = "Check the coordinates and time zone, or choose another place.";
      return;
    }
    if (!response.ok) throw new Error("Forecast request failed");
    let when;
    for await (const update of forecastMessages(response.body)) {
      if (request !== forecastRequest) return;
      if (controller.signal.aborted) throw new Error("Forecast update canceled");
      if (!rendered) {
        list.replaceChildren();
        moreList.replaceChildren();
        moreEvents.open = false;
        render(update, label, location, night);
        form.closest("details").open = false;
        when = resultTimezoneClock(update.timezone);
        rendered = true;
        hasForecast = true;
        feedback.hidden = true;
        cancel.hidden = true;
        submit.disabled = false;
        issRefresh.disabled = false;
        heading.focus();
      } else {
        renderHighlights(update.highlights, when);
        scheduleHighlightRefresh(update.highlights, when, request);
      }
    }
    if (!rendered) throw new Error("Empty viewing forecast");
  } catch {
    if (!rendered && request === forecastRequest) {
      feedback.textContent = controller.signal.aborted ? "Forecast update canceled." : "The local forecast couldn’t load.";
      if (hasForecast) feedback.textContent += " Previous results are shown below.";
      retry.hidden = false;
    }
  } finally {
    if (request === forecastRequest) {
      submit.disabled = false;
      if (!rendered) issRefresh.disabled = false;
      cancel.hidden = true;
    }
  }
}

async function* forecastMessages(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) yield JSON.parse(line);
    }
    if (pending) throw new Error("Incomplete forecast message");
  } finally {
    reader.releaseLock();
  }
}

async function loadWorldwideCalendar() {
  const status = document.querySelector("#world-status");
  const retry = document.querySelector("#world-retry");
  status.textContent = "Loading the sky calendar…";
  retry.hidden = true;
  try {
    const response = await fetch("/v1/sky-events");
    if (!response.ok) throw new Error("Sky calendar request failed");
    const events = await response.json();
    renderSpecialCards(events, document.querySelector("#world-cards"));
    status.textContent = events.length ? "" : "No upcoming events in the current sky calendar.";
  } catch {
    status.textContent = "The worldwide sky calendar couldn’t load.";
    retry.hidden = false;
  }
}

document.querySelector("#world-retry").onclick = loadWorldwideCalendar;
document.addEventListener("DOMContentLoaded", loadWorldwideCalendar);

function resultTimezoneClock(timezone) {
  const plainClock = new Intl.DateTimeFormat(undefined, {
    timeZone: timezone, weekday: "short", hour: "numeric", minute: "2-digit",
  });
  const passClock = new Intl.DateTimeFormat(undefined, {
    timeZone: timezone, weekday: "short", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  const offsetClock = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone, timeZoneName: "shortOffset",
  });
  return (utc, target) => formatLookTime(utc, target === "ISS" ? passClock : plainClock, offsetClock);
}

function scheduleHighlightRefresh(highlights, when, request) {
  if (typeof setTimeout !== "function" || typeof fetch !== "function" || !highlights?.length) return;
  const needsEnrich = highlights.slice(0, 3).some((item) => !item.sources?.length && !item.observing_tip);
  if (!needsEnrich) return;
  setTimeout(async () => {
    if (request !== forecastRequest) return;
    try {
      const response = await fetch("/v1/highlights/enrich", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ highlights }),
      });
      if (!response.ok || request !== forecastRequest) return;
      const payload = await response.json();
      if (request === forecastRequest && payload.highlights) renderHighlights(payload.highlights, when);
    } catch {
      // Background highlight enrichment is best-effort.
    }
  }, 1500);
}

function render(result, label, location, nightSelection = "auto") {
  const localTime = new Intl.DateTimeFormat(undefined, {
    timeZone: result.timezone, timeZoneName: "shortOffset",
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  const when = (utc) => localTime.format(new Date(utc));
  const simpleWhen = resultTimezoneClock(result.timezone);
  const night = new Intl.DateTimeFormat(undefined, {
    timeZone: "UTC", month: "short", day: "numeric",
  }).format(new Date(result.observing_date));
  const coordinates = location ? `${location.latitude.toFixed(2)}°, ${location.longitude.toFixed(2)}°` : "";
  const site = coordinates && ["Near you", "Custom location"].includes(label) ? `${label} (${coordinates})` : label;
  status.textContent = `${site} · Night of ${night} · ${result.timezone.replaceAll("_", " ")}`;
  if (!result.events.length) status.textContent += ". No planet or space station viewing windows this night.";
  const specials = [...(result.eclipses || []), ...(result.meteor_showers || [])];
  document.querySelector("#special-events").hidden = !specials.length;
  renderSpecialCards(specials, document.querySelector("#special-event-cards"), when);
  renderHighlights(result.highlights, simpleWhen);

  const shareRows = [];
  const storyMonth = new Intl.DateTimeFormat("en", { timeZone: result.timezone, month: "2-digit" });
  const stories = new Map((result.planet_stories || []).map(story => [
    `${story.planet}:${story.occurred_on.slice(5, 7)}`, story,
  ]));
  const ranked = result.events.map((event) => ({ event, advice: viewingAdvice(event) }))
    .sort((first, second) => first.advice.rank - second.advice.rank);
  moreEvents.hidden = ranked.length <= 3;
  for (const [index, { event, advice }] of ranked.entries()) {
    const item = template.content.cloneNode(true);
    const target = event.target === "ISS" ? "International Space Station" : event.target;
    item.querySelector(".target").textContent = target;
    item.querySelector(".verdict").textContent = advice.title;
    item.querySelector(".viewing-note").textContent = advice.note;
    const storyKey = `${event.target}:${storyMonth.format(new Date(event.look_time))}`;
    if (stories.has(storyKey)) {
      renderPlanetStory(item.querySelector(".planet-history"), stories.get(storyKey));
      stories.delete(storyKey);
    }
    item.querySelector(".window").textContent = `${when(event.window_start)} – ${when(event.window_end)}`;
    item.querySelector(".direction").textContent = viewingDirection(event);
    if (location && event.target !== "ISS") {
      const finder = item.querySelector(".find-planet");
      finder.hidden = false;
      finder.ariaLabel = `Find ${target} in the sky`;
      finder.onclick = () => openPlanetFinder(event, location, site, when(event.look_time));
    }
    item.querySelector(".look-time").textContent = `Look at ${simpleWhen(event.look_time, event.target)}`;
    item.querySelector(".exact-look-time").textContent =
      `Exact look time ${when(event.look_time)} · ${Math.round(event.elevation_deg)}° above the horizon`;
    const { transparency_factor: haze, moonlight_penalty: moonlight } = event.observability;
    const conditions = [];
    if (haze != null && haze < 0.75) conditions.push("Haze may soften the view.");
    if (moonlight > 0.1) conditions.push("Moonlight may wash out faint objects.");
    item.querySelector(".conditions").textContent = conditions.join(" ");
    if (advice.shareable && shareRows.length < 3) {
      shareRows.push({
        target: event.target,
        look: `Look at ${when(event.look_time)}`,
        direction: item.querySelector(".direction").textContent,
        verdict: advice.title,
      });
    }
    if (location && event.target === "ISS" && (event.nearby_available ?? result.nearby_available)) {
      item.querySelector(".nearby").hidden = false;
      bindNearby(item.querySelector(".nearby-button"), item.querySelector(".nearby-result"),
        location, event.window_start, (utc) => simpleWhen(utc, "ISS"));
    } else if (location && event.target === "ISS") {
      const discover = item.querySelector(".discover");
      if (discover) {
        discover.hidden = false;
        bindDiscovery(item.querySelector(".discover-button"), item.querySelector(".discover-result"),
          location, event.window_start);
      }
    }
    (index < 3 ? list : moreList).append(item);
  }
  downloadCard.hidden = shareRows.length === 0;
  downloadError.hidden = true;
  downloadCard.onclick = shareRows.length ? () => {
    try {
      saveSkyCard(label, result.observing_date, result.timezone, shareRows);
      downloadError.hidden = true;
    } catch {
      downloadError.textContent = "The sky card could not be downloaded.";
      downloadError.hidden = false;
    }
  } : null;
  issNote.hidden = ["ready", "not_checked"].includes(result.iss_status);
  issNote.textContent = result.iss_status === "stale"
    ? "We don’t have a fresh space station forecast for this night."
    : "We couldn’t check the space station forecast.";
  if (issRefresh) {
    issRefresh.hidden = issNote.hidden;
    issRefresh.onclick = issNote.hidden ? null : async () => {
      if (submit.disabled || issRefresh.disabled) return;
      const request = forecastRequest;
      issRefresh.disabled = true;
      try {
        const res = await fetch("/v1/iss/refresh", { method: "POST" });
        const payload = res.ok ? await res.json() : null;
        if (request !== forecastRequest) return;
        if (payload?.iss_status === "ready") {
          if (location) await loadLocalForecast(location, label, nightSelection);
        } else {
          issNote.textContent = "The space station forecast is still unavailable. Try again later.";
        }
      } catch {
        if (request === forecastRequest) {
          issNote.textContent = "Could not refresh the space station forecast right now.";
        }
      } finally {
        if (request === forecastRequest) issRefresh.disabled = false;
      }
    };
  }
}

function renderPlanetStory(container, story) {
  const title = document.createElement("h4");
  title.textContent = story.headline;
  const location = document.createElement("p");
  location.textContent = `From where you’re standing · ${story.place}`;
  const fact = document.createElement("p");
  fact.textContent = story.fact;
  const line = document.createElement("p");
  line.className = "highlight-line";
  line.textContent = story.line;
  const source = document.createElement("a");
  source.href = story.source.url;
  source.textContent = story.source.title;
  container.append(location, title, fact, line, source);
  container.hidden = false;
}

function renderSpecialCards(events, cards, when) {
  cards.replaceChildren();
  const peakDate = new Intl.DateTimeFormat(undefined, {
    timeZone: "UTC", month: "short", day: "numeric",
  });
  for (const event of events) {
    if (event.kind === "solar" || event.kind === "lunar") {
      cards.append(renderEclipseCard(event, when));
      continue;
    }
    const shower = event;
    const card = document.createElement("article");
    card.className = "sky-story meteor-story";
    const title = document.createElement(when ? "h4" : "h3");
    title.textContent = `${shower.name} meteor shower`;
    const timing = document.createElement("p");
    timing.className = "highlight-score";
    const peak = peakDate.format(new Date(shower.peak_night));
    timing.textContent = `Estimated peak · ${peak} UTC`;
    const note = document.createElement("p");
    if (shower.window_start && shower.window_end) {
      const weather = shower.cloud_factor == null ? "Cloud forecast unavailable."
        : shower.cloud_factor >= 0.75 ? "Clouds look favorable." : "Clouds may make meteors harder to see.";
      note.textContent = `Local dark-sky window: ${when(shower.window_start)} – ${when(shower.window_end)}. ${weather} Use your eyes and scan a wide patch of sky away from lights and the Moon.`;
    } else if (when) {
      note.textContent = "Upcoming peak. Check back closer to the date for a local window.";
    }
    const source = document.createElement("a");
    source.href = shower.source_url;
    source.textContent = "International Meteor Organization";
    card.append(title, timing);
    if (note.textContent) card.append(note);
    card.append(source);
    cards.append(card);
  }
}

function renderEclipseCard(event, when) {
  const card = document.createElement("article");
  const title = document.createElement(when ? "h4" : "h3");
  card.className = `sky-story ${event.kind}-story`;
  title.textContent = event.name;
  const timing = document.createElement("p");
  timing.className = "highlight-score";
  const formatUTC = new Intl.DateTimeFormat(undefined, {
    timeZone: "UTC", timeZoneName: "short", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit",
  });
  const visible = event.local_status === "visible";
  const day = formatUTC.format(new Date(event.maximum));
  if (visible) {
    timing.textContent = `Visible from your location · ${when(event.window_start)} – ${when(event.window_end)}`;
  } else if (event.local_status === "not_visible") {
    timing.textContent = `Not visible from your location · ${when(event.maximum)}`;
  } else {
    timing.textContent = `Global maximum · ${day}`;
  }
  const note = document.createElement("p");
  const details = [];
  if (visible) {
    details.push(`Local phase: ${event.local_phase}.`);
    if (event.local_maximum) details.push(`Maximum at ${when(event.local_maximum)}.`);
    if (event.obscuration != null) details.push(`${Math.round(event.obscuration * 100)}% of the Sun covered at maximum.`);
    if (event.local_phase === "penumbral") details.push("The Moon’s shading may be difficult to notice.");
    if (event.cloud_factor != null) details.push(event.cloud_factor >= 0.75
      ? "Clouds look favorable." : "Clouds may obscure the view.");
    else details.push("Cloud conditions aren’t included for this window.");
  } else if (event.local_status === "not_visible") {
    details.push(event.kind === "lunar" ? "The Moon stays below your horizon during the eclipse."
      : "The eclipse is outside your viewing area or occurs below your horizon.");
  }
  if (event.kind === "solar" && event.local_status !== "not_visible") {
    details.push("Use proper solar eye protection.");
  }
  note.textContent = details.join(" ");
  const source = document.createElement("a");
  source.href = event.source_url;
  source.textContent = "NASA eclipse predictions and maps";
  card.append(title, timing);
  if (details.length) card.append(note);
  card.append(source);
  if (event.kind === "solar" && event.local_status !== "not_visible") {
    const safety = document.createElement("a");
    safety.href = "https://science.nasa.gov/eclipses/safety/";
    safety.textContent = "NASA eye safety and eclipse glasses";
    card.append(safety);
  }
  return card;
}

function renderHighlights(highlights, when) {
  const section = document.querySelector("#planet-highlights");
  const cards = document.querySelector("#highlight-cards");
  cards.textContent = "";
  section.hidden = !highlights?.length;
  if (!highlights?.length) return;
  for (const highlight of highlights.slice(0, 3)) {
    const card = document.createElement("article");
    const title = document.createElement("h4");
    title.textContent = `${highlight.planet} and ${highlight.companion}`;
    const score = document.createElement("p");
    score.className = "highlight-score";
    const verdict = highlight.score >= 9 ? "Make time for this"
      : highlight.score >= 5 ? "Worth a look"
      : highlight.score === 0 ? "Poor viewing conditions" : "A difficult glimpse";
    score.textContent = highlight.score === null ? "Check the sky first" : verdict;
    const details = document.createElement("p");
    const time = when(highlight.look_time, highlight.planet);
    details.textContent = `Look at ${time}. ${viewingDirection(highlight)}`;
    card.append(title, score, details);
    if (highlight.sources?.length) {
      const sources = document.createElement("details");
      const heading = document.createElement("summary");
      heading.textContent = "Related reading";
      sources.append(heading);
      for (const source of highlight.sources) {
        const link = document.createElement("a");
        link.href = source.url;
        link.textContent = source.title;
        sources.append(link);
      }
      card.append(sources);
    }
    cards.append(card);
  }
}

function formatLookTime(utc, clock, offsetClock) {
  const dayMs = 24 * 60 * 60 * 1000;
  const time = Date.parse(utc);
  const label = clock.format(time);
  const offsetAt = (instant) =>
    offsetClock.formatToParts(instant).find(({ type }) => type === "timeZoneName").value;
  const offsetMinutes = (text) => {
    const match = /^GMT([+-])(\d+)(?::(\d{2}))?$/.exec(text);
    if (!match) return 0;
    return (match[1] === "-" ? -1 : 1) * (Number(match[2]) * 60 + Number(match[3] || 0));
  };
  const offset = offsetAt(time);
  for (const adjacent of [time - dayMs, time + dayMs]) {
    const otherOffset = offsetAt(adjacent);
    if (otherOffset === offset) continue;
    const alternate = time + (offsetMinutes(offset) - offsetMinutes(otherOffset)) * 60_000;
    if (offsetAt(alternate) === otherOffset && clock.format(alternate) === label) {
      return `${label} ${offset.replace("GMT", "UTC")}`;
    }
  }
  return label;
}

function viewingDirection(event) {
  const bearing = compass[Math.round(event.azimuth_deg / 45) % compass.length];
  const height = event.elevation_deg < 25 ? "low in the sky"
    : event.elevation_deg < 65 ? "about halfway up the sky" : "high overhead";
  return `Face ${bearing} and look ${height}.`;
}

function appendEvidenceBlock(container, verdict) {
  const badge = document.createElement("p");
  const statusClass = verdict.status === "likely_open" ? "is-open"
    : verdict.status === "likely_closed" ? "is-closed" : "is-uncertain";
  badge.className = `evidence-badge ${statusClass}`;
  const label = verdict.status === "likely_open" ? "AI-verified · Verified likely open"
    : verdict.status === "likely_closed" ? "AI-verified · Verified likely closed" : "AI-verified · Access uncertain";
  badge.textContent = `${label}: ${verdict.summary}`;
  container.append(badge);
  if (verdict.evidence_quote) {
    const quote = document.createElement("blockquote");
    quote.className = "evidence-quote";
    quote.textContent = `“${verdict.evidence_quote}”`;
    container.append(quote);
  }
  const details = [
    verdict.hours_text ? `Hours: ${verdict.hours_text}` : "",
    verdict.parking_note ? `Parking: ${verdict.parking_note}` : "",
    verdict.sightline_note ? `Sightline: ${verdict.sightline_note}` : "",
  ].filter(Boolean);
  if (details.length) {
    const meta = document.createElement("p");
    meta.className = "evidence-meta";
    meta.textContent = details.join(" · ");
    container.append(meta);
  }
  if (verdict.source_url) {
    const source = document.createElement("a");
    source.href = verdict.source_url;
    source.textContent = "Source page";
    container.append(source);
  }
}

function bindNearby(button, output, location, passStart, when) {
  const messages = {
    stay_home: "Stay where you are. We didn’t find a better place you could reach in time.",
    insufficient_data: "We don’t have enough information to recommend a better spot.",
    no_coverage: "Nearby suggestions aren’t available here yet.",
    pass_unavailable: "This ISS pass is no longer available for comparison. Refresh your forecast.",
  };
  button.hidden = false;
  button.onclick = async () => {
    button.disabled = true;
    output.hidden = false;
    output.textContent = "Checking whether there’s a better spot you can reach in time…";
    try {
      const response = await fetch("/v1/nearby", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...location, pass_start: passStart }),
      });
      if (!response.ok) throw new Error("Nearby comparison failed");
      const plan = await response.json();
      if (plan.status !== "go") {
        output.textContent = messages[plan.status];
        return;
      }
      const { site, event } = plan;
      const minutes = Math.ceil(site.travel_seconds / 60);
      const summary = `${site.name} should give you a better view. `
        + `Leave at ${when(plan.departure_time)} for an estimated ${minutes}-minute trip. `
        + `Be ready by ${when(plan.ready_time)}. The pass ends at ${when(event.window_end)}. `
        + `Look at ${when(event.look_time)}. ${viewingDirection(event)}`;
      if (!plan.evidence?.length) {
        output.textContent = summary;
        return;
      }
      output.textContent = "";
      const lead = document.createElement("p");
      lead.textContent = summary;
      output.append(lead);
      const item = plan.evidence.find((entry) => entry.verdict_status) || plan.evidence[0];
      if (item?.verdict_status) {
        appendEvidenceBlock(output, {
          status: item.verdict_status,
          summary: item.summary,
          hours_text: item.hours_text,
          parking_note: item.parking_note,
          sightline_note: item.sightline_note,
          evidence_quote: item.evidence_quote,
          source_url: item.source_url,
        });
      }
    } catch {
      output.textContent = "Nearby comparison unavailable. Try again.";
    } finally {
      button.disabled = false;
    }
  };
}

function bindDiscovery(button, output, location, passStart) {
  button.onclick = async () => {
    button.disabled = true;
    output.hidden = false;
    output.textContent = "Discovering nearby public sites and checking access…";
    try {
      const response = await fetch("/v1/sites/discover", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...location, pass_start: passStart }),
      });
      if (!response.ok) throw new Error("Site discovery failed");
      const data = await response.json();
      renderDiscoveryResult(output, data);
    } catch {
      output.textContent = "Nearby site discovery is unavailable right now.";
    } finally {
      button.disabled = false;
    }
  };
}

function renderDiscoveryResult(output, data) {
  output.textContent = "";
  const scoring = data.iss_scoring || {};
  const candidates = new Map((data.candidates || []).map((site) => [site.id, site]));
  const eligible = (scoring.sites || []).filter(
    (site) => ["verified_open", "needs_verification", "verified_closed"].includes(site.status),
  );
  if (scoring.status !== "ranked" || !eligible.length) {
    const message = document.createElement("p");
    message.textContent = scoring.status === "pass_unavailable"
      ? "This ISS pass is no longer available for site discovery."
      : "We didn’t find a nearby spot with a noticeably better view.";
    output.append(message);
    return;
  }
  const attempts = (data.agent_evidence?.attempts || []);
  const bySite = new Map();
  for (const attempt of attempts) {
    if (!bySite.has(attempt.candidate_id)) bySite.set(attempt.candidate_id, []);
    bySite.get(attempt.candidate_id).push(attempt);
  }
  for (const site of eligible.slice(0, 2)) {
    const preview = candidates.get(site.id);
    if (!preview) continue;
    const summary = document.createElement("p");
    const routeText = preview.walking_route?.within_walking_budget
      ? `${Math.ceil(preview.walking_route.seconds / 60)} min walk`
      : preview.driving_route?.within_driving_budget
        ? `${Math.ceil(preview.driving_route.seconds / 60)} min drive`
        : preview.travel_status.replaceAll("_", " ");
    const closedTag = site.status === "verified_closed" ? " · Excluded (closed)" : "";
    summary.textContent = `${preview.name} · ${routeText}${closedTag}`;
    output.append(summary);

    const siteAttempts = bySite.get(site.id) || [];
    const verified = siteAttempts.find((item) => item.verdict);
    if (verified?.verdict) {
      appendEvidenceBlock(output, verified.verdict);
    } else if (data.agent_evidence?.status === "not_configured") {
      const note = document.createElement("p");
      note.className = "evidence-badge is-uncertain";
      note.textContent = "Access unconfirmed. Check opening hours before leaving.";
      output.append(note);
    }
  }
}

function viewingAdvice(event) {
  const { score, interval_cloud_factor: clouds, transparency_factor: visibility, data_status: data,
    poor_viewing_reason: poorReason } =
    event.observability;
  if (score === null) return {
    rank: 2, title: "Check the sky first", note: "The forecast couldn’t tell whether clouds will block the view.",
  };
  // Older forecast responses did not supply a reason.
  const reason = poorReason === undefined
    ? (clouds <= 0.25 ? "cloud" : visibility != null && visibility <= 0.25 ? "haze" : score === 0 ? "score" : null)
    : poorReason;
  if (reason) return {
    rank: 3, title: "Probably skip it",
    note: reason === "cloud" ? "Clouds are likely to block the view."
      : reason === "haze" ? "Fog or haze may make it hard to see." : "The forecast points to poor viewing.",
  };
  if (clouds >= 0.75 && visibility >= 0.75 && score >= 25 && data === "complete") return {
    rank: 0, shareable: true, title: "Worth a look", note: "The forecast looks favorable around this time.",
  };
  return {
    rank: 1, shareable: true, title: "Worth a try if the sky is clear",
    note: data === "partial" ? "Check for clouds or haze before heading outside."
      : "You may need a clear patch of sky and an unobstructed view.",
  };
}

function saveSkyCard(label, date, timezone, rows) {
  const canvas = document.createElement("canvas");
  const width = 1000;
  const rowHeight = 170;
  canvas.width = width;
  canvas.height = 224 + rowHeight * rows.length;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#15182c";
  ctx.fillRect(0, 0, width, canvas.height);
  ctx.fillStyle = "#c4cbfb";
  ctx.font = "bold 25px sans-serif";
  ctx.fillText("CALLISTO", 58, 65);
  ctx.fillStyle = "#f1efef";
  ctx.font = "60px Georgia, serif";
  ctx.fillText("Tonight’s sky", 54, 134);
  ctx.font = "24px sans-serif";
  ctx.fillText(`${label} · ${date} · ${timezone}`, 58, 177, 884);

  rows.forEach((row, index) => {
    const top = 210 + index * rowHeight;
    ctx.fillStyle = "#20243b";
    ctx.fillRect(54, top, 892, rowHeight - 14);
    ctx.fillStyle = "#f1efef";
    ctx.font = "32px Georgia, serif";
    ctx.fillText(row.target, 82, top + 40);
    ctx.font = "24px sans-serif";
    ctx.fillText(row.look, 82, top + 75, 830);
    ctx.fillText(row.direction, 82, top + 104, 830);
    ctx.fillStyle = "#c4cbfb";
    ctx.fillText(row.verdict, 82, top + 136, 830);
  });
  const link = document.createElement("a");
  link.href = canvas.toDataURL("image/png");
  link.download = `callisto-${date}.png`;
  link.click();
}
