const locations = {
  greenwich: { latitude: 51.4779, longitude: 0, timezone: "Europe/London" },
  delhi: { latitude: 28.6139, longitude: 77.209, timezone: "Asia/Kolkata" },
  singapore: { latitude: 1.3521, longitude: 103.8198, timezone: "Asia/Singapore" },
  sydney: { latitude: -33.8688, longitude: 151.2093, timezone: "Australia/Sydney" },
  "new-york": { latitude: 40.7128, longitude: -74.006, timezone: "America/New_York" },
};

const compass = ["north", "north-northeast", "northeast", "east-northeast", "east",
  "east-southeast", "southeast", "south-southeast", "south", "south-southwest",
  "southwest", "west-southwest", "west", "west-northwest", "northwest", "north-northwest"];
const form = document.querySelector("#location-form");
const site = document.querySelector("#site");
const fields = document.querySelector("#coordinates");
const submit = document.querySelector("#submit");
const status = document.querySelector("#status");
const list = document.querySelector("#events");
const issNote = document.querySelector("#iss-note");
const downloadCard = document.querySelector("#download-card");
const downloadError = document.querySelector("#download-error");
const template = document.querySelector("#event-template");

fields.elements.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
site.addEventListener("change", () => {
  fields.hidden = fields.disabled = site.value !== "custom";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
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

  try {
    const response = await fetch("/v1/tonight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...location, night: form.elements.night.value }),
    });
    if (response.status === 422) {
      status.textContent = "Check the coordinates and enter an IANA time zone, such as Europe/London.";
      return;
    }
    if (!response.ok) throw new Error("Forecast request failed");
    render(await response.json(), label);
  } catch {
    status.textContent = "The viewing forecast is unavailable. Try again.";
  } finally {
    submit.disabled = false;
  }
});

function render(result, label) {
  const localTime = new Intl.DateTimeFormat(undefined, {
    timeZone: result.timezone, timeZoneName: "shortOffset",
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  const when = (utc) => localTime.format(new Date(utc));
  const night = new Intl.DateTimeFormat(undefined, {
    timeZone: "UTC", month: "short", day: "numeric",
  }).format(new Date(result.observing_date));
  status.textContent = result.events.length
    ? `${label} · Night of ${night} · ${result.timezone}`
    : `No viewing windows remain for the available targets in ${label} for the night of ${night}.`;

  const shareRows = [];
  for (const event of result.events) {
    const item = template.content.cloneNode(true);
    item.querySelector(".target").textContent = event.target;
    item.querySelector(".window").textContent = `${when(event.window_start)} – ${when(event.window_end)}`;
    const bearing = compass[Math.round(event.azimuth_deg / 22.5) % compass.length];
    item.querySelector(".direction").textContent =
      `Face ${bearing} and look ${Math.round(event.elevation_deg)}° above the horizon.`;
    item.querySelector(".look-time").textContent = `Look at ${when(event.look_time)}.`;
    item.querySelector("summary").textContent = cloudSummary(event);
    const lookConditions = event.look_cloud_factor === null
      ? "Cloud conditions at the look time are unknown."
      : `Cloud factor at the look time: ${event.look_cloud_factor.toFixed(2)} out of 1.`;
    const windowConditions = event.cloud_factor === null
      ? "Complete cloud-layer data is unavailable for this window."
      : `Average for this window: ${event.cloud_factor.toFixed(2)}.`;
    item.querySelector(".conditions").textContent = `${lookConditions} ${windowConditions} Source: Open-Meteo.`;
    const {
      score, elevation_factor: elevationFactor, moonlight_penalty: moonlightPenalty,
      moon_separation_deg: moonSeparation, data_status: dataStatus,
      transparency_factor: transparency, skyglow_factor: skyglow,
      interval_cloud_factor: intervalCloud,
    } = event.observability;
    item.querySelector(".score").textContent = score === null
      ? "Viewing score unavailable · Incomplete cloud data for the recommended interval"
      : `Preliminary viewing score · ${score}/100${dataStatus === "partial" ? " · Partial data" : ""}`;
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
    if (score !== 0 && shareRows.length < 3) {
      shareRows.push({
        target: event.target,
        look: item.querySelector(".look-time").textContent,
        direction: item.querySelector(".direction").textContent,
        score: item.querySelector(".score").textContent,
      });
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
  issNote.hidden = ["ready", "not_checked"].includes(result.iss_status);
  issNote.textContent = result.iss_status === "stale"
    ? "ISS predictions are unavailable tonight because the cached orbital data is too old."
    : "ISS predictions are unavailable. Venus forecasts remain available when its geometry permits.";
}

function cloudSummary(event) {
  if (event.look_cloud_factor === null) return "Cloud conditions unknown";
  if (event.look_cloud_factor < 0.4) return "Clouds may limit the view";
  if (event.look_cloud_factor < 0.75) return "Mixed cloud conditions";
  return "Favorable cloud forecast";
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
    ctx.fillText(row.score, 82, top + 136, 830);
  });
  const link = document.createElement("a");
  link.href = canvas.toDataURL("image/png");
  link.download = `callisto-${date}.png`;
  link.click();
}
