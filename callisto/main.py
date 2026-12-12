from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from callisto.agents.planet_research import (
    ForecastHighlights, enrich_highlights, has_configured_provider, schedule_missing_highlights,
)
from callisto.astronomy.orbit import Observer, Planet, planet_observation, solar_direction
from callisto.planning.discovery import DiscoveryUnavailable, Point, discover_and_score
from callisto.planning.eclipses import EclipseEvent, worldwide_eclipses
from callisto.planning.meteor_showers import MeteorShowerEvent, worldwide_showers
from callisto.planning.nearby import NearbyRequest, NearbyResponse, mark_nearby_availability, plan_nearby
from callisto.planning.planet_history import match_stories
from callisto.planning.tonight import (
    TonightRequest, TonightResponse, forecast_tonight, forecast_updates, open_ephemeris, utc_now,
)
from callisto.providers.celestrak import OrbitalDataError, OrbitalDataUnavailableError, parse_iss_csv
from callisto.providers.iss_cache import iss_cache_path, iss_valid_interval, refresh_iss_cache

_STATIC = Path(__file__).with_name("static")

app = FastAPI(
    title="Callisto",
    description="Local night-sky and orbital event planning.",
    version="0.1.0",
)
app.mount("/static", StaticFiles(directory=_STATIC), name="static")


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(_STATIC / "landing.html")


@app.get("/forecast", include_in_schema=False)
def forecast_page() -> FileResponse:
    return FileResponse(_STATIC / "index.html")


@app.get("/v1/sky-events")
def sky_events() -> list[MeteorShowerEvent | EclipseEvent]:
    now = utc_now()
    return sorted(
        [*worldwide_showers(now.date()), *worldwide_eclipses(now)],
        key=lambda event: event.maximum.date() if isinstance(event, EclipseEvent) else event.peak_night,
    )


@app.get("/v1/planets/{planet}/position")
def planet_position(
    planet: Planet,
    response: Response,
    latitude: float = Query(ge=-90, le=90),
    longitude: float = Query(ge=-180, le=180),
) -> dict[str, float | bool]:
    response.headers["Cache-Control"] = "no-store"
    observer = Observer(latitude, longitude)
    now = utc_now()
    with closing(open_ephemeris()) as ephemeris:
        position, _ = planet_observation(planet, observer, now, ephemeris)
        sun = solar_direction(observer, now, ephemeris)
    return {
        "azimuth_deg": position.azimuth_deg,
        "elevation_deg": position.elevation_deg,
        "daylight": sun.elevation_deg >= -0.833,
    }


@app.post("/v1/tonight")
def tonight(selection: TonightRequest, response: Response) -> TonightResponse:
    response.headers["Cache-Control"] = "no-store"
    forecast = forecast_tonight(selection)
    mark_nearby_availability(selection, forecast)
    prepare_highlights(forecast)
    if selection.include_highlights:
        forecast.planet_stories = match_stories(selection, forecast)
    return forecast


def prepare_highlights(forecast: TonightResponse) -> None:
    if forecast.highlights:
        enrich_highlights(forecast.highlights)
        schedule_missing_highlights(forecast.highlights)


@app.post("/v1/tonight/stream")
def tonight_stream(selection: TonightRequest) -> StreamingResponse:
    return StreamingResponse(
        forecast_lines(selection), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def forecast_lines(selection: TonightRequest) -> Iterator[str]:
    with closing(forecast_updates(selection)) as updates:
        forecast = next(updates)
        mark_nearby_availability(selection, forecast)
        if selection.include_highlights:
            forecast.planet_stories = match_stories(selection, forecast)
        yield forecast.model_dump_json() + "\n"
        for update in updates:
            prepare_highlights(update)
            yield update.model_dump_json(include={"highlights"}) + "\n"


@app.post("/v1/iss/refresh")
def refresh_iss(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    path = iss_cache_path()
    try:
        refreshed = refresh_iss_cache(path)
    except (OrbitalDataError, OrbitalDataUnavailableError, OSError):
        refreshed = False
    iss_status: Literal["ready", "stale", "unavailable"] = "unavailable"
    try:
        satellite = parse_iss_csv(path.read_bytes())
    except (OrbitalDataError, OSError):
        pass
    else:
        now = utc_now()
        interval = iss_valid_interval(satellite.epoch.utc_datetime(), now, now, now + timedelta(days=1))
        iss_status = "stale" if interval is None else "ready"
    return {"refreshed": refreshed, "iss_status": iss_status}


@app.post("/v1/highlights/enrich")
def enrich_highlight_cards(payload: ForecastHighlights, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    highlights = payload.highlights
    enrich_highlights(highlights)
    pending = has_configured_provider() and any(
        not item.sources and not item.observing_tip for item in highlights[:3]
    )
    return {
        "highlights": [item.model_dump(mode="json") for item in highlights],
        "pending": pending,
    }


@app.post("/v1/nearby")
def nearby(selection: NearbyRequest, response: Response) -> NearbyResponse:
    response.headers["Cache-Control"] = "no-store"
    return plan_nearby(selection)


@app.post("/v1/sites/discover")
def discover_sites(selection: NearbyRequest, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return discover_and_score(Point(selection.latitude, selection.longitude), selection.pass_start)
    except DiscoveryUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/healthz", tags=["system"])
def health() -> dict[str, Literal["ok"]]:
    return {"status": "ok"}
