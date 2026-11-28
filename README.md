# Callisto

Callisto helps you decide what to look for in tonight’s sky, when to look, and whether a nearby site offers a better view. This first milestone starts with a FastAPI service and a reproducible local setup.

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
