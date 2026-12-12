const placeForm = document.querySelector("#place-search");
const placeQuery = document.querySelector("#place-query");
const placeStatus = document.querySelector("#place-status");
const placeResults = document.querySelector("#place-results");
let placeSearch;

placeQuery.addEventListener("input", () => {
  placeSearch?.abort();
  placeSearch = undefined;
  placeStatus.textContent = "";
  placeResults.hidden = true;
});

placeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = placeQuery.value.trim();
  placeSearch?.abort();
  placeResults.replaceChildren();
  placeResults.hidden = true;
  if (name.length < 2) {
    placeStatus.textContent = "Enter at least two characters.";
    return;
  }
  const request = new AbortController();
  placeSearch = request;
  const timer = setTimeout(() => request.abort(), 8000);
  placeStatus.textContent = "Searching for places…";
  try {
    const language = document.documentElement.lang;
    const params = new URLSearchParams({ name, language, count: "5" });
    const response = await fetch(`https://geocoding-api.open-meteo.com/v1/search?${params}`, {
      signal: request.signal,
    });
    if (!response.ok) throw new Error("Place search unavailable");
    const payload = await response.json();
    if (placeSearch !== request) return;
    for (const { name, admin1, country, latitude, longitude, timezone } of payload.results ?? []) {
      if (!name || !timezone || !Number.isFinite(latitude) || !Number.isFinite(longitude)) continue;
      const label = [...new Set([name, admin1, country].filter(Boolean))].join(", ");
      const option = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = label;
      button.onclick = () => {
        cancelLocationLookup();
        placeQuery.value = label;
        placeResults.hidden = true;
        placeStatus.textContent = "";
        loadLocalForecast({ latitude, longitude, timezone }, label, "auto");
      };
      option.append(button);
      placeResults.append(option);
    }
    placeResults.hidden = !placeResults.children.length;
    placeStatus.textContent = placeResults.hidden
      ? "No matching places. Try adding the region or country."
      : "Choose a matching place.";
  } catch {
    if (placeSearch === request) placeStatus.textContent = "Place search is unavailable. Try again or enter coordinates.";
  } finally {
    clearTimeout(timer);
  }
});
