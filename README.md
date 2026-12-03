# Callisto

Callisto helps you decide what to look for in tonight’s sky, when to look, and whether a nearby site offers a better view. FastAPI serves the browser app and API from a single process.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands from the repository root.

```sh
uv sync --locked
uv run --locked uvicorn callisto.main:app --reload
```

Verify that the service is running.

```sh
curl --fail http://127.0.0.1:8000/healthz
```

The endpoint returns `{"status":"ok"}`. Interactive API docs are at [localhost:8000/docs](http://127.0.0.1:8000/docs).

## Deploy on Render's free tier

The [Render Blueprint](render.yaml) defines one Free Docker web service for the landing page, forecast UI, and API. Connect the GitHub repository from **New → Blueprint** in a Render workspace without a payment method and confirm the service shows **Free** before creating it. Render provides an HTTPS `onrender.com` address and checks `/healthz`. Subsequent deploys wait for the repository checks to pass.

```sh
docker build -t callisto .
docker run --rm -p 127.0.0.1:10000:10000 callisto
```

After deployment, open `/forecast` on the service URL and submit a location. Check that the forecast returns viewing windows with weather and that the ISS status becomes ready after its first refresh. The ISS snapshot and research caches rebuild on demand after a restart. Render suspends an idle service after 15 minutes, and the first visit after idle can take about a minute. The [Render Free plan](https://render.com/docs/free) has workspace quotas, and the [Open-Meteo free API](https://open-meteo.com/) is for non-commercial use within its limits.

The default deployment requires no credentials. Forecasts and deterministic nearby discovery run without AI enrichment. To opt in, set `CALLISTO_AGENT_PROVIDER=groq`, `GROQ_API_KEY`, and `TAVILY_API_KEY` in the Render dashboard using accounts with free quotas and no paid overages. Keep credentials out of the repository and container build context. The free image leaves out the optional skyglow raster and uses weather-only scoring where raster data is unavailable.

## Project layout

| Directory | Responsibility |
| --- | --- |
| `callisto/astronomy/` | Observer geometry, orbital windows, photometry, and sky brightness |
| `callisto/conditions/` | Weather intervals and observability scoring |
| `callisto/planning/` | Local forecasts, nearby comparisons, site discovery, and batch scoring |
| `callisto/agents/` | Nearby access evidence, planetary reading, and historical research drafts |
| `callisto/providers/` | Weather, orbital snapshots, and skyglow raster adapters |
| `callisto/static/` | Browser interface served by `callisto.main` |
| `pilots/`, `tests/` | Pilot configurations and regression checks |

Run `uv run --locked python -m callisto.iss_cache` to refresh the ISS snapshot. Run `uv run --locked python -m callisto.discovery --help` for the site-discovery preview.

## AI agents

| Workflow | When it runs | What reaches the browser |
| --- | --- | --- |
| Nearby site evidence | After a nearby request has shortlisted sites using deterministic discovery, routing, and scoring | Access status, grounded excerpts, and source links where available |
| Planet highlight research | Background enrichment for up to three computed pairings, or an optional CLI cache warm-up | Related reading links on pairing cards |
| Local history research | Operator-run CLI, followed by human review and catalog publication | Reviewed local story when the planet, observing month, and distance match |

These workflows enrich the application. The forecast engine computes events, contact times, geometry, scores, routing, and candidate ranking. The browser can show the forecast while research is unavailable or unconfigured. The free Render Blueprint supplies no model keys.

### Nearby evidence & deterministic evals

Copy [`.env.example`](.env.example) to `.env` and fill in keys for your chosen provider (`openai`, `groq`, or `ollama`). Pass `--env-file .env` to `uv run` to load it. Use a current ISS pass start from `/v1/tonight`.

```bash
cp .env.example .env
uv run --locked --env-file .env python -m callisto.discovery "$LATITUDE" "$LONGITUDE" --pass-start "$PASS_START" --agent
```

Callisto scores discovered OpenStreetMap/OSRM sites first (cached on disk for 7 days in `CALLISTO_DISCOVERY_CACHE`). If sites qualify (`> 10` point gain), `--agent` and `/v1/sites/discover` (or `/v1/nearby` when outside a configured pilot catalog) run up to three searches, fetch top candidate pages, extract structured access verdicts (`likely_open`, `likely_closed`, `uncertain`, `hours_text`, `parking_note`, `sightline_note`), and reject any verdict whose `evidence_quote` does not appear verbatim in the fetched page. Sites confirmed `verified_closed` are excluded before recommending a trip.

Add `--adaptive` to let the model select the next eligible check or stop. The CLI otherwise uses fixed check order. The HTTP path enables adaptive selection when all keys for the provider are present. With Groq selected, Tavily alone can provide search leads in fixed-order mode. When `CALLISTO_AGENT_PROVIDER` is unset, Callisto defaults to OpenAI (`gpt-4o-mini` + `OPENAI_API_KEY`). For Groq+Tavily, set `CALLISTO_AGENT_PROVIDER=groq` with `GROQ_API_KEY` and `TAVILY_API_KEY`. For Ollama Cloud, set `CALLISTO_AGENT_PROVIDER=ollama` and `OLLAMA_API_KEY`. Without API keys, the deterministic forecast, scoring, and discovery pipeline still runs and surfaces an explicit unverified state.

#### Sample `/v1/sites/discover` trace (without live API keys required to inspect)

```json
{
  "iss_scoring": {
    "status": "ranked",
    "sites": [
      {
        "id": "https://www.openstreetmap.org/way/123",
        "status": "verified_open",
        "score_gain": 18,
        "evidence": [
          {
            "check": "event_time_access",
            "status": "verified_open",
            "verdict_status": "likely_open",
            "summary": "Grounds remain open until 23:00.",
            "hours_text": "open until 23:00 nightly",
            "evidence_quote": "Observatory Hill grounds remain open until 23:00 nightly.",
            "source_url": "https://parks.example.org/hill"
          }
        ]
      }
    ]
  }
}
```

#### Offline agent evaluation suite

Run the deterministic offline test and evaluation suites (zero API keys or network required):

```bash
uv run --locked python -m unittest discover -s tests
node tests/test_sky.cjs
uv run --locked python -m tests.eval_agents
```

Sample output from `python -m tests.eval_agents`:

```text
Tool-call validity rate: 3/3
Hallucinated URL / ungrounded quote rejection rate: 4/4
Open/closed classification under 3-lookup budget: 4/4
Overall eval pass rate: 11/11
```

## Worldwide and local forecasts

Open the [forecast](http://localhost:8000/forecast) to browse source-linked meteor showers and eclipses without sharing a location. `GET /v1/sky-events` lists curated meteor showers up to 45 days ahead and computes solar and lunar eclipses up to 90 days ahead with Astronomy Engine.

**Use my location** asks for browser permission. Manual coordinates are available as a fallback. The local view leads with up to three ranked viewing windows, with more under **More things to see**. Local eclipse results distinguish visible and out-of-view events using computed circumstances and the geometric horizon. Times, directions, and cloud guidance come from the forecast engine. A downloadable PNG summarizes up to three planet or ISS picks. Direct `POST /v1/tonight` clients can set `include_additional_planets: true` to request the expanded catalog. Requests without that field retain Venus and ISS coverage.

### Planet highlights

The forecast page shows local Moon–planet and planet–planet pairings with a plain-English verdict derived from a separate 0–10 highlight score in the API. Direct API clients can request the same cards with `include_highlights: true` and `include_additional_planets: true` on `POST /v1/tonight`. Callisto samples overlapping local viewing windows at ten-minute intervals and at the window edges and midpoint. It considers pairs within 6° with both bodies at least 10° up. The score uses separation and is capped by cloud cover, transparency, and the lower body's altitude. Missing weather leaves the score unavailable. Missing skyglow data caps the score at 8.

The forecast serves the computed highlights immediately and schedules non-blocking background enrichment when provider credentials are configured (polled by `/forecast` via `POST /v1/highlights/enrich`). A separate worker can also populate the cache using `CALLISTO_AGENT_PROVIDER` (`openai`, `groq`, or `ollama`) to add source-linked reading and an API-only observing tip checked against selected geometry fields. The browser displays reading links and uses computed values for its observing instructions. The cache is keyed by UTC date and pair.

```bash
uv run --locked --env-file .env python -m callisto.agents.planet_research --location 51.4779 0 Europe/London
```

Run this command periodically for a public reference location, or pipe a forecast JSON response into the worker with no arguments. It handles the first three highlights, uses the selected provider credentials, and reads and writes the directory specified by `CALLISTO_HIGHLIGHT_CACHE` (default `~/.cache/callisto/highlights`). Use the same cache directory for the worker and web app. Each entry is fresh for two days.

### Local astronomy history

Planet cards can show a reviewed historical observation from the city or nearby observatory when its planet and calendar month match the local look time. Built-in reviewed entries cover Greenwich, New Delhi, Singapore, Sydney, New York, and Padua, and are independent of the highlight score.

```bash
uv run --locked --env-file .env python -m callisto.agents.history_research --city "Padua, Italy" --planet Jupiter --month 1
```

The worker uses up to two searches with the configured provider. It checks the selected snippet for the exact quote, requested planet, and historical date, then returns a draft for human review. Runtime matching uses reviewed catalog entries only. Confirm the location, date, planet, and wording before publishing. Add reviewed entries to a JSON array referenced by `CALLISTO_PLANET_HISTORY_CATALOG`. Each entry has `planet`, `place`, `latitude`, `longitude`, `occurred_on` (ISO date), `headline`, `fact`, `line`, and `source` with `title` and `url`. Optional `radius_km` defaults to 25 and is capped at 40.

### Observing conditions

The score uses Open-Meteo cloud cover and surface visibility. Surface visibility is a proxy for atmospheric transparency. The score uses weather for the recommended interval. A separate cloud outlook covers the full viewing window. Incomplete cloud coverage in the recommended interval leaves the score unreported. Missing surface visibility or atlas coverage marks an available score as partial. Positive complete scores rank ahead of positive partial scores. Zero-score windows appear below both and are excluded from the PNG.

### Clear sky photometry

Each event reports modeled photometry at the recommended look time. The [Kasten and Young air mass](https://doi.org/10.1364/AO.28.004735) and a reference V-band extinction of 0.33 mag per air mass give a clear sky transmission estimate. [Mallama and Hilton](https://doi.org/10.1016/j.ascom.2018.08.002) provide the Venus phase and distance model. The [Krisciunas and Schaefer moonlight model](https://doi.org/10.1086/132921) estimates scattering along the target direction when the target is more than 10° from the Moon. Atlas artificial zenith luminance remains a separate quantity. The natural component of the moonless zenith reference is 0.174 mcd/m².

These estimates use a standard atmosphere and do not model twilight, local obstructions, or the directional optical depth of clouds. The existing heuristic score still drives rankings and trip comparisons.

ISS events can report an experimental brightness estimate from a [Lambertian phase law](https://doi.org/10.1051/0004-6361/202142101), normalized to the [Heavens-Above catalog value](https://www.heavens-above.com/SatInfo.aspx?satid=25544) of −1.8 mag at 1,000 km and 90° phase. It uses orbital slant range and the angle between the Sun and observer as seen from the ISS. The brightness is withheld when the solar disk intersects the modeled Earth. The estimate does not model station attitude, Earthshine, or flares, and does not change ISS timing or trip recommendations.

Planet events can report a reference naked-eye detection margin in magnitudes using [Crumey’s point-source threshold](https://arxiv.org/abs/1405.4209) (Eq. 53). Mercury, Mars, Jupiter and Saturn use [Skyfield's visual magnitude models](https://rhodesmill.org/skyfield/api.html). The margin compares the clear-sky target magnitude with a directional natural background and scattered moonlight for a reference observer. It applies during astronomical night within the model’s dark-vision range. Twilight, unsupported magnitude geometry, and unmodeled lunar glare have explicit unavailable states. The recommendation uses the weather-based score and the margin remains a dark-site reference.

During twilight with the Sun from −15° to −6°, the API also reports a directional sky luminance reference. It interpolates [Koomen et al. (1952), Table II](https://doi.org/10.1364/JOSA.42.000353) in log luminance by solar altitude, viewing altitude, and azimuth relative to the Sun. The measurements describe clear twilight at one rural Maryland site. This is a total sky background reference for those conditions, so the API reports it separately from the dark sky background and does not use it as local weather, a local sky brightness measurement, or a detection verdict.

Callisto can compare Venus look times within the selected weather segment when both the baseline and candidate are within the twilight reference range. It uses the achromatic point-source threshold from Crumey (Eqs. 25 and 28) and considers only times with equivalent cloud cover and surface visibility over the viewing interval. The comparison is available in Forecast details. Set `CALLISTO_EXPERIMENTAL_VENUS_TIMING=1` to apply the better modeled look time to the event card. This preview uses reference conditions, and its timing has yet to be validated against field observations.

For light-pollution scoring, supply a local WGS84 GeoTIFF with artificial zenith luminance in mcd/m² in band 1. The [Falchi et al. World Atlas](https://doi.org/10.5880/GFZ.1.4.2016.001) is the intended source. Keep the atlas or a compatible crop outside the repository.

```sh
uv sync --locked --extra skyglow
CALLISTO_SKYGLOW_RASTER=/path/to/World_Atlas_2015.tif uv run --locked --extra skyglow uvicorn callisto.main:app
```

## Nearby ISS pilot

From an ISS viewing card, choose **Compare nearby sites**. When a configured `CALLISTO_NEARBY_CATALOG` covers the origin, Callisto evaluates those verified pilot sites within 50 km. For any other city or custom coordinates, `/v1/nearby` falls back to cached Overpass + OSRM discovery (`site_scoring.py`) plus bounded `site_evidence` access verification for the top winning candidates, excluding sites confirmed closed at event time. It recommends a trip only when complete scores differ by more than 10 points.

Set `CALLISTO_NEARBY_CATALOG` to a server-side JSON file with the following fields. Use a public starting point and verified public destinations. Travel times are configured estimates from that exact origin. Access times are absolute timestamps with offsets, so update them for each pilot night. The pilot also needs a fresh ISS snapshot and the light-pollution raster above.

| Object | Fields |
| --- | --- |
| Catalog | `origin`, `sites` (one to five entries) |
| Origin | `latitude`, `longitude`, `timezone` (IANA name) |
| Each site | `id`, `name`, `latitude`, `longitude`, `travel_seconds`, `opens_at`, `closes_at` |

Run the pinned replay with the historical orbit and simulated weather, access, and travel inputs.

```sh
uv run --locked python -m unittest discover -s tests -p test_nearby.py
```

For the Greenwich pilot, use `pilots/greenwich.json` and select **Greenwich station, London**. The catalog is time-bounded so access assumptions will expire. Refresh them before reusing the pilot on another date. Walking estimates are rounded up from routes calculated by [FOSSGIS OSRM](https://routing.openstreetmap.de/about.html) using [OpenStreetMap contributors’ data](https://www.openstreetmap.org/copyright). Check current access with [Lewisham Council](https://lewisham.gov.uk/inmyarea/openspaces/parks/blackheath/access-and-facilities) and [Royal Greenwich](https://www.royalgreenwich.gov.uk/directory_record/3763/charlton_park). Use the World Atlas under its non-commercial terms and cite both the [dataset](https://doi.org/10.5880/GFZ.1.4.2016.001) and the [Falchi et al. paper](https://doi.org/10.1126/sciadv.1600377).

```sh
CALLISTO_NEARBY_CATALOG=pilots/greenwich.json \
CALLISTO_SKYGLOW_RASTER=/path/to/greenwich-skyglow.tif \
CALLISTO_ISS_CACHE=/path/to/iss.csv \
uv run --locked --extra skyglow uvicorn callisto.main:app
```
