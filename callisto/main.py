from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from callisto.planning.nearby import NearbyRequest, NearbyResponse, mark_nearby_availability, plan_nearby
from callisto.planning.tonight import TonightRequest, TonightResponse, forecast_tonight

_STATIC = Path(__file__).with_name("static")

app = FastAPI(
    title="Callisto",
    description="Local night-sky and orbital event planning.",
    version="0.1.0",
)
app.mount("/static", StaticFiles(directory=_STATIC), name="static")


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(_STATIC / "index.html")


@app.post("/v1/tonight")
def tonight(selection: TonightRequest, response: Response) -> TonightResponse:
    response.headers["Cache-Control"] = "no-store"
    forecast = forecast_tonight(selection)
    mark_nearby_availability(selection, forecast)
    return forecast


@app.post("/v1/nearby")
def nearby(selection: NearbyRequest, response: Response) -> NearbyResponse:
    response.headers["Cache-Control"] = "no-store"
    return plan_nearby(selection)


@app.get("/healthz", tags=["system"])
def health() -> dict[str, Literal["ok"]]:
    return {"status": "ok"}
