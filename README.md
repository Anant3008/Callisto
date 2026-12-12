# Callisto

A night-sky planner for eclipses, meteor showers, planets, and ISS passes. Browse worldwide events without sharing your location, or choose an observing site by phone location, city or postcode, or manual coordinates. Local forecasts rank viewing windows and can compare nearby sites for an ISS pass.

## Run locally

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run --locked uvicorn callisto.main:app --reload
```

Open [the forecast](http://localhost:8000/forecast) or [interactive API docs](http://localhost:8000/docs). The core forecast requires no AI keys. To enable optional settings, copy [`.env.example`](.env.example) to `.env`, fill in the relevant values, and add `--env-file .env` to `uv run`.

## Architecture

FastAPI serves the HTML, CSS, and JavaScript app alongside the API. Astronomy, weather, ranking, and routing determine the results. AI adds access evidence and editorial context.

```mermaid
flowchart LR
    UI["Browser · worldwide and local views"] --> API["FastAPI"]
    API --> Forecast["Event geometry and viewing scores"]
    Forecast --> Orbit["Skyfield · CelesTrak ISS elements"]
    Forecast --> Calendar["Astronomy Engine · eclipses<br/>IMO catalog · meteors"]
    Forecast --> Weather["Open-Meteo · optional skyglow raster"]
    API --> Nearby["ISS site comparison · OpenStreetMap and OSRM"]
    Nearby --> Forecast
    Nearby -.-> Evidence["AI · venue access evidence"]
    Forecast -.-> Reading["AI · pairing reading links"]
```

| API | Purpose |
| --- | --- |
| `GET /v1/sky-events` | Worldwide eclipse and recurring meteor-shower predictions |
| `POST /v1/tonight` | Local viewing windows, directions, conditions, and special events |
| `POST /v1/nearby`, `POST /v1/sites/discover` | Compare or discover observing sites for the same ISS pass |
| `GET /healthz` | Service health probe |

Core code lives in [`callisto/planning`](callisto/planning), [`astronomy`](callisto/astronomy), [`conditions`](callisto/conditions), [`providers`](callisto/providers), and [`static`](callisto/static). Optional skyglow uses a local WGS84 GeoTIFF via `CALLISTO_SKYGLOW_RASTER` and the `skyglow` dependency extra. Eclipse visibility uses the geometric horizon.

## AI workflows

| Workflow | Role and guardrail |
| --- | --- |
| Nearby access | Checks shortlisted places with up to three searches. Open or closed claims require a quote from a fetched page. Sites marked closed are excluded from recommendations. |
| Planet pairings | Background research adds reading links to computed highlights. The app serves the forecast while research runs. |
| Local history | An operator-run CLI drafts sourced stories. Published stories require human review and appear when the planet, month, and location match. |

Set `CALLISTO_AGENT_PROVIDER` to `openai`, `groq`, or `ollama`. OpenAI uses `OPENAI_API_KEY`, Groq uses `GROQ_API_KEY` and `TAVILY_API_KEY`, and Ollama uses `OLLAMA_API_KEY`. See [`callisto/agents`](callisto/agents) for implementation. Without credentials, forecast and discovery still run and access can remain unconfirmed.

## Verify

```sh
uv run --locked python -m unittest discover -s tests
node --test tests/test_sky.cjs
uv run --locked python -m tests.eval_agents
```

The agent suite uses offline fixtures. [Container CI](.github/workflows/container.yml) builds the Docker image and checks that it serves the app and loads the ephemeris.

## Deploy

Import [`render.yaml`](render.yaml) as a Render Blueprint. It defines one Free Docker web service, checks `/healthz`, and gates automatic deploys on CI. The service can sleep when idle and its file caches are ephemeral. Add provider keys in the dashboard only if you want AI enrichment.

For a local container smoke test, run `docker build -t callisto .` and `docker run --rm -p 127.0.0.1:10000:10000 callisto`. Open `http://localhost:10000/forecast` and submit a location.
