const locations = {
  greenwich: { latitude: 51.4779, longitude: 0, timezone: "Europe/London" },
  "greenwich-station": { latitude: 51.478235, longitude: -0.014096, timezone: "Europe/London" },
  delhi: { latitude: 28.6139, longitude: 77.209, timezone: "Asia/Kolkata" },
  singapore: { latitude: 1.3521, longitude: 103.8198, timezone: "Asia/Singapore" },
  sydney: { latitude: -33.8688, longitude: 151.2093, timezone: "Australia/Sydney" },
  "new-york": { latitude: 40.7128, longitude: -74.006, timezone: "America/New_York" },
  padua: { latitude: 45.4064, longitude: 11.8768, timezone: "Europe/Rome" },
};

const compass = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"];
const form = document.querySelector("#location-form");
const site = document.querySelector("#site");
const fields = document.querySelector("#coordinates");
const submit = document.querySelector("#submit");
const status = document.querySelector("#status");
const list = document.querySelector("#events");
const issNote = document.querySelector("#iss-note");
const issRefresh = document.querySelector("#iss-refresh");
const downloadCard = document.querySelector("#download-card");
const downloadError = document.querySelector("#download-error");
const nearbyNote = document.querySelector("#nearby-note");
const template = document.querySelector("#event-template");
let locationRequest = 0;
let forecastRequest = 0;

fields.elements.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
site.addEventListener("change", () => {
  fields.hidden = fields.disabled = site.value !== "custom";
});

const locate = document.querySelector("#locate");
const locationHelp = document.querySelector("#location-help");
function cancelLocationLookup() {
  locationRequest++;
  if (locate.disabled) {
    locate.disabled = false;
    locationHelp.hidden = true;
  }
}
form.addEventListener("change", cancelLocationLookup);
if (globalThis.isSecureContext && navigator.geolocation) {
  locate.hidden = false;
  locate.onclick = () => {
    const request = ++locationRequest;
    locate.disabled = true;
    locationHelp.hidden = false;
    locationHelp.textContent = "Finding your location…";
    navigator.geolocation.getCurrentPosition(({ coords }) => {
      if (request !== locationRequest) return;
      locate.disabled = false;
      locationHelp.hidden = true;
      site.value = "custom";
      fields.hidden = fields.disabled = false;
      fields.elements.latitude.value = coords.latitude;
      fields.elements.longitude.value = coords.longitude;
      fields.elements.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
      form.requestSubmit();
    }, () => {
      if (request !== locationRequest) return;
      locate.disabled = false;
      locationHelp.textContent = "We couldn’t get your location. Choose a nearby city or enter it manually.";
    }, { timeout: 10_000 });
  };
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  cancelLocationLookup();
  const request = ++forecastRequest;
  const label = site.value === "custom" ? "Custom location" : site.selectedOptions[0].textContent;
  const location = locations[site.value] || {
    latitude: fields.elements.latitude.valueAsNumber,
    longitude: fields.elements.longitude.valueAsNumber,
    timezone: fields.elements.timezone.value.trim(),
  };
  submit.disabled = true;
  status.textContent = `Checking the sky for ${label}…`;
  downloadCard.hidden = true;
  downloadCard.onclick = null;
  downloadError.hidden = true;
  list.replaceChildren();
  issNote.hidden = true;
  if (issRefresh) issRefresh.hidden = true;
  nearbyNote.hidden = true;
  document.querySelector("#planet-highlights").hidden = true;

  try {
    const response = await fetch("/v1/tonight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...location, night: form.elements.night.value, include_additional_planets: true, include_highlights: true,
      }),
    });
    if (request !== forecastRequest) return;
    if (response.status === 422) {
      status.textContent = "Check the coordinates and enter an IANA time zone, such as Europe/London.";
      return;
    }
    if (!response.ok) throw new Error("Forecast request failed");
    const forecast = await response.json();
    if (request === forecastRequest) {
      render(forecast, label, location);
      scheduleHighlightRefresh(forecast.highlights, resultTimezoneClock(forecast.timezone), request);
    }
  } catch {
    if (request === forecastRequest) status.textContent = "The viewing forecast is unavailable. Try again.";
  } finally {
    if (request === forecastRequest) submit.disabled = false;
  }
});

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

