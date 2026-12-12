const finderDialog = document.querySelector("#planet-finder");
const radiansPerDegree = Math.PI / 180;
const finderRefreshMs = 30_000;
const finderTimeoutMs = 8_000;
const aimTolerance = 5;
const calibrationTiltLimit = 15;
const announcementDelayMs = 650;
let finderSession;

function phoneDirection(event) {
  const { absolute, alpha, beta, gamma } = event;
  if (!absolute || ![alpha, beta, gamma].every(Number.isFinite)) return null;

  // Rotate the vector pointing out of the back of the phone (W3C Z-X-Y convention).
  const yaw = alpha * radiansPerDegree;
  const pitch = beta * radiansPerDegree;
  const roll = gamma * radiansPerDegree;
  const east = -Math.cos(yaw) * Math.sin(roll) - Math.sin(yaw) * Math.sin(pitch) * Math.cos(roll);
  const north = -Math.sin(yaw) * Math.sin(roll) + Math.cos(yaw) * Math.sin(pitch) * Math.cos(roll);
  return {
    azimuth_deg: Math.atan2(east, north) / radiansPerDegree,
    elevation_deg: Math.asin(-Math.cos(pitch) * Math.cos(roll)) / radiansPerDegree,
  };
}

function aimOffset(target, phone, northReference) {
  if (!northReference) return null;
  return {
    turn: ((target.azimuth_deg - phone.azimuth_deg + northReference.azimuth_deg + 540) % 360) - 180,
    tilt: target.elevation_deg - phone.elevation_deg,
  };
}

