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

## Project layout

| Directory | Responsibility |
| --- | --- |
| `callisto/astronomy/` | Observer geometry, orbital windows, photometry, and sky brightness |
| `callisto/conditions/` | Weather intervals and observability scoring |
| `callisto/planning/` | Local forecasts, nearby comparisons, site discovery, and batch scoring |
| `callisto/providers/` | Weather, orbital snapshots, and skyglow raster adapters |
| `callisto/static/` | Browser interface served by `callisto.main` |
| `pilots/`, `tests/` | Pilot configurations and regression checks |

Run `uv run --locked python -m callisto.iss_cache` to refresh the ISS snapshot. Run `uv run --locked python -m callisto.discovery --help` for the site-discovery preview.

## Local observing forecast

Open [localhost:8000](http://localhost:8000) to find viewing windows for Mercury, Venus, Mars, Jupiter, Saturn and the ISS, inspect the score factors, and download a PNG with up to three recommendations. Direct `POST /v1/tonight` clients can set `include_additional_planets: true` to request the expanded catalog. Requests without that field retain Venus and ISS coverage.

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