function render(result, label, location) {
  const localTime = new Intl.DateTimeFormat(undefined, {
    timeZone: result.timezone, timeZoneName: "shortOffset",
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  const when = (utc) => localTime.format(new Date(utc));
  const simpleWhen = resultTimezoneClock(result.timezone);
  const night = new Intl.DateTimeFormat(undefined, {
    timeZone: "UTC", month: "short", day: "numeric",
  }).format(new Date(result.observing_date));
  status.textContent = result.events.length
    ? `${label} · Night of ${night}`
    : `No planet or space station viewing windows are predicted in ${label} for the night of ${night}.`;
  renderHighlights(result.highlights, simpleWhen);

  const shareRows = [];
  const storyMonth = new Intl.DateTimeFormat("en", { timeZone: result.timezone, month: "2-digit" });
  const stories = new Map((result.planet_stories || []).map(story => [
    `${story.planet}:${story.occurred_on.slice(5, 7)}`, story,
  ]));
  const ranked = result.events.map((event) => ({ event, advice: viewingAdvice(event) }))
    .sort((first, second) => first.advice.rank - second.advice.rank);
  for (const { event, advice } of ranked) {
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
    item.querySelector(".look-time").textContent = `Look at ${simpleWhen(event.look_time, event.target)}`;
    item.querySelector(".exact-look-time").textContent =
      `Exact look time ${when(event.look_time)} · ${Math.round(event.elevation_deg)}° above the horizon`;
    const lookConditions = event.look_cloud_factor === null
      ? "Cloud conditions at the look time are unknown."
      : `Cloud factor at the look time: ${event.look_cloud_factor.toFixed(2)} out of 1.`;
    const windowConditions = event.cloud_factor === null
      ? "Complete cloud-layer data is unavailable for this window."
      : `Average for this window: ${event.cloud_factor.toFixed(2)}.`;
    item.querySelector(".conditions").textContent = `${lookConditions} ${windowConditions} Source: Open-Meteo.`;
    if (event.photometry) {
      const optics = event.photometry;
      const details = [`Reference clear sky: ${optics.optical_airmass.toFixed(2)} air masses, `
        + `${Math.round(optics.clear_sky_transmission_fraction * 100)}% of target light transmitted.`];
      if (event.iss_brightness && optics.target_v_mag_clear_sky !== null) {
        const brightness = event.iss_brightness;
        details.push(`Experimental ISS brightness: about magnitude ${optics.target_v_mag_clear_sky.toFixed(1)} in a reference clear sky.`
          + ` Range ${Math.round(brightness.slant_range_km)} km, solar phase ${Math.round(brightness.solar_phase_deg)}°.`);
      } else if (event.target !== "ISS" && optics.target_v_mag_clear_sky !== null) {
        details.push(`Estimated ${event.target} brightness: magnitude ${optics.target_v_mag_clear_sky.toFixed(2)}.`);
      }
      if (optics.moonlight_v_mcd_m2 !== null && optics.moonlight_v_mcd_m2 > 0) {
        details.push(`Estimated scattered moonlight in this direction: ${optics.moonlight_v_mcd_m2.toFixed(2)} mcd/m².`);
      }
      if (optics.artificial_zenith_mcd_m2 !== null) {
        details.push(`Atlas artificial skyglow overhead: ${optics.artificial_zenith_mcd_m2.toFixed(2)} mcd/m².`);
      }
      const photometry = item.querySelector(".photometry");
      photometry.textContent = details.join(" ");
      photometry.hidden = false;
    }
    if (event.twilight_reference) {
      const twilight = item.querySelector(".twilight-reference");
      const luminance = event.twilight_reference.reference_sky_mcd_m2;
      twilight.textContent = `Clear-sky twilight reference in this direction: ${luminance.toPrecision(2)} mcd/m². `
        + "Based on measurements from rural Maryland.";
      twilight.hidden = false;
    }
    if (event.venus_timing) {
      const timing = event.venus_timing;
      const improvement = timing.candidate_margin_v_mag - timing.baseline_margin_v_mag;
      const result = item.querySelector(".venus-timing");
      const candidate = when(timing.candidate_time);
      const baseline = when(timing.baseline_time);
      result.textContent = timing.applied
        ? `Experimental look time: ${candidate}. The reference twilight model favors it over ${baseline} by ${improvement.toFixed(1)} mag.`
        : `Experimental comparison: the reference twilight model favors ${candidate} over ${baseline} by ${improvement.toFixed(1)} mag.`;
      result.hidden = false;
    }
    if (event.detection) {
      const estimate = event.detection;
      const message = item.querySelector(".detection");
      const unavailable = {
        twilight: "The dark sky detection margin is unavailable during twilight.",
        moonlight_unmodeled: "The target is too close to the Moon for this model.",
        outside_scotopic_range: "Sky brightness is outside the model’s range.",
        target_magnitude_unavailable: "Target brightness is unavailable.",
      };
      if (estimate.status === "reference") {
        const margin = estimate.margin_v_mag;
        message.textContent = `Dark sky reference margin: ${margin >= 0 ? "+" : ""}${margin.toFixed(2)} mag. `
          + "Assumes a dark-adapted observer and an unobstructed, cloudless view away from local light pollution.";
      } else {
        message.textContent = unavailable[estimate.status];
      }
      message.hidden = !message.textContent;
    }
    const {
      score, elevation_factor: elevationFactor, moonlight_penalty: moonlightPenalty,
      moon_separation_deg: moonSeparation, data_status: dataStatus,
      transparency_factor: transparency, skyglow_factor: skyglow,
      interval_cloud_factor: intervalCloud,
    } = event.observability;
    item.querySelector(".score").textContent = score === null
      ? "Viewing score unavailable · Incomplete cloud data for the recommended interval"
      : `Heuristic viewing score · ${score}/100${dataStatus === "partial" ? " · Partial data" : ""}`;
    const percent = (factor) => `${Math.round(factor * 100)}%`;
    const scoreFactors = item.querySelector(".score-factors");
    scoreFactors.hidden = score === null;
    if (score !== null) {
      scoreFactors.textContent = `Relative viewing score combines an elevation factor of ${percent(elevationFactor)}, `
        + `a recommended-interval cloud factor of ${percent(intervalCloud)}, and a moonlight penalty of ${percent(moonlightPenalty)}. `
        + `The Moon is ${Math.round(moonSeparation)}° away from the target at the recommended time. `
        + (transparency == null ? "Surface visibility unavailable. " : `Surface visibility factor ${percent(transparency)} (Open-Meteo proxy). `)
        + (skyglow == null ? "Atlas skyglow unavailable." : `Skyglow factor ${percent(skyglow)} (World Atlas, Falchi et al.).`);
    }
    renderWhyScore(item, event, result.timezone);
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
    list.append(item);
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
  nearbyNote.hidden = !location || result.nearby_available || !result.events.some((event) => event.target === "ISS");
  nearbyNote.textContent = "Nearby suggestions aren’t available here yet. You can still use the forecast above.";
  issNote.hidden = ["ready", "not_checked"].includes(result.iss_status);
  issNote.textContent = result.iss_status === "stale"
    ? "We don’t have a fresh space station forecast for this night."
    : "We couldn’t check the space station forecast.";
  if (issRefresh) {
    issRefresh.hidden = issNote.hidden;
    issRefresh.onclick = issNote.hidden ? null : async () => {
      issRefresh.disabled = true;
      try {
        const res = await fetch("/v1/iss/refresh", { method: "POST" });
        const payload = res.ok ? await res.json() : null;
        if (payload?.iss_status === "ready") {
          form.requestSubmit();
        } else {
          issNote.textContent = "CelesTrak is unreachable right now. Try refreshing again shortly.";
        }
      } catch {
        issNote.textContent = "Could not refresh the space station forecast right now.";
      } finally {
        issRefresh.disabled = false;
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

function renderHighlights(highlights, when) {
  const section = document.querySelector("#planet-highlights");
  const cards = document.querySelector("#highlight-cards");
  cards.textContent = "";
  section.hidden = !highlights;
  if (!highlights) return;
  if (!highlights.length) {
    cards.textContent = "0/10 · No close pairing in the local viewing windows.";
    return;
  }
  for (const highlight of highlights.slice(0, 3)) {
    const card = document.createElement("article");
    const title = document.createElement("h4");
    title.textContent = `${highlight.planet} and ${highlight.companion}`;
    const score = document.createElement("p");
    score.className = "highlight-score";
    const verdict = highlight.score >= 9 ? "Make time for this"
      : highlight.score >= 5 ? "Worth a look"
      : highlight.score === 0 ? "Poor viewing conditions" : "A difficult glimpse";
    score.textContent = highlight.score === null
      ? "Highlight score unavailable · Incomplete weather"
      : `${highlight.score}/10 · ${verdict}`;
    const line = document.createElement("p");
    line.className = "highlight-line";
    line.textContent = highlight.observing_tip || highlight.line;
    const details = document.createElement("p");
    const time = when(highlight.look_time, highlight.planet);
    const separation = highlight.separation_deg.toFixed(1);
    details.textContent = `At ${time} · ${separation}° apart. ${viewingDirection(highlight)}`;
    card.append(title, score, line, details);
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

function renderWhyScore(item, event, timezone) {
  const container = item.querySelector(".why-score");
  const summary = item.querySelector(".why-score-summary");
  const strip = item.querySelector(".cloud-strip");
  if (!container || !summary || !strip) return;
  const obs = event.observability || {};
  const parts = [];
  if (obs.score !== null && obs.score !== undefined) {
    parts.push(`Score ${obs.score}/100`);
  }
  if (obs.interval_cloud_factor !== null && obs.interval_cloud_factor !== undefined) {
    parts.push(`${Math.round((1 - obs.interval_cloud_factor) * 100)}% clouds`);
  }
  parts.push(`${Math.round(event.elevation_deg)}° up`);
  if (obs.transparency_factor !== null && obs.transparency_factor !== undefined) {
    parts.push(obs.transparency_factor >= 0.75 ? "clear air" : "hazy");
  }
  if (obs.moonlight_penalty > 0.1) {
    parts.push("bright Moon");
  }
  summary.textContent = `Why this score: ${parts.join(" · ")}`;
  strip.textContent = "";
  const hourClock = new Intl.DateTimeFormat(undefined, { timeZone: timezone, hour: "numeric", minute: "2-digit" });
  for (const point of (event.hourly_clouds || []).slice(0, 6)) {
    const pill = document.createElement("span");
    pill.className = "cloud-pill";
    pill.textContent = `${hourClock.format(new Date(point.time))} · ${point.cloud_pct}%`;
    strip.append(pill);
  }
  container.hidden = false;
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
      : "No nearby public parks or viewpoints beat your local viewing score by more than 10 points.";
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
    summary.textContent = `${preview.name} (+${site.score_gain} pts · ${routeText}${closedTag})`;
    output.append(summary);

    const siteAttempts = bySite.get(site.id) || [];
    const verified = siteAttempts.find((item) => item.verdict);
    if (verified?.verdict) {
      appendEvidenceBlock(output, verified.verdict);
    } else if (data.agent_evidence?.status === "not_configured") {
      const note = document.createElement("p");
      note.className = "evidence-badge is-uncertain";
      note.textContent = "Unverified · Live access verification requires an agent provider key.";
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
  ctx.fillStyle = "#070B1A";
  ctx.fillRect(0, 0, width, canvas.height);
  ctx.fillStyle = "#7FE3FF";
  ctx.font = "bold 25px sans-serif";
  ctx.fillText("CALLISTO", 58, 65);
  ctx.fillStyle = "#DCEBFF";
  ctx.font = "bold 60px sans-serif";
  ctx.fillText("Tonight’s sky", 54, 134);
  ctx.font = "24px sans-serif";
  ctx.fillText(`${label} · ${date} · ${timezone}`, 58, 177, 884);

  rows.forEach((row, index) => {
    const top = 210 + index * rowHeight;
    ctx.fillStyle = "#101B31";
    ctx.fillRect(54, top, 892, rowHeight - 14);
    ctx.fillStyle = "#DCEBFF";
    ctx.font = "bold 32px sans-serif";
    ctx.fillText(row.target, 82, top + 40);
    ctx.font = "24px sans-serif";
    ctx.fillText(row.look, 82, top + 75, 830);
    ctx.fillText(row.direction, 82, top + 104, 830);
    ctx.fillStyle = "#7FE3FF";
    ctx.fillText(row.verdict, 82, top + 136, 830);
  });
  const link = document.createElement("a");
  link.href = canvas.toDataURL("image/png");
  link.download = `callisto-${date}.png`;
  link.click();
}
