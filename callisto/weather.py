from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

_HOUR = timedelta(hours=1)
CLOUD_FIELDS = ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high")


class ForecastDataError(ValueError):
    """The provider response cannot be interpreted as an hourly cloud forecast."""


@dataclass(frozen=True)
class CloudHour:
    start: datetime
    low_pct: float | None
    mid_pct: float | None
    high_pct: float | None

    def __post_init__(self) -> None:
        if self.start.utcoffset() is None:
            raise ForecastDataError("Cloud forecast hours must be timezone-aware")
        utc_start = self.start.astimezone(timezone.utc)
        if utc_start != utc_start.replace(minute=0, second=0, microsecond=0):
            raise ForecastDataError("Cloud forecast hours must align with UTC hour boundaries")
        object.__setattr__(self, "start", utc_start)

        for value in (self.low_pct, self.mid_pct, self.high_pct):
            if value is not None and (type(value) not in (int, float) or not 0 <= value <= 100):
                raise ForecastDataError("Cloud cover must be a percentage from 0 to 100 or null")

    @property
    def factor(self) -> float | None:
        if self.low_pct is None or self.mid_pct is None or self.high_pct is None:
            return None
        return 1 - max(self.low_pct, 0.8 * self.mid_pct, 0.5 * self.high_pct) / 100


def parse_cloud_forecast(payload: object) -> list[CloudHour]:
    """Decode a single-site Open-Meteo response requested with GMT and Unix times."""
    if not isinstance(payload, dict) or payload.get("error"):
        raise ForecastDataError("Open-Meteo returned an error or a non-object forecast")

    hourly = payload.get("hourly")
    if not isinstance(hourly, dict):
        raise ForecastDataError("Open-Meteo response is missing hourly forecasts")
    times = hourly.get("time")
    layers = [hourly.get(field) for field in CLOUD_FIELDS]
    if not isinstance(times, list) or any(
        not isinstance(layer, list) or len(layer) != len(times) for layer in layers
    ):
        raise ForecastDataError("Forecast time and cloud arrays must have matching lengths")

    hours = []
    for timestamp, low, mid, high in zip(times, *layers, strict=True):
        if type(timestamp) is not int:
            raise ForecastDataError("Forecast times must be integer Unix timestamps")
        try:
            start = datetime.fromtimestamp(timestamp, timezone.utc)
        except (OverflowError, OSError, ValueError) as error:
            raise ForecastDataError("Forecast timestamp is out of range") from error
        hour = CloudHour(start, low, mid, high)
        if hours and hour.start <= hours[-1].start:
            raise ForecastDataError("Forecast times must be strictly increasing")
        hours.append(hour)
    return hours


def cloud_factor(start: datetime, end: datetime, hours: Iterable[CloudHour]) -> float | None:
    """Average the cloud factor by overlap with each hour, using a forward hold.

    Each forecast sample applies to its own UTC hour. Return None when any
    part of the window lacks all three cloud layers.
    """
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("The window bounds must be timezone-aware")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        raise ValueError("The window end must follow its start")

    by_start = {}
    for hour in hours:
        if hour.start in by_start:
            raise ForecastDataError("Duplicate cloud forecast hour")
        by_start[hour.start] = hour

    cursor = start
    weighted_factor = 0.0
    while cursor < end:
        hour_start = cursor.replace(minute=0, second=0, microsecond=0)
        hour = by_start.get(hour_start)
        factor = hour.factor if hour is not None else None
        if factor is None:
            return None
        overlap = min(_HOUR - (cursor - hour_start), end - cursor)
        weighted_factor += overlap.total_seconds() * factor
        cursor += overlap

    return weighted_factor / (end - start).total_seconds()


def cloud_look_time(
    start: datetime,
    end: datetime,
    geometric_peak: datetime,
    hours: Iterable[CloudHour],
    minimum_duration: timedelta,
) -> tuple[datetime, float | None]:
    """Choose a usable known forecast interval, even with incomplete coverage."""
    segments: list[tuple[datetime, datetime, float]] = []
    for hour in sorted(hours, key=lambda item: item.start):
        if hour.start >= end:
            continue
        left = max(start, hour.start)
        right = hour.start + min(_HOUR, end - hour.start)
        factor = hour.factor
        if left >= right or factor is None:
            continue
        if segments and segments[-1][1:] == (left, factor):
            left, _, _ = segments.pop()
        segments.append((left, right, factor))

    margin = min(minimum_duration, end - start) / 2
    peak = min(geometric_peak, end - margin)
    candidates = [segment for segment in segments if segment[1] - segment[0] >= minimum_duration]
    if not candidates:
        # Venus and ISS minimum durations are shorter than one forecast hour.
        # A usable mixed interval can therefore span two clipped hourly samples.
        for (left, boundary, first), (following, right, second) in zip(segments, segments[1:]):
            if following != boundary or right - left < minimum_duration:
                continue
            latest = right - margin
            if first >= second or boundary > latest:
                return min(left + (boundary - left) / 2, latest), first
            return max(boundary, min(peak, latest)), second
        factor = next((factor for left, right, factor in segments if left <= peak < right), None)
        return peak, factor

    left, right, factor = max(
        candidates,
        key=lambda item: (item[2], item[0] <= peak < item[1], item[1] - item[0]),
    )
    look_time = min(peak, right - margin) if left <= peak < right else left + (right - left) / 2
    return look_time, factor
