const locations = {
  greenwich: { latitude: 51.4779, longitude: 0, timezone: "Europe/London" },
  "greenwich-station": { latitude: 51.478235, longitude: -0.014096, timezone: "Europe/London" },
  delhi: { latitude: 28.6139, longitude: 77.209, timezone: "Asia/Kolkata" },
  singapore: { latitude: 1.3521, longitude: 103.8198, timezone: "Asia/Singapore" },
  sydney: { latitude: -33.8688, longitude: 151.2093, timezone: "Australia/Sydney" },
  "new-york": { latitude: 40.7128, longitude: -74.006, timezone: "America/New_York" },
};

const compass = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"];
const form = document.querySelector("#location-form");
const site = document.querySelector("#site");
const fields = document.querySelector("#coordinates");
const submit = document.querySelector("#submit");
const status = document.querySelector("#status");
const list = document.querySelector("#events");
const issNote = document.querySelector("#iss-note");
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
  nearbyNote.hidden = true;

  try {
    const response = await fetch("/v1/tonight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...location, night: form.elements.night.value, include_additional_planets: true }),
    });
    if (request !== forecastRequest) return;
    if (response.status === 422) {
      status.textContent = "Check the coordinates and enter an IANA time zone, such as Europe/London.";
      return;
    }
    if (!response.ok) throw new Error("Forecast request failed");
    const forecast = await response.json();
    if (request === forecastRequest) render(forecast, label, location);
  } catch {
    if (request === forecastRequest) status.textContent = "The viewing forecast is unavailable. Try again.";
  } finally {
    if (request === forecastRequest) submit.disabled = false;
  }
});

function render(result, label, location) {
  const localTime = new Intl.DateTimeFormat(undefined, {
    timeZone: result.timezone, timeZoneName: "shortOffset",
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  const when = (utc) => localTime.format(new Date(utc));
  const plainClock = new Intl.DateTimeFormat(undefined, {
    timeZone: result.timezone, weekday: "short", hour: "numeric", minute: "2-digit",
  });
  const passClock = new Intl.DateTimeFormat(undefined, {
    timeZone: result.timezone, weekday: "short", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  const offsetClock = new Intl.DateTimeFormat("en-US", {
    timeZone: result.timezone, timeZoneName: "shortOffset",
  });
  const simpleWhen = (utc, target) => {
    const clock = target === "ISS" ? passClock : plainClock;
    return formatLookTime(utc, clock, offsetClock);
  };
  const night = new Intl.DateTimeFormat(undefined, {
    timeZone: "UTC", month: "short", day: "numeric",
  }).format(new Date(result.observing_date));
  status.textContent = result.events.length
    ? `${label} · Night of ${night}`
    : `No planet or space station viewing windows are predicted in ${label} for the night of ${night}.`;

  const shareRows = [];
  const ranked = result.events.map((event) => ({ event, advice: viewingAdvice(event) }))
    .sort((first, second) => first.advice.rank - second.advice.rank);
  for (const { event, advice } of ranked) {
    const item = template.content.cloneNode(true);
    const target = event.target === "ISS" ? "International Space Station" : event.target;
    item.querySelector(".target").textContent = target;
    item.querySelector(".verdict").textContent = advice.title;
    item.querySelector(".viewing-note").textContent = advice.note;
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
      output.textContent = `${site.name} should give you a better view. `
        + `Leave at ${when(plan.departure_time)} for an estimated ${minutes}-minute trip. `
        + `Be ready by ${when(plan.ready_time)}. The pass ends at ${when(event.window_end)}. `
        + `Look at ${when(event.look_time)}. ${viewingDirection(event)}`;
    } catch {
      output.textContent = "Nearby comparison unavailable. Try again.";
    } finally {
      button.disabled = false;
    }
  };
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
  ctx.fillStyle = "#090e20";
  ctx.fillRect(0, 0, width, canvas.height);
  ctx.fillStyle = "#b9b2ff";
  ctx.font = "bold 25px sans-serif";
  ctx.fillText("CALLISTO", 58, 65);
  ctx.fillStyle = "#f2f0ff";
  ctx.font = "bold 60px serif";
  ctx.fillText("Tonight’s sky", 54, 134);
  ctx.font = "24px sans-serif";
  ctx.fillText(`${label} · ${date} · ${timezone}`, 58, 177, 884);

  rows.forEach((row, index) => {
    const top = 210 + index * rowHeight;
    ctx.fillStyle = "#181f38";
    ctx.fillRect(54, top, 892, rowHeight - 14);
    ctx.fillStyle = "#f2f0ff";
    ctx.font = "bold 32px sans-serif";
    ctx.fillText(row.target, 82, top + 40);
    ctx.font = "24px sans-serif";
    ctx.fillText(row.look, 82, top + 75, 830);
    ctx.fillText(row.direction, 82, top + 104, 830);
    ctx.fillStyle = "#b9b2ff";
    ctx.fillText(row.verdict, 82, top + 136, 830);
  });
  const link = document.createElement("a");
  link.href = canvas.toDataURL("image/png");
  link.download = `callisto-${date}.png`;
  link.click();
}
