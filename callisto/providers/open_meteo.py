import json
from asyncio import new_event_loop, timeout
from concurrent.futures import Future
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

import httpx2

from callisto.astronomy.orbit import Observer
from callisto.conditions.weather import CLOUD_FIELDS, CloudHour, ForecastDataError, parse_cloud_forecast

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT_SECONDS = 10
_MAX_RESPONSE_BYTES = 512 * 1024
_CACHE_SECONDS = 300
_CACHE_LIMIT = 256
_cache: dict[str, tuple[float, tuple[CloudHour, ...]]] = {}
_pending: dict[str, Future[tuple[CloudHour, ...]]] = {}
_cache_lock = Lock()


class ForecastUnavailableError(RuntimeError):
    """The forecast could not be fetched from Open-Meteo."""


def _forecast_query(observers: list[Observer], start: datetime, end: datetime) -> str:
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("The window bounds must be timezone-aware")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        raise ValueError("The window end must follow its start")

    first_hour = start.replace(minute=0, second=0, microsecond=0)
    last_hour = (end - timedelta(microseconds=1)).replace(minute=0, second=0, microsecond=0)
    return urlencode({
        "latitude": ",".join(str(observer.latitude_deg) for observer in observers),
        "longitude": ",".join(str(observer.longitude_deg) for observer in observers),
        "hourly": ",".join((*CLOUD_FIELDS, "visibility")),
        "timeformat": "unixtime",
        "timezone": "GMT",
        "start_hour": first_hour.strftime("%Y-%m-%dT%H:%M"),
        "end_hour": last_hour.strftime("%Y-%m-%dT%H:%M"),
    })


def fetch_cloud_forecast(
    observer: Observer, start: datetime, end: datetime
) -> list[CloudHour]:
    """Fetch UTC cloud samples for hours overlapping the half-open window."""
    query = _forecast_query([observer], start, end)
    with _cache_lock:
        entry = _cache.get(query)
        if entry is not None and entry[0] > monotonic():
            return list(entry[1])
        future = _pending.get(query)
        if future is None:
            future = _pending[query] = Future()
            owner = True
        else:
            owner = False
    if not owner:
        return list(future.result())

    try:
        hours = tuple(_download_forecast(query))
        with _cache_lock:
            _cache.pop(query, None)
            if len(_cache) >= _CACHE_LIMIT:
                del _cache[next(iter(_cache))]
            _cache[query] = (monotonic() + _CACHE_SECONDS, hours)
        future.set_result(hours)
        return list(hours)
    except BaseException as error:
        future.set_exception(error)
        raise
    finally:
        with _cache_lock:
            del _pending[query]


def fetch_cloud_forecasts(
    observers: list[Observer], start: datetime, end: datetime,
) -> list[list[CloudHour] | None]:
    """Fetch the same UTC hours for several points in one provider request."""
    if not observers:
        return []
    payload = _download_payload(_forecast_query(observers, start, end))
    if len(observers) == 1 and isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list) or len(payload) != len(observers):
        raise ForecastDataError("Open-Meteo did not return one forecast per location")
    forecasts = []
    for location in payload:
        try:
            forecasts.append(parse_cloud_forecast(location))
        except ForecastDataError:
            forecasts.append(None)
    return forecasts


def _download_forecast(query: str) -> list[CloudHour]:
    return parse_cloud_forecast(_download_payload(query))


def _download_payload(query: str) -> object:
    try:
        # Closing this private loop lets the caller return on timeout even if DNS is still resolving.
        with closing(new_event_loop()) as loop:
            try:
                body = loop.run_until_complete(_read_forecast(query))
            finally:
                loop.run_until_complete(loop.shutdown_asyncgens())
    except httpx2.HTTPStatusError as error:
        raise ForecastUnavailableError(f"Open-Meteo returned HTTP {error.response.status_code}") from error
    except (httpx2.HTTPError, OSError) as error:
        raise ForecastUnavailableError("Could not fetch the Open-Meteo forecast") from error
    try:
        return json.loads(body)
    except ValueError as error:
        raise ForecastDataError("Open-Meteo response was not valid JSON") from error


async def _read_forecast(query: str) -> bytearray:
    body = bytearray()
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    async with timeout(_TIMEOUT_SECONDS):
        async with httpx2.AsyncClient(timeout=_TIMEOUT_SECONDS, follow_redirects=True) as client:
            async with client.stream("GET", f"{_FORECAST_URL}?{query}", headers=headers) as response:
                response.raise_for_status()
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ForecastDataError("Open-Meteo used an unsupported content encoding")
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise ForecastDataError("Open-Meteo response exceeded its size limit")
                    body.extend(chunk)
    return body
