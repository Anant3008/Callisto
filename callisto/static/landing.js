function revealLegalSection() {
  if (["#privacy", "#terms"].includes(location.hash)) {
    document.getElementById(location.hash.slice(1)).open = true;
  }
}
window.addEventListener("hashchange", revealLegalSection);
revealLegalSection();

async function showUpcomingEvent() {
  try {
    const response = await fetch("/v1/sky-events");
    if (!response.ok) return;
    const today = new Date().toISOString().slice(0, 10);
    const events = await response.json();
    const event = events.find(({ maximum, peak_night }) => (maximum ?? peak_night) >= today);
    if (!event) return;
    const day = new Intl.DateTimeFormat(undefined, {
      month: "short", day: "numeric", timeZone: "UTC",
    }).format(new Date(event.maximum ?? event.peak_night));
    document.querySelector("#upcoming-title").textContent = event.kind ? event.name : `${event.name} meteor shower`;
    document.querySelector("#upcoming-time").textContent = event.kind ? `Peak ${day} UTC` : `Estimated peak ${day} UTC`;
    document.querySelector("#upcoming-event").hidden = false;
  } catch {
    // The forecast link remains usable if the calendar is unavailable.
  }
}

showUpcomingEvent();
