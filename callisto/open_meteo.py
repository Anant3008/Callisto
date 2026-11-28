import json
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from threading import Lock
from time import monotonic
from urllib import request
from urllib.error import HTTPError
from urllib.parse import urlencode

from callisto.orbit import Observer
from callisto.weather import CLOUD_FIELDS, CloudHour, ForecastDataError, parse_cloud_forecast

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT_SECONDS = 10
_CACHE_SECONDS = 300
_CACHE_LIMIT = 256
_cache: dict[str, tuple[float, tuple[CloudHour, ...]]] = {}
_pending: dict[str, Future[tuple[CloudHour, ...]]] = {}
_cache_lock = Lock()


class ForecastUnavailableError(RuntimeError):
    """The forecast could not be fetched from Open-Meteo."""


def fetch_cloud_forecast(
    observer: Observer, start: datetime, end: datetime
) -> list[CloudHour]:
    """Fetch UTC cloud samples for hours overlapping the half-open window."""
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("The window bounds must be timezone-aware")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        raise ValueError("The window end must follow its start")

    first_hour = start.replace(minute=0, second=0, microsecond=0)
    last_hour = (end - timedelta(microseconds=1)).replace(minute=0, second=0, microsecond=0)
    query = urlencode({
        "latitude": observer.latitude_deg,
        "longitude": observer.longitude_deg,
        "hourly": ",".join((*CLOUD_FIELDS, "visibility")),
        "timeformat": "unixtime",
        "timezone": "GMT",
        "start_hour": first_hour.strftime("%Y-%m-%dT%H:%M"),
        "end_hour": last_hour.strftime("%Y-%m-%dT%H:%M"),
    })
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


def _download_forecast(query: str) -> list[CloudHour]:
    forecast_request = request.Request(
        f"{_FORECAST_URL}?{query}", headers={"Accept": "application/json"}
    )
    try:
        with request.urlopen(forecast_request, timeout=_TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except HTTPError as error:
        error.close()
        raise ForecastUnavailableError(f"Open-Meteo returned HTTP {error.code}") from error
    except (OSError, HTTPException) as error:
        raise ForecastUnavailableError("Could not fetch the Open-Meteo forecast") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ForecastDataError("Open-Meteo response was not valid JSON") from error

    return parse_cloud_forecast(payload)