function openPlanetFinder(event, location, site, lookTime) {
  finderSession?.abort();
  const session = new AbortController();
  finderSession = session;
  const { signal } = session;
  const find = (selector) => finderDialog.querySelector(selector);
  const status = find(".finder-status");
  const retry = find(".finder-retry");
  const positionLabel = find(".finder-position");
  const announcement = find(".finder-announcement");
  const sensorStatus = find(".finder-sensor-status");
  const aim = find(".finder-aim");
  const confirmation = find(".finder-confirm");
  const atSite = find(".finder-confirm input");
  const enable = find(".finder-enable");
  const calibration = find(".finder-calibration");
  const setNorth = find(".finder-set-north");
  const reticle = find(".finder-crosshair span");
  const guidance = find(".finder-guidance");
  const DeviceOrientation = window.DeviceOrientationEvent;
  const url = `/v1/planets/${encodeURIComponent(event.target)}/position`;
  const coordinates = JSON.stringify({ latitude: location.latitude, longitude: location.longitude });
  let position;
  let latestPhone;
  let northReference;
  let lastReading = 0;
  let magneticOnly = false;
  let refreshTimer;
  let sensorTimer;
  let announcementTimer;

  function showDirection(direction) {
    const bearing = ((Math.round(direction.azimuth_deg) % 360) + 360) % 360;
    const height = Math.round(direction.elevation_deg);
    const radius = 46 * (1 - Math.max(0, Math.min(90, direction.elevation_deg)) / 90);
    const angle = direction.azimuth_deg * radiansPerDegree;
    find(".finder-dot").style.left = `${50 + radius * Math.sin(angle)}%`;
    find(".finder-dot").style.top = `${50 - radius * Math.cos(angle)}%`;
    const cardinal = compass[Math.round(bearing / 45) % 8];
    find(".finder-direction").textContent = direction.daylight
      ? `${height}° above the horizon toward the ${cardinal}.`
      : `Face ${cardinal}. Look ${height}° up from the horizon.`;
  }

  const canAim = () => position && !position.daylight && position.elevation_deg > 0;
  const hasRecentReading = () => latestPhone && performance.now() - lastReading < finderTimeoutMs;
  function updateAimVisibility() {
    const available = Boolean(canAim() && isSecureContext && DeviceOrientation);
    const enabled = available && atSite.checked;
    const hasHeading = enabled && hasRecentReading();
    const tracking = hasHeading && Boolean(northReference);
    confirmation.hidden = !available;
    aim.hidden = !tracking;
    enable.hidden = !enabled || Boolean(hasHeading);
    calibration.hidden = !hasHeading || Boolean(northReference);
    setNorth.disabled = !hasHeading || Math.abs(latestPhone.elevation_deg) > calibrationTiltLimit;
    if (!tracking) {
      clearTimeout(announcementTimer);
      announcement.textContent = "";
      guidance.textContent = "";
    }
    if (!enabled) {
      northReference = undefined;
      latestPhone = undefined;
      sensorStatus.textContent = "";
    }
  }

  async function refreshPosition() {
    clearTimeout(refreshTimer);
    retry.hidden = true;
    const request = new AbortController();
    const cancel = () => request.abort();
    signal.addEventListener("abort", cancel, { once: true });
    const deadline = setTimeout(cancel, finderTimeoutMs);
    try {
      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: coordinates,
        signal: request.signal,
      });
      if (!response.ok) throw new Error("Position unavailable");
      const current = await response.json();
      if (signal.aborted) return;
      position = current;
      if (position.elevation_deg > 0) {
        positionLabel.textContent = "Current position";
        status.textContent = position.daylight ? "Compass aiming is available after sunset."
          : (!isSecureContext || !DeviceOrientation) ? "Compass aiming is unavailable in this browser." : "";
        showDirection(position);
      } else {
        positionLabel.textContent = `Scheduled position · ${lookTime}`;
        status.textContent = "The planet is below the horizon now.";
        showDirection(event);
      }
    } catch {
      if (signal.aborted) return;
      position = undefined;
      status.textContent = "The current position couldn’t load.";
      positionLabel.textContent = `Scheduled position · ${lookTime}`;
      retry.hidden = false;
      showDirection(event);
    } finally {
      clearTimeout(deadline);
      signal.removeEventListener("abort", cancel);
    }
    updateAimVisibility();
    refreshTimer = setTimeout(refreshPosition, finderRefreshMs);
  }

  function onOrientation(reading) {
    if (!canAim() || !atSite.checked) return;
    const phone = phoneDirection(reading);
    if (!phone) {
      if (Number.isFinite(reading.webkitCompassHeading) && reading.webkitCompassHeading >= 0
        && !hasRecentReading()) {
        magneticOnly = true;
        updateAimVisibility();
        const message = "This browser reports magnetic north only. Use the map and directions above.";
        if (sensorStatus.textContent !== message) sensorStatus.textContent = message;
      }
      return;
    }
    latestPhone = phone;
    lastReading = performance.now();
    magneticOnly = false;
    if (sensorStatus.textContent) sensorStatus.textContent = "";
    updateAimVisibility();
    showAim(phone);
  }

  function showAim(phone) {
    const offset = aimOffset(position, phone, northReference);
    if (!offset) return;
    const { turn, tilt } = offset;
    const aligned = Math.abs(turn) <= aimTolerance && Math.abs(tilt) <= aimTolerance;
    const clamp = (offset) => Math.max(-43, Math.min(43, offset));
    reticle.style.left = `${50 + (aligned ? 0 : clamp(turn))}%`;
    reticle.style.top = `${50 - (aligned ? 0 : clamp(tilt))}%`;
    const instructions = [];
    if (Math.abs(turn) > aimTolerance) instructions.push(turn > 0 ? "Turn right" : "Turn left");
    if (Math.abs(tilt) > aimTolerance) instructions.push(tilt > 0 ? "Tilt up" : "Tilt down");
    const cue = aligned ? "Look here" : instructions.join(" · ");
    if (guidance.textContent !== cue) {
      guidance.textContent = cue;
      clearTimeout(announcementTimer);
      announcementTimer = setTimeout(() => {
        if (announcement.textContent !== cue) announcement.textContent = cue;
      }, announcementDelayMs);
    }
  }

  enable.onclick = async () => {
    if (!canAim() || !atSite.checked) return;
    northReference = undefined;
    latestPhone = undefined;
    enable.disabled = true;
    try {
      if (typeof DeviceOrientation.requestPermission === "function"
        && await DeviceOrientation.requestPermission(true) !== "granted") {
        throw new Error("Compass permission denied");
      }
      if (signal.aborted || !atSite.checked) return;
      window.addEventListener("deviceorientationabsolute", onOrientation, { signal });
      window.addEventListener("deviceorientation", onOrientation, { signal });
      sensorStatus.textContent = "Move your phone to check the compass.";
      clearInterval(sensorTimer);
      sensorTimer = setInterval(() => {
        updateAimVisibility();
        if (canAim() && atSite.checked && !hasRecentReading() && !magneticOnly) {
          sensorStatus.textContent = "No recent compass reading. Move your phone or use the directions above.";
        }
      }, finderTimeoutMs);
    } catch {
      if (!signal.aborted) sensorStatus.textContent = "Compass unavailable. Use the directions above.";
    } finally {
      if (!signal.aborted) enable.disabled = false;
    }
  };

  setNorth.onclick = () => {
    if (!canAim() || !atSite.checked || !hasRecentReading()
      || Math.abs(latestPhone.elevation_deg) > calibrationTiltLimit) return;
    // Absolute readings may be magnetic. Use the measured bearing while facing true north.
    northReference = latestPhone;
    updateAimVisibility();
    showAim(latestPhone);
  };

  signal.addEventListener("abort", () => {
    clearTimeout(refreshTimer);
    clearInterval(sensorTimer);
    clearTimeout(announcementTimer);
  }, { once: true });
  finderDialog.addEventListener("close", () => session.abort(), { once: true, signal });
  find("#planet-finder-title").textContent = `Find ${event.target}`;
  find(".finder-site").textContent = site;
  status.textContent = "Checking the current position…";
  positionLabel.textContent = `Scheduled position · ${lookTime}`;
  announcement.textContent = "";
  guidance.textContent = "";
  retry.onclick = () => {
    status.textContent = "Checking the current position…";
    refreshPosition();
  };
  sensorStatus.textContent = "";
  atSite.checked = false;
  atSite.onchange = () => {
    magneticOnly = false;
    updateAimVisibility();
  };
  confirmation.hidden = true;
  enable.hidden = true;
  enable.disabled = false;
  aim.hidden = true;
  calibration.hidden = true;
  showDirection(event);
  finderDialog.showModal();
  refreshPosition();
}
