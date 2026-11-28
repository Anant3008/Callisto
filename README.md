# Callisto

Callisto helps you decide what to look for in tonight’s sky, when to look, and whether a nearby site offers a better view. It runs as a FastAPI service with a local browser interface.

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

## Local observing forecast

Open [localhost:8000](http://localhost:8000) to find Venus and ISS viewing windows, inspect the score factors, and download a PNG with up to three recommendations.

The score uses Open-Meteo cloud cover and surface visibility. Surface visibility is a proxy for atmospheric transparency. The score uses weather for the recommended interval. A separate cloud outlook covers the full viewing window. Incomplete cloud coverage in the recommended interval leaves the score unreported. Missing surface visibility or atlas coverage marks an available score as partial. Positive complete scores rank ahead of positive partial scores. Zero-score windows appear below both and are excluded from the PNG.

For light-pollution scoring, supply a local WGS84 GeoTIFF with artificial zenith luminance in mcd/m² in band 1. The [Falchi et al. World Atlas](https://doi.org/10.5880/GFZ.1.4.2016.001) is the intended source. Keep the atlas or a compatible crop outside the repository.

```sh
uv sync --locked --extra skyglow
CALLISTO_SKYGLOW_RASTER=/path/to/World_Atlas_2015.tif uv run --locked --extra skyglow uvicorn callisto.main:app
```

## Nearby ISS pilot

From an ISS viewing card, choose **Compare nearby sites**. The pilot checks sites within 50 km of the selected origin and allows one minute for setup. It compares the same pass at each location and recommends a trip only when complete scores differ by more than 10 points.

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
